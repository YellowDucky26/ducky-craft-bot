"""Storingen melden bij de homelab-agent: /report-outage.

Een lid beschrijft wat er niet werkt. De bot stuurt dat naar de homelab-agent (een n8n-webhook),
die met Claude Code alleen-lezend gaat kijken. Het lid krijgt een kort antwoord zonder interne
details; het volledige rapport, met eventuele herstelcommando's, gaat naar de beheerder. Alleen
die kan commando's goedkeuren: wat een lid typt, wordt nooit zomaar uitgevoerd.
"""
import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from ..bot import COLOR_ERROR, COLOR_INFO, COLOR_OK, COLOR_WARN, BOT_NAME, DuckyBot

log = logging.getLogger(__name__)

MAX_SERVICE = 100
MAX_DESCRIPTION = 1000
WINDOW = 3600  # rate limit per uur
# Discord-followups werken tot 15 minuten na het commando; ruim daarbinnen blijven.
MAX_TIMEOUT = 840

VERDICTS = {
    "probleem": ("🔧 Er is iets mis", COLOR_WARN),
    "geen probleem": ("✅ Aan onze kant ziet alles er goed uit", COLOR_OK),
    "opgelost": ("✅ Opgelost", COLOR_OK),
    "onduidelijk": ("🔎 Nog niet duidelijk", COLOR_INFO),
}


class AgentError(Exception):
    """De homelab-agent gaf geen bruikbaar antwoord; de tekst is voor het log."""


class AgentBusy(AgentError):
    """De agent is al met een andere zaak bezig."""


@dataclass(frozen=True)
class AgentAnswer:
    verdict: str
    reply: str


class HourlyLimiter:
    def __init__(self, per_hour: int):
        self.per_hour = per_hour
        self._hits: dict[int, deque[float]] = defaultdict(deque)

    def allow(self, user_id: int, now: float | None = None) -> bool:
        if self.per_hour <= 0:
            return True
        now = time.monotonic() if now is None else now
        hits = self._hits[user_id]
        while hits and now - hits[0] > WINDOW:
            hits.popleft()
        if len(hits) >= self.per_hour:
            return False
        hits.append(now)
        return True


async def ask_agent(
    session: aiohttp.ClientSession, url: str, secret: str, *,
    service: str, description: str, reporter: str, timeout: int,
) -> AgentAnswer:
    payload = {"service": service[:MAX_SERVICE], "description": description[:MAX_DESCRIPTION], "reporter": reporter}
    try:
        async with session.post(
            url, json=payload, headers={"X-Agent-Secret": secret},
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            try:
                data = await resp.json(content_type=None)
            except ValueError:
                data = None
            if resp.status >= 400 or not isinstance(data, dict):
                raise AgentError(f"agent gaf {resp.status}: {str(data)[:200] if data else resp.reason}")
    except TimeoutError as exc:
        raise AgentError(f"geen antwoord binnen {timeout} s") from exc
    except aiohttp.ClientError as exc:
        raise AgentError(f"agent niet bereikbaar: {exc}") from exc
    if data.get("busy"):
        raise AgentBusy("agent is bezig")
    if not data.get("ok"):
        raise AgentError("agent meldt een fout")
    verdict = str(data.get("verdict") or "onduidelijk")
    if verdict not in VERDICTS:
        verdict = "onduidelijk"
    return AgentAnswer(verdict, str(data.get("reply") or "").strip()[:1500])


def answer_embed(service: str, description: str, answer: AgentAnswer) -> discord.Embed:
    title, color = VERDICTS[answer.verdict]
    embed = discord.Embed(
        title=title,
        description=answer.reply or "Ik heb ernaar gekeken. De beheerder krijgt het volledige verslag.",
        color=color,
    )
    embed.add_field(name="Je melding", value=f"**{service}**\n{description[:900]}", inline=False)
    embed.set_footer(text=f"{BOT_NAME} · de beheerder beslist over eventuele aanpassingen")
    return embed


class Outage(commands.Cog):
    def __init__(self, bot: DuckyBot):
        self.bot = bot
        self.limiter = HourlyLimiter(bot.config.agent_rate_limit)

    def may_report(self, user: discord.abc.User) -> bool:
        if self.bot.is_admin(user):
            return True
        roles = self.bot.config.agent_role_ids
        return isinstance(user, discord.Member) and any(r.id in roles for r in user.roles)

    @app_commands.command(name="report-outage", description="Report something that isn't working (Jellyfin, website, ...)")
    @app_commands.describe(
        service="What isn't working, e.g. Jellyfin, Seerr, the website",
        description="What happens? Error message, since when, on which device",
    )
    async def report_outage(
        self,
        interaction: discord.Interaction,
        service: app_commands.Range[str, 1, MAX_SERVICE],
        description: app_commands.Range[str, 1, MAX_DESCRIPTION],
    ) -> None:
        cfg = self.bot.config
        if not cfg.agent_enabled:
            await interaction.response.send_message("Storingen melden staat uit op deze server.", ephemeral=True)
            return
        if not self.may_report(interaction.user):
            await interaction.response.send_message(
                "Je hebt geen rol waarmee je storingen kunt melden. Vraag het aan een beheerder.", ephemeral=True
            )
            return
        if not self.limiter.allow(interaction.user.id):
            await interaction.response.send_message(
                "⏳ Je hebt het afgelopen uur al een paar meldingen gedaan. Probeer het later nog eens.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        assert self.bot.http_session is not None
        reporter = f"{interaction.user.display_name} (@{interaction.user.name})"
        log.info("Storing gemeld door %s: %s", interaction.user, service)
        try:
            answer = await ask_agent(
                self.bot.http_session, cfg.agent_url, cfg.agent_secret,
                service=service, description=description, reporter=reporter,
                timeout=min(cfg.agent_timeout, MAX_TIMEOUT),
            )
        except AgentBusy:
            await interaction.followup.send(
                "🦆 Ik ben al met een andere storing bezig. Probeer het over een paar minuten opnieuw.", ephemeral=True
            )
            return
        except AgentError as exc:
            log.warning("Storingsmelding van %s mislukt: %s", interaction.user, exc)
            await interaction.followup.send(
                embed=discord.Embed(
                    title="❌ Melden lukte niet",
                    description="De storingsdienst is nu niet bereikbaar. Laat het een beheerder weten.",
                    color=COLOR_ERROR,
                ),
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            embed=answer_embed(service, description, answer),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot: DuckyBot) -> None:
    await bot.add_cog(Outage(bot))
