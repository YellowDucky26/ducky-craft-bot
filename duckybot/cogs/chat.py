"""Chatten met Kwakkel via een lokale AI: in DM's, bij een ping of reply, en in de AI-kanalen."""
import asyncio
import logging
import re
import time
from collections import defaultdict, deque
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands

from ..ai import AIError
from ..bot import BOT_NAME, DuckyBot
from ..config import Config

log = logging.getLogger(__name__)

MAX_MESSAGE = 2000
MAX_INPUT = 1500  # langere berichten worden afgekapt voordat ze naar de AI gaan
# Hoeveel gesprekken de lokale AI tegelijk mag krijgen; een GPU kan er meestal maar één.
CONCURRENCY = 2
WEEKDAYS = ("maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag")


def chat_trigger(message: discord.Message, me: discord.abc.User, config: Config) -> str | None:
    """Waarom de bot op dit bericht moet antwoorden ('dm', 'ping', 'reply', 'kanaal'), of None."""
    if not config.ai_enabled or message.author.bot:
        return None
    if message.guild is None:
        if config.may_prompt(message.author.id):
            return None  # daar antwoordt Claude op (cogs/prompt.py)
        return "dm" if config.ai_dm else None
    if me in message.mentions or (message.guild.self_role and message.guild.self_role in message.role_mentions):
        return "ping"
    ref = message.reference
    if ref is not None and isinstance(ref.resolved, discord.Message) and ref.resolved.author.id == me.id:
        return "reply"
    channel_id = getattr(message.channel, "parent_id", None) or message.channel.id
    if message.channel.id in config.ai_channel_ids or channel_id in config.ai_channel_ids:
        return "kanaal"
    return None


def clean_prompt(text: str, me_id: int) -> str:
    """De vermelding van de bot zelf hoort niet in de vraag."""
    text = re.sub(rf"<@!?{me_id}>", "", text).strip()
    return text[:MAX_INPUT]


def split_message(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    """In stukken van hooguit ``limit`` tekens, bij voorkeur op een witregel of regeleinde."""
    chunks: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        chunks.append(text)
    return chunks


class RateLimiter:
    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self._hits: dict[int, deque[float]] = defaultdict(deque)

    def allow(self, user_id: int, now: float | None = None) -> bool:
        if self.per_minute <= 0:
            return True
        now = time.monotonic() if now is None else now
        hits = self._hits[user_id]
        while hits and now - hits[0] > 60:
            hits.popleft()
        if len(hits) >= self.per_minute:
            return False
        hits.append(now)
        return True


class Chat(commands.Cog):
    def __init__(self, bot: DuckyBot):
        self.bot = bot
        cfg = bot.config
        self.history: dict[int, deque[dict[str, str]]] = defaultdict(lambda: deque(maxlen=max(cfg.ai_history, 0) or 1))
        self.limiter = RateLimiter(cfg.ai_rate_limit)
        self._locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._slots = asyncio.Semaphore(CONCURRENCY)
        self.stats = {"answers": 0, "errors": 0, "last_error": "", "last_ms": 0}

    def may_chat(self, user: discord.abc.User) -> bool:
        roles = self.bot.config.ai_role_ids
        if not roles or self.bot.is_admin(user):
            return True
        member = user if isinstance(user, discord.Member) else None
        if member is None and (guild := self.bot.get_guild(self.bot.config.guild_id)):
            member = guild.get_member(user.id)
        return member is not None and any(r.id in roles for r in member.roles)

    def system_prompt(self, author: discord.abc.User, where: str) -> str:
        now = datetime.now(self.bot.config.tz)
        now = f"{WEEKDAYS[now.weekday()]} {now:%d-%m-%Y %H:%M}"
        return (
            f"{self.bot.config.ai_system_prompt}\n\n"
            f"Het is nu {now}. Je praat {where} met {author.display_name}. "
            f"In groepsgesprekken staat de naam van de spreker voor elk bericht."
        )

    async def answer(self, channel_id: int, author: discord.abc.User, text: str, where: str) -> str:
        """Vraag de AI om een antwoord en onthoud het gesprek (per kanaal)."""
        ai = self.bot.ai
        assert ai is not None
        history = self.history[channel_id]
        user_turn = {"role": "user", "content": f"{author.display_name}: {text}"}
        messages = [{"role": "system", "content": self.system_prompt(author, where)}, *history, user_turn]
        start = time.perf_counter()
        async with self._slots:
            try:
                reply = await ai.chat(messages)
            except AIError as exc:
                self.stats["errors"] += 1
                self.stats["last_error"] = str(exc)
                raise
        self.stats["answers"] += 1
        self.stats["last_ms"] = round((time.perf_counter() - start) * 1000)
        if self.bot.config.ai_history > 0:
            history.append(user_turn)
            history.append({"role": "assistant", "content": reply})
        return reply

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        me = self.bot.user
        if me is None or self.bot.ai is None:
            return
        reason = chat_trigger(message, me, self.bot.config)
        if reason is None:
            return
        text = clean_prompt(message.content, me.id)
        if not text:
            if reason in ("ping", "dm"):
                await message.reply("Kwak? 🦆 Stel me gerust een vraag.", mention_author=False)
            return
        if not self.may_chat(message.author):
            return
        if not self.limiter.allow(message.author.id):
            try:
                await message.add_reaction("⏳")
            except discord.HTTPException:
                pass
            return

        where = "in een DM" if reason == "dm" else f"in #{getattr(message.channel, 'name', '?')}"
        async with self._locks[message.channel.id]:
            try:
                async with message.channel.typing():
                    reply = await self.answer(message.channel.id, message.author, text, where)
            except AIError as exc:
                log.warning("AI-antwoord aan %s mislukt: %s", message.author, exc)
                await message.reply(
                    "🦆 Mijn brein (de lokale AI) is nu even niet bereikbaar. Probeer het straks nog eens.",
                    mention_author=False,
                )
                return
            await self.send_reply(message, reply)

    async def send_reply(self, message: discord.Message, reply: str) -> None:
        none = discord.AllowedMentions.none()  # de AI mag nooit iemand (of @everyone) pingen
        chunks = split_message(reply)
        try:
            await message.reply(chunks[0], mention_author=False, allowed_mentions=none)
            for chunk in chunks[1:]:
                await message.channel.send(chunk, allowed_mentions=none)
        except discord.HTTPException as exc:
            log.warning("AI-antwoord versturen mislukt: %s", exc)

    # --- slash-commando's -------------------------------------------------

    @app_commands.command(name="ask", description=f"Ask {BOT_NAME} something (local AI)")
    @app_commands.describe(question="Your question")
    async def ask(self, interaction: discord.Interaction, question: app_commands.Range[str, 1, MAX_INPUT]) -> None:
        if self.bot.ai is None:
            await interaction.response.send_message("De AI staat uit (geen AI_URL/AI_MODEL ingesteld).", ephemeral=True)
            return
        if not self.may_chat(interaction.user):
            await interaction.response.send_message("Je hebt geen rol waarmee je met de bot mag chatten.", ephemeral=True)
            return
        if not self.limiter.allow(interaction.user.id):
            await interaction.response.send_message("⏳ Rustig aan, probeer het over een minuutje weer.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        channel_id = interaction.channel_id or interaction.user.id
        where = f"in #{getattr(interaction.channel, 'name', '?')}" if interaction.guild else "in een DM"
        try:
            reply = await self.answer(channel_id, interaction.user, question, where)
        except AIError as exc:
            log.warning("AI-antwoord op /ask van %s mislukt: %s", interaction.user, exc)
            await interaction.followup.send("🦆 De lokale AI is nu niet bereikbaar. Probeer het straks nog eens.")
            return
        none = discord.AllowedMentions.none()
        quote = f"> {question[:300]}\n\n"
        chunks = split_message(quote + reply)
        for chunk in chunks:
            await interaction.followup.send(chunk, allowed_mentions=none)

    @app_commands.command(name="chat-reset", description=f"Make {BOT_NAME} forget the conversation in this channel")
    async def chat_reset(self, interaction: discord.Interaction) -> None:
        channel_id = interaction.channel_id or interaction.user.id
        self.history.pop(channel_id, None)
        await interaction.response.send_message("🧽 Ik ben het gesprek hier vergeten. Fris begin!", ephemeral=True)


async def setup(bot: DuckyBot) -> None:
    await bot.add_cog(Chat(bot))
