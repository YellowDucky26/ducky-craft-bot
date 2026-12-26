"""Prompts naar Claude: een DM aan de bot of /prompt, alleen voor de gebruikers in PROMPT_USER_IDS.

De bot stuurt de tekst naar de chatdienst van de homelab-agent (Claude Code). Stelt Claude commando's
voor, dan gaan die naar een aparte uitvoerdienst. Die voert veilige commando's meteen uit; voor al het
andere vraagt de bot hier om akkoord met knoppen. Antwoorden kunnen interne details bevatten: ze gaan daarom alleen naar de DM of als
antwoord dat niemand anders ziet.
"""
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass
from typing import Any

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from ..bot import COLOR_ERROR, COLOR_INFO, COLOR_OK, COLOR_WARN, DuckyBot
from .chat import split_message

log = logging.getLogger(__name__)

MAX_PROMPT = 4000
MAX_ROUNDS = 25          # noodrem op het totaal aantal rondes per vraag
APPROVAL_TIMEOUT = 1800  # seconden
EXEC_TIMEOUT = 3300      # vijf commando's van hooguit tien minuten

Send = Callable[..., Awaitable[Any]]


class PromptError(Exception):
    """De chatdienst gaf geen bruikbaar antwoord; de tekst is voor het log."""


class PromptBusy(PromptError):
    """Er loopt al een prompt."""


@dataclass(frozen=True)
class PromptAnswer:
    reply: str
    session: str
    actions: tuple[dict[str, str], ...] = ()


async def _post(http: aiohttp.ClientSession, url: str, secret: str, payload: dict, timeout: int) -> dict[str, Any]:
    try:
        async with http.post(
            url, json=payload, headers={"X-Agent-Secret": secret}, timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            try:
                data = await resp.json(content_type=None)
            except ValueError:
                data = None
            if resp.status == 429:
                raise PromptBusy("er loopt al een prompt")
            if resp.status >= 400 or not isinstance(data, dict):
                error = data.get("error") if isinstance(data, dict) else None
                raise PromptError(f"dienst gaf {resp.status}: {str(error or resp.reason)[:300]}")
            return data
    except TimeoutError as exc:
        raise PromptError(f"geen antwoord binnen {timeout} s") from exc
    except aiohttp.ClientError as exc:
        raise PromptError(f"dienst niet bereikbaar: {exc}") from exc


async def ask_claude(
    http: aiohttp.ClientSession, url: str, secret: str, *, session: str, timeout: int,
    prompt: str = "", execute: bool = False, results: list | None = None, note: str = "",
) -> PromptAnswer:
    payload: dict[str, Any] = {"prompt": prompt[:MAX_PROMPT], "session": session, "execute": execute}
    if results is not None:
        payload |= {"results": results, "note": note}
    data = await _post(http, url, secret, payload, timeout)
    if not data.get("ok"):
        raise PromptError(str(data.get("error") or "onbekende fout")[:300])
    reply = str(data.get("reply") or "").strip()
    actions = tuple(
        {k: str(a.get(k) or "") for k in ("host", "command", "reason")}
        for a in data.get("actions") or [] if isinstance(a, dict)
    ) if execute else ()
    if not reply and not actions:
        raise PromptError("leeg antwoord")
    return PromptAnswer(reply, str(data.get("session") or ""), actions)


def approval_embed(actions: tuple[dict[str, str], ...], why: list[str]) -> discord.Embed:
    embed = discord.Embed(title="⚠️ Kritieke commando's: uitvoeren?", color=COLOR_WARN)
    embed.description = "Ze lopen op volgorde en stoppen bij de eerste fout."
    for i, a in enumerate(actions, 1):
        reason = a["reason"].replace("`", "'")[:300]
        embed.add_field(name=f"{i}. {a['host']}", value=f"```\n{a['command']}\n```{reason}", inline=False)
    embed.add_field(name="Waarom akkoord nodig is", value="\n".join(f"- {w}" for w in why)[:1000] or "-", inline=False)
    embed.set_footer(text="Zonder klik binnen 30 minuten gebeurt er niets")
    return embed


def result_embed(results: list[dict[str, Any]], total: int, approved: bool) -> discord.Embed:
    lines = [
        f"{'✅' if r.get('exit') == 0 else '❌'} **{r.get('host')}** `{str(r.get('command')).replace('`', chr(39))}`"
        + ("" if r.get("exit") == 0 else f" (exit {r.get('exit')})")
        for r in results
    ]
    if len(results) < total:
        lines.append(f"⏭️ {total - len(results)} overgeslagen na de fout")
    ok = len(results) == total and all(r.get("exit") == 0 for r in results)
    return discord.Embed(
        title="⚙️ Uitgevoerd na akkoord" if approved else "⚙️ Automatisch uitgevoerd",
        description="\n".join(lines)[:4000], color=COLOR_OK if ok else COLOR_ERROR,
    )


class Approval(discord.ui.View):
    """Knoppen onder kritieke commando's; ``approved`` blijft None zolang er niet is geklikt."""

    def __init__(self, user_id: int, embed: discord.Embed):
        super().__init__(timeout=APPROVAL_TIMEOUT)
        self.user_id = user_id
        self.embed = embed
        self.approved: bool | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.user_id and self.approved is None

    async def _finish(self, interaction: discord.Interaction, approved: bool) -> None:
        self.approved = approved
        self.stop()
        self.embed.title = "▶️ Akkoord gegeven" if approved else "🚫 Afgewezen, niets uitgevoerd"
        self.embed.color = COLOR_INFO if approved else COLOR_ERROR
        self.embed.remove_footer()
        try:
            await interaction.response.edit_message(embed=self.embed, view=None)
        except discord.HTTPException as exc:
            log.warning("Bevestiging bijwerken mislukt: %s", exc)

    @discord.ui.button(label="Uitvoeren", emoji="✅", style=discord.ButtonStyle.danger)
    async def approve(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._finish(interaction, True)

    @discord.ui.button(label="Afwijzen", emoji="❌", style=discord.ButtonStyle.secondary)
    async def deny(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._finish(interaction, False)


class Prompt(commands.Cog):
    def __init__(self, bot: DuckyBot):
        self.bot = bot
        self.sessions: dict[int, str] = {}  # gesprek per gebruiker, gedeeld door DM en /prompt
        self._busy: set[int] = set()

    async def converse(
        self, user_id: int, text: str, send: Send, typing: Callable[[], AbstractAsyncContextManager] = nullcontext,
    ) -> None:
        """Beantwoord een prompt, inclusief de rondes met commando's; ``send`` plaatst elk bericht."""
        if user_id in self._busy:
            await send("⏳ Ik ben nog met je vorige vraag bezig, of ik wacht nog op je akkoord hierboven.")
            return
        self._busy.add(user_id)
        try:
            await self._rounds(user_id, text, send, typing)
        except PromptBusy:
            await send("⏳ Claude is nog met een andere vraag bezig. Probeer het zo nog eens.")
        except PromptError as exc:
            log.warning("Prompt van %s mislukt: %s", user_id, exc)
            await send(f"❌ Dat lukte niet: {exc}"[:2000])
        finally:
            self._busy.discard(user_id)

    async def _rounds(self, user_id: int, text: str, send: Send, typing) -> None:
        cfg = self.bot.config
        http = self.bot.http_session
        assert http is not None
        execute = bool(cfg.prompt_exec_url and cfg.prompt_exec_secret)
        turn: dict[str, Any] = {"prompt": text}
        auto_rounds = 0
        for _ in range(MAX_ROUNDS):
            async with typing():
                answer = await ask_claude(
                    http, cfg.prompt_url, cfg.prompt_secret, session=self.sessions.get(user_id, ""),
                    timeout=cfg.prompt_timeout, execute=execute, **turn,
                )
            self.sessions[user_id] = answer.session
            for chunk in split_message(answer.reply):
                await send(chunk)
            if not answer.actions:
                return
            body = {"actions": list(answer.actions), "approved": False, "auto_rounds": auto_rounds}
            async with typing():
                out = await _post(http, cfg.prompt_exec_url, cfg.prompt_exec_secret, body, EXEC_TIMEOUT)
            approved = False
            if out.get("needs_approval"):
                embed = approval_embed(answer.actions, [str(w) for w in out.get("why") or []])
                view = Approval(user_id, embed)
                await send(embed=embed, view=view)
                await view.wait()
                if view.approved is None:
                    await send("⌛ Geen akkoord binnen 30 minuten; er is niets uitgevoerd.")
                    return
                if not view.approved:
                    turn = {"results": [], "note": "Ruben heeft deze commando's afgewezen; er is niets uitgevoerd."}
                    continue
                approved = True
                async with typing():
                    out = await _post(
                        http, cfg.prompt_exec_url, cfg.prompt_exec_secret, body | {"approved": True}, EXEC_TIMEOUT,
                    )
            if out.get("rejected"):
                turn = {"results": [], "note": f"Geweigerd door het controlescript, niets uitgevoerd: {out['rejected']}"}
                auto_rounds += 1
                continue
            results = [r for r in out.get("results") or [] if isinstance(r, dict)]
            if not results:
                raise PromptError("de uitvoerdienst gaf geen resultaat")
            auto_rounds = 0 if approved else auto_rounds + 1
            await send(embed=result_embed(results, len(answer.actions), approved))
            turn = {"results": results, "note": f"{len(results)} van {len(answer.actions)} commando's uitgevoerd."}
        await send(f"🛑 Gestopt na {MAX_ROUNDS} rondes. Stuur een bericht als ik verder moet gaan.")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is not None or message.author.bot or not self.bot.config.may_prompt(message.author.id):
            return
        text = message.content.strip()
        if not text:
            await message.reply("Ik kan alleen tekst lezen, geen bijlagen of stickers.", mention_author=False)
            return

        async def send(content: str | None = None, **kwargs) -> None:
            await message.channel.send(content, allowed_mentions=discord.AllowedMentions.none(), **kwargs)

        try:
            await self.converse(message.author.id, text, send, message.channel.typing)
        except discord.HTTPException as exc:
            log.warning("Antwoord op prompt versturen mislukt: %s", exc)

    @app_commands.command(name="prompt", description="Send a prompt to Claude (owner only)")
    @app_commands.describe(prompt="Your prompt", new="Start a new conversation")
    async def prompt(
        self, interaction: discord.Interaction, prompt: app_commands.Range[str, 1, MAX_PROMPT], new: bool = False,
    ) -> None:
        if not self.bot.config.may_prompt(interaction.user.id):
            await interaction.response.send_message("Dit commando is niet voor jou beschikbaar.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if new:
            self.sessions.pop(interaction.user.id, None)

        async def send(content: str | None = None, **kwargs) -> None:
            kwargs["allowed_mentions"] = discord.AllowedMentions.none()
            if content is not None:
                kwargs["content"] = content
            try:
                await interaction.followup.send(ephemeral=True, **kwargs)
            except discord.HTTPException:  # het commando verloopt na 15 minuten; dan verder in de DM
                await interaction.user.send(**kwargs)

        try:
            await self.converse(interaction.user.id, prompt, send)
        except discord.HTTPException as exc:
            log.warning("Antwoord op /prompt versturen mislukt: %s", exc)

    @app_commands.command(name="prompt-reset", description="Start a new conversation with Claude (owner only)")
    async def prompt_reset(self, interaction: discord.Interaction) -> None:
        if not self.bot.config.may_prompt(interaction.user.id):
            await interaction.response.send_message("Dit commando is niet voor jou beschikbaar.", ephemeral=True)
            return
        self.sessions.pop(interaction.user.id, None)
        await interaction.response.send_message("🧽 Nieuw gesprek begonnen.", ephemeral=True)


async def setup(bot: DuckyBot) -> None:
    await bot.add_cog(Prompt(bot))
