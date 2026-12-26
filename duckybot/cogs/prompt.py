"""Prompts naar Claude: een DM aan de bot of /prompt, alleen voor de gebruikers in PROMPT_USER_IDS.

De bot stuurt de tekst naar de chatdienst van de homelab-agent (Claude Code, alleen-lezen op de
servers). Antwoorden kunnen interne details bevatten: ze gaan daarom alleen naar de DM of als
antwoord dat niemand anders ziet.
"""
import logging
from dataclasses import dataclass

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from ..bot import DuckyBot
from .chat import split_message

log = logging.getLogger(__name__)

MAX_PROMPT = 4000


class PromptError(Exception):
    """De chatdienst gaf geen bruikbaar antwoord; de tekst is voor het log."""


class PromptBusy(PromptError):
    """Er loopt al een prompt."""


@dataclass(frozen=True)
class PromptAnswer:
    reply: str
    session: str


async def ask_claude(
    http: aiohttp.ClientSession, url: str, secret: str, *, prompt: str, session: str, timeout: int,
) -> PromptAnswer:
    try:
        async with http.post(
            url, json={"prompt": prompt[:MAX_PROMPT], "session": session}, headers={"X-Agent-Secret": secret},
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            try:
                data = await resp.json(content_type=None)
            except ValueError:
                data = None
            if resp.status == 429:
                raise PromptBusy("er loopt al een prompt")
            if resp.status >= 400 or not isinstance(data, dict) or not data.get("ok"):
                error = data.get("error") if isinstance(data, dict) else None
                raise PromptError(f"chatdienst gaf {resp.status}: {str(error or resp.reason)[:300]}")
    except TimeoutError as exc:
        raise PromptError(f"geen antwoord binnen {timeout} s") from exc
    except aiohttp.ClientError as exc:
        raise PromptError(f"chatdienst niet bereikbaar: {exc}") from exc
    reply = str(data.get("reply") or "").strip()
    if not reply:
        raise PromptError("leeg antwoord")
    return PromptAnswer(reply, str(data.get("session") or ""))


class Prompt(commands.Cog):
    def __init__(self, bot: DuckyBot):
        self.bot = bot
        self.sessions: dict[int, str] = {}  # gesprek per gebruiker, gedeeld door DM en /prompt
        self._busy: set[int] = set()

    async def run(self, user_id: int, text: str) -> list[str]:
        """Het antwoord (of een nette foutmelding) in stukken die in een Discord-bericht passen."""
        if user_id in self._busy:
            return ["⏳ Ik ben nog met je vorige vraag bezig."]
        cfg = self.bot.config
        assert self.bot.http_session is not None
        self._busy.add(user_id)
        try:
            answer = await ask_claude(
                self.bot.http_session, cfg.prompt_url, cfg.prompt_secret,
                prompt=text, session=self.sessions.get(user_id, ""), timeout=cfg.prompt_timeout,
            )
        except PromptBusy:
            return ["⏳ Claude is nog met een andere vraag bezig. Probeer het zo nog eens."]
        except PromptError as exc:
            log.warning("Prompt van %s mislukt: %s", user_id, exc)
            return [f"❌ Dat lukte niet: {exc}"[:2000]]
        finally:
            self._busy.discard(user_id)
        self.sessions[user_id] = answer.session
        return split_message(answer.reply)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is not None or message.author.bot or not self.bot.config.may_prompt(message.author.id):
            return
        text = message.content.strip()
        if not text:
            await message.reply("Ik kan alleen tekst lezen, geen bijlagen of stickers.", mention_author=False)
            return
        async with message.channel.typing():
            chunks = await self.run(message.author.id, text)
        none = discord.AllowedMentions.none()
        try:
            await message.reply(chunks[0], mention_author=False, allowed_mentions=none)
            for chunk in chunks[1:]:
                await message.channel.send(chunk, allowed_mentions=none)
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
        for chunk in await self.run(interaction.user.id, prompt):
            await interaction.followup.send(chunk, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="prompt-reset", description="Start a new conversation with Claude (owner only)")
    async def prompt_reset(self, interaction: discord.Interaction) -> None:
        if not self.bot.config.may_prompt(interaction.user.id):
            await interaction.response.send_message("Dit commando is niet voor jou beschikbaar.", ephemeral=True)
            return
        self.sessions.pop(interaction.user.id, None)
        await interaction.response.send_message("🧽 Nieuw gesprek begonnen.", ephemeral=True)


async def setup(bot: DuckyBot) -> None:
    await bot.add_cog(Prompt(bot))
