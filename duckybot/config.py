"""Configuratie uit environment-variabelen."""
import os
import re
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# 0 = maandag, zoals datetime.weekday()
WEEKDAYS = {
    "maandag": 0, "dinsdag": 1, "woensdag": 2, "donderdag": 3, "vrijdag": 4, "zaterdag": 5, "zondag": 6,
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
}
DIGEST_MODES = ("daily", "weekly", "off")


def _str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _int(name: str, default: int = 0) -> int:
    value = _str(name)
    return int(value) if value else default


def _ids(name: str) -> frozenset[int]:
    return frozenset(int(part) for part in _str(name).replace(" ", "").split(",") if part)


def _names(name: str) -> frozenset[str]:
    """Komma-gescheiden namen, hoofdletterongevoelig."""
    return frozenset(part.strip().casefold() for part in _str(name).split(",") if part.strip())


def _url(name: str, default: str = "") -> str:
    return _str(name, default).rstrip("/")


def _bool(name: str, default: bool = False) -> bool:
    value = _str(name).lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "ja", "on", "aan")


def ai_base_url(url: str) -> str:
    """OpenAI-compatibele basis-URL. Zonder pad (bv. Ollama op :11434) komt er /v1 achter."""
    url = url.rstrip("/")
    if url and url.count("/") == 2:  # alleen schema://host[:poort]
        url += "/v1"
    return url


DEFAULT_SYSTEM_PROMPT = (
    "Je bent Kwakkel, de vrolijke eend en Discord-bot van de Ducky-Craft-server. "
    "Ducky-Craft is een vriendengroep met een Jellyfin-mediaserver en een Minecraft-server. "
    "Je antwoordt kort, behulpzaam en met af en toe een knipoog, in de taal waarin je wordt aangesproken "
    "(meestal Nederlands). Gebruik Discord-markdown waar dat helpt. "
    "Films of series aanvragen doen leden met /request, problemen melden met /issue. "
    "Verzin geen feiten over de server die je niet weet."
)


@dataclass(frozen=True)
class Config:
    discord_token: str
    guild_id: int

    jellyseerr_url: str
    jellyseerr_api_key: str
    jellyseerr_public_url: str = ""

    jellyfin_url: str = ""
    jellyfin_api_key: str = ""
    jellyfin_public_url: str = ""

    # Rollen: admins mogen alles (goedkeuren, meldingen, koppelen, invites);
    # invite-rollen mogen alleen /invite discord gebruiken.
    admin_role_ids: frozenset[int] = field(default_factory=frozenset)
    invite_role_ids: frozenset[int] = field(default_factory=frozenset)
    # Optioneel: rol die iemand krijgt zodra er een Jellyfin-account voor is gemaakt.
    member_role_id: int = 0

    request_channel_id: int = 0   # openbare meldingen (goedgekeurd, beschikbaar)
    admin_channel_id: int = 0     # nieuwe aanvragen met knoppen, fouten, issues
    announce_channel_id: int = 0  # standaardkanaal voor /announce en /notify
    invite_channel_id: int = 0    # kanaal waarvoor Discord-invites worden gemaakt
    leave_channel_id: int = 0     # leden die de server verlaten; standaard het adminkanaal

    # Geplande berichten: overzicht van nieuwe titels en het maandoverzicht van inactieve accounts.
    timezone: str = "Europe/Amsterdam"
    report_time: str = "18:00"     # HH:MM in de tijdzone hierboven
    digest: str = "weekly"         # daily, weekly of off
    digest_day: int = 4            # bij weekly: 0 = maandag ... 4 = vrijdag
    digest_channel_id: int = 0     # standaard het aankondigingskanaal
    inactive_days: int = 60        # 0 = geen maandoverzicht

    # Melding zodra iemand in Jellyfin een film of serie begint te kijken; 0 = uit.
    watching_channel_id: int = 0
    watching_ignore_users: frozenset[str] = field(default_factory=frozenset)  # Jellyfin-namen, casefolded

    # DM's aan de bot en pings van de bot worden als DM naar deze gebruiker doorgestuurd; 0 = uit.
    forward_user_id: int = 0

    # Moderatie: moderators mogen waarschuwen, time-outs geven, kicken en bannen.
    mod_role_ids: frozenset[int] = field(default_factory=frozenset)
    mod_log_channel_id: int = 0      # standaard het adminkanaal
    warn_timeout_after: int = 3      # na zoveel waarschuwingen automatisch een time-out; 0 = uit
    warn_timeout_minutes: int = 60

    # Lokale AI via een OpenAI-compatibele API (Ollama, LM Studio, llama.cpp, vLLM, LocalAI).
    ai_url: str = ""
    ai_model: str = ""
    ai_api_key: str = ""
    ai_system_prompt: str = DEFAULT_SYSTEM_PROMPT
    ai_channel_ids: frozenset[int] = field(default_factory=frozenset)  # hier reageert de bot op elk bericht
    ai_role_ids: frozenset[int] = field(default_factory=frozenset)     # leeg = iedereen mag chatten
    ai_dm: bool = True
    ai_history: int = 12             # berichten context per kanaal
    ai_max_tokens: int = 800
    ai_timeout: int = 90             # seconden
    ai_rate_limit: int = 6           # berichten per gebruiker per minuut; 0 = onbeperkt

    # Storingen melden met /report-outage bij de homelab-agent (n8n-webhook); leeg = uit.
    agent_url: str = ""
    agent_secret: str = ""
    agent_role_ids: frozenset[int] = field(default_factory=frozenset)  # leeg = alleen admins
    agent_rate_limit: int = 3        # meldingen per lid per uur; 0 = onbeperkt
    agent_timeout: int = 600         # seconden
    agent_channel_id: int = 0        # akkoordverzoeken met knoppen, voor prompt_user_ids; 0 = uit

    # Prompts naar Claude via DM of /prompt, alleen voor deze gebruikers; leeg = uit.
    prompt_url: str = ""
    prompt_secret: str = ""
    prompt_user_ids: frozenset[int] = field(default_factory=frozenset)
    prompt_timeout: int = 600        # seconden
    # Commando's uit het gesprek laten uitvoeren; kritieke pas na een klik. Leeg = alleen-lezen.
    prompt_exec_url: str = ""
    prompt_exec_secret: str = ""

    # Weekoverzicht van homelab-update met knoppen, voor prompt_user_ids; kanaal 0 = uit.
    updates_channel_id: int = 0
    updates_report_secret: str = ""  # header X-Agent-Secret van de hosts
    updates_exec_url: str = ""       # /update van de uitvoerdienst, met prompt_exec_secret
    update_secret: str = ""          # controleert de handtekening van een akkoord

    # Beheerpagina op /admin; leeg = uit.
    admin_password: str = ""
    # De tekst van alle berichten lezen (AI-kanalen, kanalen meelezen op de beheerpagina).
    message_content_intent: bool = False

    web_port: int = 8688
    webhook_secret: str = ""
    data_dir: str = "/data"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def jellyfin_enabled(self) -> bool:
        return bool(self.jellyfin_url and self.jellyfin_api_key)

    @property
    def ai_enabled(self) -> bool:
        return bool(self.ai_url and self.ai_model)

    @property
    def agent_enabled(self) -> bool:
        return bool(self.agent_url and self.agent_secret)

    @property
    def approvals_enabled(self) -> bool:
        return bool(self.agent_enabled and self.agent_channel_id and self.prompt_user_ids)

    def may_prompt(self, user_id: int) -> bool:
        return bool(self.prompt_url and self.prompt_secret) and user_id in self.prompt_user_ids

    @property
    def updates_enabled(self) -> bool:
        return bool(self.updates_channel_id and self.updates_report_secret and self.updates_exec_url
                    and self.update_secret and self.prompt_exec_secret and self.prompt_user_ids)

    @property
    def needs_message_content(self) -> bool:
        """Nodig om de tekst van alle berichten te lezen: in AI-kanalen, of als het expliciet aan staat."""
        return self.message_content_intent or (self.ai_enabled and bool(self.ai_channel_ids))

    @classmethod
    def from_env(cls) -> "Config":
        jellyseerr_url = _url("JELLYSEERR_URL")
        jellyfin_url = _url("JELLYFIN_URL")
        cfg = cls(
            discord_token=_str("DISCORD_TOKEN"),
            guild_id=_int("GUILD_ID"),
            jellyseerr_url=jellyseerr_url,
            jellyseerr_api_key=_str("JELLYSEERR_API_KEY"),
            jellyseerr_public_url=_url("JELLYSEERR_PUBLIC_URL", jellyseerr_url),
            jellyfin_url=jellyfin_url,
            jellyfin_api_key=_str("JELLYFIN_API_KEY"),
            jellyfin_public_url=_url("JELLYFIN_PUBLIC_URL", jellyfin_url),
            admin_role_ids=_ids("ADMIN_ROLE_IDS"),
            invite_role_ids=_ids("INVITE_ROLE_IDS"),
            member_role_id=_int("MEMBER_ROLE_ID"),
            request_channel_id=_int("REQUEST_CHANNEL_ID"),
            admin_channel_id=_int("ADMIN_CHANNEL_ID"),
            announce_channel_id=_int("ANNOUNCE_CHANNEL_ID"),
            invite_channel_id=_int("INVITE_CHANNEL_ID"),
            leave_channel_id=_int("LEAVE_CHANNEL_ID"),
            timezone=_str("TZ", "Europe/Amsterdam"),
            report_time=_str("REPORT_TIME", "18:00"),
            digest=_str("DIGEST", "weekly").lower(),
            digest_day=WEEKDAYS.get(_str("DIGEST_DAY", "vrijdag").lower(), -1),
            digest_channel_id=_int("DIGEST_CHANNEL_ID"),
            inactive_days=_int("INACTIVE_DAYS", 60),
            watching_channel_id=_int("WATCHING_CHANNEL_ID"),
            watching_ignore_users=_names("WATCHING_IGNORE_USERS"),
            forward_user_id=_int("FORWARD_USER_ID"),
            mod_role_ids=_ids("MOD_ROLE_IDS"),
            mod_log_channel_id=_int("MOD_LOG_CHANNEL_ID"),
            warn_timeout_after=_int("WARN_TIMEOUT_AFTER", 3),
            warn_timeout_minutes=_int("WARN_TIMEOUT_MINUTES", 60),
            ai_url=ai_base_url(_str("AI_URL")),
            ai_model=_str("AI_MODEL"),
            ai_api_key=_str("AI_API_KEY"),
            ai_system_prompt=_str("AI_SYSTEM_PROMPT") or DEFAULT_SYSTEM_PROMPT,
            ai_channel_ids=_ids("AI_CHANNEL_IDS"),
            ai_role_ids=_ids("AI_ROLE_IDS"),
            ai_dm=_bool("AI_DM", True),
            ai_history=_int("AI_HISTORY", 12),
            ai_max_tokens=_int("AI_MAX_TOKENS", 800),
            ai_timeout=_int("AI_TIMEOUT", 90),
            ai_rate_limit=_int("AI_RATE_LIMIT", 6),
            agent_url=_str("AGENT_URL"),
            agent_secret=_str("AGENT_SECRET"),
            agent_role_ids=_ids("AGENT_ROLE_IDS"),
            agent_rate_limit=_int("AGENT_RATE_LIMIT", 3),
            agent_timeout=_int("AGENT_TIMEOUT", 600),
            agent_channel_id=_int("AGENT_CHANNEL_ID", _int("UPDATES_CHANNEL_ID")),
            prompt_url=_str("PROMPT_URL"),
            prompt_secret=_str("PROMPT_SECRET"),
            prompt_user_ids=_ids("PROMPT_USER_IDS"),
            prompt_timeout=_int("PROMPT_TIMEOUT", 600),
            prompt_exec_url=_str("PROMPT_EXEC_URL"),
            prompt_exec_secret=_str("PROMPT_EXEC_SECRET"),
            updates_channel_id=_int("UPDATES_CHANNEL_ID"),
            updates_report_secret=_str("UPDATES_REPORT_SECRET"),
            updates_exec_url=_str("UPDATES_EXEC_URL"),
            update_secret=_str("UPDATE_SECRET"),
            admin_password=_str("ADMIN_PASSWORD"),
            message_content_intent=_bool("MESSAGE_CONTENT_INTENT"),
            web_port=_int("WEB_PORT", 8688),
            webhook_secret=_str("WEBHOOK_SECRET"),
            data_dir=_str("DATA_DIR", "/data"),
        )
        missing = [
            name
            for name, value in (
                ("DISCORD_TOKEN", cfg.discord_token),
                ("GUILD_ID", cfg.guild_id),
                ("JELLYSEERR_URL", cfg.jellyseerr_url),
                ("JELLYSEERR_API_KEY", cfg.jellyseerr_api_key),
                ("WEBHOOK_SECRET", cfg.webhook_secret),
            )
            if not value
        ]
        if missing:
            raise SystemExit(f"Ontbrekende configuratie: {', '.join(missing)}")
        problems = []
        if cfg.digest not in DIGEST_MODES:
            problems.append(f"DIGEST moet daily, weekly of off zijn, niet '{cfg.digest}'")
        if cfg.digest_day < 0:
            problems.append(f"DIGEST_DAY is geen weekdag: '{_str('DIGEST_DAY')}'")
        if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", cfg.report_time):
            problems.append(f"REPORT_TIME moet HH:MM zijn, niet '{cfg.report_time}'")
        try:
            ZoneInfo(cfg.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            problems.append(f"TZ is geen bekende tijdzone: '{cfg.timezone}'")
        if cfg.ai_url and not cfg.ai_model:
            problems.append("AI_URL is ingesteld maar AI_MODEL niet (bv. AI_MODEL=llama3.1:8b)")
        if not 0 < cfg.warn_timeout_minutes <= 28 * 24 * 60:
            problems.append("WARN_TIMEOUT_MINUTES moet tussen 1 en 40320 (28 dagen) liggen")
        if cfg.agent_url and not cfg.agent_secret:
            problems.append("AGENT_URL is ingesteld maar AGENT_SECRET niet")
        if cfg.agent_url and not re.match(r"https?://", cfg.agent_url):
            problems.append(f"AGENT_URL moet met http:// of https:// beginnen, niet '{cfg.agent_url}'")
        if not 30 <= cfg.agent_timeout <= 840:
            problems.append("AGENT_TIMEOUT moet tussen 30 en 840 seconden liggen")
        if cfg.prompt_url and not (cfg.prompt_secret and cfg.prompt_user_ids):
            problems.append("PROMPT_URL is ingesteld maar PROMPT_SECRET of PROMPT_USER_IDS niet")
        if cfg.prompt_url and not re.match(r"https?://", cfg.prompt_url):
            problems.append(f"PROMPT_URL moet met http:// of https:// beginnen, niet '{cfg.prompt_url}'")
        if cfg.prompt_exec_url and not cfg.prompt_exec_secret:
            problems.append("PROMPT_EXEC_URL is ingesteld maar PROMPT_EXEC_SECRET niet")
        if cfg.prompt_exec_url and not re.match(r"https?://", cfg.prompt_exec_url):
            problems.append(f"PROMPT_EXEC_URL moet met http:// of https:// beginnen, niet '{cfg.prompt_exec_url}'")
        if cfg.updates_channel_id and not cfg.updates_enabled:
            problems.append("UPDATES_CHANNEL_ID is ingesteld, maar UPDATES_REPORT_SECRET, UPDATES_EXEC_URL, UPDATE_SECRET, "
                            "PROMPT_EXEC_SECRET of PROMPT_USER_IDS niet")
        if cfg.updates_exec_url and not re.match(r"https?://", cfg.updates_exec_url):
            problems.append(f"UPDATES_EXEC_URL moet met http:// of https:// beginnen, niet '{cfg.updates_exec_url}'")
        if cfg.updates_enabled and cfg.updates_report_secret in (cfg.update_secret, cfg.prompt_exec_secret):
            problems.append("UPDATES_REPORT_SECRET moet een eigen geheim zijn, niet UPDATE_SECRET of PROMPT_EXEC_SECRET")
        if not 30 <= cfg.prompt_timeout <= 840:
            problems.append("PROMPT_TIMEOUT moet tussen 30 en 840 seconden liggen")
        if cfg.admin_password and len(cfg.admin_password) < 12:
            problems.append("ADMIN_PASSWORD moet minstens 12 tekens hebben")
        if problems:
            raise SystemExit("Ongeldige configuratie: " + "; ".join(problems))
        return cfg
