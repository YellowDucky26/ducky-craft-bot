"""De Discord-client met gedeelde helpers voor alle cogs."""
import logging
import time
from typing import Any

import aiohttp
import discord
from discord.ext import commands, tasks

from . import __version__
from .activity import ActivityLog, ActivityLogHandler
from .ai import LocalAI
from .config import Config
from .instrument import describe_interaction, http_trace, instrument_discord
from .jellyfin import Jellyfin
from .jellyseerr import Jellyseerr
from .storage import ConversationStore, LinkStore, ModerationStore, StateStore

log = logging.getLogger(__name__)

EXTENSIONS = (
    "duckybot.cogs.media",
    "duckybot.cogs.invites",
    "duckybot.cogs.notifications",
    "duckybot.cogs.library",
    "duckybot.cogs.accounts",
    "duckybot.cogs.inbox",
    "duckybot.cogs.embeds",
    "duckybot.cogs.moderation",
    "duckybot.cogs.chat",
    "duckybot.cogs.outage",
    "duckybot.cogs.prompt",
    "duckybot.cogs.updates",
    "duckybot.cogs.approvals",
)

BOT_NAME = "Kwakkel"

COLOR_BRAND = 0xF5C518   # eend-geel
COLOR_OK = 0x57F287
COLOR_INFO = 0x3498DB
COLOR_WARN = 0xFFA500
COLOR_ERROR = 0xED4245


def seerr_name(user: dict[str, Any]) -> str:
    return (
        user.get("displayName")
        or user.get("username")
        or user.get("jellyfinUsername")
        or user.get("plexUsername")
        or user.get("email")
        or f"gebruiker #{user.get('id')}"
    )


def message_preview(message: discord.Message) -> str:
    """Korte tekst voor de gesprekslijst: de tekst, anders de titel van een embed of de bijlage."""
    if message.content:
        return message.content
    for embed in message.embeds:
        if embed.title or embed.description:
            return embed.title or embed.description or ""
    if message.attachments:
        return f"📎 {message.attachments[0].filename}"
    if message.stickers:
        return f"Sticker: {message.stickers[0].name}"
    return ""


def presence_text(online: int) -> str:
    return "Kijkt naar 1 online lid" if online == 1 else f"Kijkt naar {online} online leden"


class DuckyBot(commands.Bot):
    def __init__(self, config: Config):
        # Server Members Intent (privileged, aan te zetten in het Developer Portal): voor on_member_remove.
        intents = discord.Intents.default()
        intents.members = True
        # Alleen nodig als de bot in AI-kanalen elk bericht moet lezen; ook aan te zetten in het Developer Portal.
        intents.message_content = config.needs_message_content
        super().__init__(command_prefix=commands.when_mentioned, intents=intents)
        self.config = config
        self.started_at = time.time()
        self.links = LinkStore(config.data_dir)
        self.state = StateStore(config.data_dir)
        self.moderation = ModerationStore(config.data_dir)
        self.traffic = ActivityLog(config.data_dir)
        self.conversations = ConversationStore(config.data_dir)
        self.http_session: aiohttp.ClientSession | None = None
        self.seerr: Jellyseerr
        self.jellyfin: Jellyfin | None = None
        self.ai: LocalAI | None = None
        self._web_runner = None
        self._presence_text: str | None = None
        self.synced_commands = 0
        self.online_count: int | None = None

    @property
    def guild_object(self) -> discord.Object:
        return discord.Object(id=self.config.guild_id)

    async def setup_hook(self) -> None:
        from .web import start_web_server

        # Opruimen: een koppeling aan de bot zelf (per ongeluk via /link) laat DM's mislukken.
        if self.user and self.links.remove(self.user.id):
            log.warning("Koppeling van de bot zelf (%s) verwijderd; koppel het juiste lid opnieuw met /link", self.user.id)

        cfg = self.config
        logging.getLogger().addHandler(ActivityLogHandler(self.traffic))
        instrument_discord(self, self.traffic)
        sources = {cfg.jellyseerr_url: "jellyseerr", cfg.jellyfin_url: "jellyfin", cfg.ai_url: "ai"}
        self.http_session = aiohttp.ClientSession(trace_configs=[http_trace(self.traffic, lambda: sources)])
        self.seerr = Jellyseerr(self.http_session, cfg.jellyseerr_url, cfg.jellyseerr_api_key)
        if cfg.jellyfin_enabled:
            self.jellyfin = Jellyfin(self.http_session, cfg.jellyfin_url, cfg.jellyfin_api_key)
        if cfg.ai_enabled:
            self.ai = LocalAI(
                self.http_session, cfg.ai_url, cfg.ai_model,
                api_key=cfg.ai_api_key, timeout=cfg.ai_timeout, max_tokens=cfg.ai_max_tokens,
            )

        self.tree.on_error = self.on_app_command_error
        for ext in EXTENSIONS:
            await self.load_extension(ext)

        # Alleen voor de eigen server registreren: dan zijn commando's direct beschikbaar.
        self.tree.copy_global_to(guild=self.guild_object)
        synced = await self.tree.sync(guild=self.guild_object)
        self.synced_commands = len(synced)
        log.info("%d slash-commando's gesynchroniseerd", len(synced))
        self.traffic.record("intern", "bot", f"Gestart, versie {__version__}", status="info")

        self._web_runner = await start_web_server(self)

    async def close(self) -> None:
        self.update_presence.cancel()
        if self._web_runner:
            await self._web_runner.cleanup()
        if self.http_session:
            await self.http_session.close()
        await super().close()

    async def on_ready(self) -> None:
        log.info("Ingelogd als %s (%s), versie %s", self.user, self.user.id if self.user else "?", __version__)
        self.traffic.record("in", "discord", "Verbonden met Discord", actor=str(self.user))
        if not self.update_presence.is_running():
            self.update_presence.start()

    @tasks.loop(minutes=5)
    async def update_presence(self) -> None:
        """Status 'Kijkt naar X online leden'. Het aantal komt van Discord zelf, zonder presence-intent.

        Een eigen status (custom) i.p.v. ActivityType.watching: van 'watching' toont Discord in de
        ledenlijst alleen de naam, zonder 'Kijkt naar'.
        """
        try:
            guild = await self.fetch_guild(self.config.guild_id, with_counts=True)
        except discord.HTTPException as exc:
            log.warning("Aantal online leden ophalen mislukt: %s", exc)
            return
        online = guild.approximate_presence_count or 0
        self.online_count = online
        name = presence_text(online)
        if name != self._presence_text:
            await self.change_presence(activity=discord.CustomActivity(name=name))
            self._presence_text = name

    # --- verkeerslog: binnenkomend -------------------------------------------

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        described = describe_interaction(interaction)
        if described is None:
            return
        summary, detail = described
        where = f"#{interaction.channel}" if interaction.guild and interaction.channel else "DM"
        self.traffic.record("in", "discord", summary, actor=f"{interaction.user} in {where}", **detail)

    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None:
            self.note_dm(message)
        elif message.guild.id == self.config.guild_id:
            self.conversations.channel_activity(message.channel.id)
        if self.user and not message.author.bot:
            dm = message.guild is None
            pinged = self.user in message.mentions or bool(
                message.guild and message.guild.self_role and message.guild.self_role in message.role_mentions
            )
            in_ai_channel = self.config.ai_enabled and (
                message.channel.id in self.config.ai_channel_ids
                or getattr(message.channel, "parent_id", None) in self.config.ai_channel_ids
            )
            if dm or pinged or in_ai_channel:
                kind = "DM ontvangen" if dm else ("Ping ontvangen" if pinged else "Bericht in AI-kanaal")
                where = "" if dm else f" in #{getattr(message.channel, 'name', '?')}"
                self.traffic.record(
                    "in", "discord", kind, actor=f"{message.author}{where}",
                    tekst=message.content, bijlagen=[a.filename for a in message.attachments],
                )
        await self.process_commands(message)

    def note_dm(self, message: discord.Message) -> None:
        """Gesprekslijst van de beheerpagina bijwerken; ook voor berichten van de bot zelf."""
        from_user = not (self.user and message.author.id == self.user.id)
        other = message.author if from_user else getattr(message.channel, "recipient", None)
        if other is None or (from_user and message.author.bot):
            return
        self.conversations.note(
            other.id, name=getattr(other, "display_name", None) or other.name,
            avatar=other.display_avatar.url, ts=message.created_at.timestamp(),
            preview=message_preview(message), from_user=from_user, message_id=message.id,
        )

    async def on_member_join(self, member: discord.Member) -> None:
        if member.guild.id == self.config.guild_id:
            self.traffic.record("in", "discord", "Nieuw lid", actor=str(member), id=str(member.id))

    async def on_member_remove(self, member: discord.Member) -> None:
        if member.guild.id == self.config.guild_id:
            self.traffic.record("in", "discord", "Lid vertrokken", actor=str(member), id=str(member.id))

    async def on_app_command_error(
        self, interaction: discord.Interaction, error: discord.app_commands.AppCommandError
    ) -> None:
        if isinstance(error, discord.app_commands.CheckFailure):
            return  # de check heeft zelf al geantwoord
        log.error("Fout in /%s", interaction.command.name if interaction.command else "?", exc_info=error)
        text = "❌ Er ging iets mis. Probeer het later opnieuw."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=True)
            else:
                await interaction.response.send_message(text, ephemeral=True)
        except discord.HTTPException:
            pass

    # --- rechten ---------------------------------------------------------

    def is_admin(self, member: discord.abc.User) -> bool:
        if not isinstance(member, discord.Member):
            return False
        if member.guild_permissions.manage_guild:
            return True
        return any(role.id in self.config.admin_role_ids for role in member.roles)

    def can_invite(self, member: discord.abc.User) -> bool:
        if self.is_admin(member):
            return True
        return isinstance(member, discord.Member) and any(
            role.id in self.config.invite_role_ids for role in member.roles
        )

    # --- koppelingen -----------------------------------------------------

    async def resolve_seerr_user(self, user: discord.abc.User) -> dict[str, Any] | None:
        """Jellyseerr-gebruiker bij een Discord-gebruiker: eerst lokaal, dan via het profiel-Discord-ID."""
        link = self.links.get(user.id)
        if link:
            return {"id": link["seerr_id"], "displayName": link["name"]}
        found = await self.seerr.find_user_by_discord_id(str(user.id))
        if found:
            self.links.set(user.id, found["id"], seerr_name(found))
        return found

    async def jellyfin_user_id(self, seerr_id: int) -> str | None:
        """Het Jellyfin-gebruikers-ID achter een Jellyseerr-account, als dat een Jellyfin-account is."""
        user = await self.seerr.user(seerr_id)
        if user.get("jellyfinUserId"):
            return user["jellyfinUserId"]
        if self.jellyfin and (name := user.get("jellyfinUsername")):
            for jf_user in await self.jellyfin.users():
                if jf_user.get("Name", "").casefold() == name.casefold():
                    return jf_user["Id"]
        return None

    # --- berichten -------------------------------------------------------

    async def channel(self, channel_id: int) -> discord.abc.Messageable | None:
        if not channel_id:
            return None
        channel = self.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.fetch_channel(channel_id)
            except discord.HTTPException as exc:
                log.warning("Kanaal %s niet bereikbaar: %s", channel_id, exc)
                return None
        return channel  # type: ignore[return-value]

    async def send_to(self, channel_id: int, **kwargs) -> discord.Message | None:
        channel = await self.channel(channel_id)
        if channel is None:
            return None
        try:
            return await channel.send(**kwargs)
        except discord.HTTPException as exc:
            log.warning("Versturen naar kanaal %s mislukt: %s", channel_id, exc)
            return None

    async def dm(self, user_id: int, **kwargs) -> bool:
        try:
            user = self.get_user(user_id) or await self.fetch_user(user_id)
            if user.bot:  # ook de bot zelf: die kan zichzelf geen DM sturen
                log.warning("Geen DM naar %s: dat is een bot. Staat er een bot gekoppeld of in een Jellyseerr-profiel?", user_id)
                return False
            await user.send(**kwargs)
            return True
        except discord.HTTPException as exc:
            log.info("DM naar %s mislukt: %s", user_id, exc)
            return False
