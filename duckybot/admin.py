"""Beheerpagina op /admin: status, integraties, gekoppelde accounts, moderatie en live verkeer.

Inloggen met ADMIN_PASSWORD. De sessie is een ondertekend cookie (HMAC met een sleutel die
afhangt van het wachtwoord), dus een nieuw wachtwoord logt iedereen uit. Zonder ADMIN_PASSWORD
staat de pagina uit.
"""
import asyncio
import hashlib
import hmac
import io
import json
import logging
import secrets
import time
from collections import defaultdict, deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable
from urllib.parse import unquote, urlsplit

import discord
from aiohttp import web

from . import __version__
from .activity import as_dicts
from .config import Config

if TYPE_CHECKING:
    from .bot import DuckyBot

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "admin_static"
COOKIE = "kwakkel_admin"
SESSION_SECONDS = 7 * 24 * 3600
LOGIN_ATTEMPTS = 5            # mislukte pogingen per IP ...
LOGIN_WINDOW = 10 * 60        # ... binnen zoveel seconden
INTEGRATION_CACHE = 15        # seconden
CHECK_TIMEOUT = 6

CSP = (
    "default-src 'self'; img-src 'self' data: https://cdn.discordapp.com https://media.discordapp.net; "
    "style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
    "form-action 'self'"
)
MAX_DM = 2000            # Discord-limiet voor één bericht
MAX_FILES = 10           # Discord-limiet voor bijlagen per bericht
DM_UPLOAD_LIMIT = 10 * 1024 * 1024  # bots: 10 MB per bericht; in een geboostte server meer
HISTORY_PAGE = 50
MEMBER_RESULTS = 20
# Verplichte header bij POST naar de API: een andere site kan die niet meesturen zonder CORS-toestemming.
CSRF_HEADER = "X-Kwakkel"
STATIC_TYPES = {".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml", ".html": "text/html"}


# --- sessies -------------------------------------------------------------------

def session_key(cfg: Config, salt: str) -> bytes:
    return hashlib.sha256(f"kwakkel-admin\0{salt}\0{cfg.admin_password}\0{cfg.webhook_secret}".encode()).digest()


def make_token(key: bytes, now: float) -> str:
    expires = str(int(now) + SESSION_SECONDS)
    return f"{expires}.{hmac.new(key, expires.encode(), hashlib.sha256).hexdigest()}"


def valid_token(key: bytes, token: str, now: float) -> bool:
    expires, _, signature = (token or "").partition(".")
    if not expires.isdigit() or int(expires) < now:
        return False
    expected = hmac.new(key, expires.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)


class LoginLimiter:
    def __init__(self) -> None:
        self._fails: dict[str, deque[float]] = defaultdict(deque)

    def blocked(self, ip: str, now: float) -> bool:
        fails = self._fails[ip]
        while fails and now - fails[0] > LOGIN_WINDOW:
            fails.popleft()
        return len(fails) >= LOGIN_ATTEMPTS

    def fail(self, ip: str, now: float) -> None:
        self._fails[ip].append(now)

    def reset(self, ip: str) -> None:
        self._fails.pop(ip, None)


# --- gegevens ------------------------------------------------------------------

def channel_label(bot: "DuckyBot", channel_id: int) -> str:
    if not channel_id:
        return "niet ingesteld"
    channel = bot.get_channel(channel_id)
    return f"#{channel.name}" if channel is not None and getattr(channel, "name", None) else f"kanaal {channel_id}"


def role_labels(bot: "DuckyBot", role_ids: frozenset[int]) -> str:
    if not role_ids:
        return "geen"
    guild = bot.get_guild(bot.config.guild_id)
    names = []
    for role_id in sorted(role_ids):
        role = guild.get_role(role_id) if guild else None
        names.append(f"@{role.name}" if role else str(role_id))
    return ", ".join(names)


def user_label(bot: "DuckyBot", user_id: int) -> str:
    user = bot.get_user(user_id)
    return f"@{user.name}" if user else str(user_id)


def ago(ts: float | None) -> str:
    if not ts:
        return "nog nooit"
    seconds = int(time.time() - ts)
    if seconds < 60:
        return "zojuist"
    for size, one, many in ((86400, "dag", "dagen"), (3600, "uur", "uur"), (60, "minuut", "minuten")):
        if seconds >= size:
            n = seconds // size
            return f"{n} {one if n == 1 else many} geleden"
    return "zojuist"


def integration(id_: str, name: str, state: str, summary: str, details: list[tuple[str, str]]) -> dict[str, Any]:
    return {"id": id_, "name": name, "state": state, "summary": summary, "details": [list(d) for d in details]}


async def checked(coro: Awaitable[Any]) -> tuple[Any, str | None]:
    try:
        return await asyncio.wait_for(coro, CHECK_TIMEOUT), None
    except asyncio.TimeoutError:
        return None, f"geen antwoord binnen {CHECK_TIMEOUT} s"
    except Exception as exc:  # noqa: BLE001 - elke fout is hier een status, geen crash
        return None, str(exc)[:200] or type(exc).__name__


async def integrations(bot: "DuckyBot") -> list[dict[str, Any]]:
    cfg = bot.config
    out: list[dict[str, Any]] = []
    guild = bot.get_guild(cfg.guild_id)

    # Discord
    latency = bot.latency * 1000 if bot.is_ready() and bot.latency == bot.latency else None  # NaN vóór de eerste hartslag
    out.append(integration(
        "discord", "Discord", "ok" if bot.is_ready() else "fout",
        f"Verbonden met {guild.name}" if guild else "Niet verbonden",
        [
            ("Server", guild.name if guild else str(cfg.guild_id)),
            ("Latentie", f"{latency:.0f} ms" if latency is not None else "onbekend"),
            ("Leden", str(guild.member_count) if guild and guild.member_count else "onbekend"),
            ("Slash-commando's", str(bot.synced_commands)),
            ("Message Content Intent", "aan" if bot.intents.message_content
             else "uit: in kanalen zie je de tekst van leden niet (MESSAGE_CONTENT_INTENT)"),
        ],
    ))

    # Jellyseerr en Jellyfin tegelijk controleren
    checks: dict[str, Awaitable[Any]] = {"seerr": bot.seerr.status()}
    if bot.jellyfin:
        checks["jellyfin"] = bot.jellyfin.system_info()
    if bot.ai:
        checks["ai"] = bot.ai.models()
    results = dict(zip(checks, await asyncio.gather(*(checked(c) for c in checks.values()))))

    status, error = results["seerr"]
    out.append(integration(
        "jellyseerr", "Jellyseerr", "fout" if error else "ok",
        f"Niet bereikbaar: {error}" if error else f"Versie {status.get('version', '?')}",
        [
            ("Adres", cfg.jellyseerr_public_url),
            ("Gekoppelde accounts", str(len(bot.links.all()))),
        ],
    ))

    if bot.jellyfin:
        info, error = results["jellyfin"]
        out.append(integration(
            "jellyfin", "Jellyfin", "fout" if error else "ok",
            f"Niet bereikbaar: {error}" if error else f"{info.get('ServerName', 'Jellyfin')}, versie {info.get('Version', '?')}",
            [("Adres", cfg.jellyfin_public_url)],
        ))
    else:
        out.append(integration("jellyfin", "Jellyfin", "uit", "Niet ingesteld",
                               [("Aanzetten", "JELLYFIN_URL en JELLYFIN_API_KEY")]))

    chat = bot.get_cog("Chat")
    if bot.ai:
        models, error = results["ai"]
        if error:
            state, summary = "fout", f"Niet bereikbaar: {error}"
        elif models and cfg.ai_model not in models:
            state, summary = "fout", f"Model {cfg.ai_model} niet gevonden"
        else:
            state, summary = "ok", f"Model {cfg.ai_model}"
        stats = getattr(chat, "stats", {})
        details = [
            ("Adres", cfg.ai_url),
            ("Model", cfg.ai_model),
            ("Chatkanalen", ", ".join(channel_label(bot, c) for c in sorted(cfg.ai_channel_ids)) or "alleen pings en replies"),
            ("DM's", "aan" if cfg.ai_dm else "uit"),
            ("Wie mag chatten", role_labels(bot, cfg.ai_role_ids) if cfg.ai_role_ids else "iedereen"),
            ("Antwoorden sinds start", str(stats.get("answers", 0))),
        ]
        if stats.get("last_ms"):
            details.append(("Laatste antwoord duurde", f"{stats['last_ms'] / 1000:.1f} s"))
        if models and cfg.ai_model not in models:
            details.append(("Beschikbare modellen", ", ".join(models[:12])))
        if stats.get("last_error"):
            details.append(("Laatste fout", stats["last_error"]))
        out.append(integration("ai", "Lokale AI", state, summary, details))
    else:
        out.append(integration("ai", "Lokale AI", "uit", "Niet ingesteld",
                               [("Aanzetten", "AI_URL en AI_MODEL, bv. http://ollama:11434 en llama3.1:8b")]))

    seerr_hook = bot.traffic.last("webhook")
    out.append(integration(
        "webhook", "Meldingen van buiten", "ok" if cfg.webhook_secret else "fout",
        f"Laatste melding {ago(seerr_hook.ts if seerr_hook else None)}",
        [
            ("Jellyseerr-webhook", "/webhook/jellyseerr"),
            ("Andere diensten", "/notify"),
            ("Poort", str(cfg.web_port)),
        ],
    ))

    counts = bot.moderation.counts()
    escalation = (f"time-out van {cfg.warn_timeout_minutes} min na elke {cfg.warn_timeout_after} waarschuwingen"
                  if cfg.warn_timeout_after else "uit")
    out.append(integration(
        "moderation", "Moderatie", "ok", f"{sum(counts.values())} cases",
        [
            ("Modlog", channel_label(bot, cfg.mod_log_channel_id or cfg.admin_channel_id)),
            ("Moderatorrollen", role_labels(bot, cfg.mod_role_ids)),
            ("Automatisch", escalation),
        ],
    ))

    out.append(integration(
        "forward", "Doorsturen", "ok" if cfg.forward_user_id else "uit",
        f"DM's en pings naar {user_label(bot, cfg.forward_user_id)}" if cfg.forward_user_id else "Niet ingesteld",
        [("Let op", "berichten waarop de AI antwoordt worden niet doorgestuurd")] if cfg.forward_user_id and bot.ai else [],
    ))

    days = ("maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag")
    digest = {"daily": f"elke dag om {cfg.report_time}",
              "weekly": f"elke {days[cfg.digest_day]} om {cfg.report_time}", "off": "uit"}[cfg.digest]
    out.append(integration(
        "schedule", "Geplande berichten", "ok" if bot.jellyfin else "uit",
        f"Overzicht {digest}" if bot.jellyfin else "Vereist Jellyfin",
        [
            ("Nieuwe titels", digest),
            ("Kanaal", channel_label(bot, cfg.digest_channel_id or cfg.announce_channel_id)),
            ("Inactieve accounts", f"op de 1e, na {cfg.inactive_days} dagen" if cfg.inactive_days else "uit"),
            ("Begint te kijken", channel_label(bot, cfg.watching_channel_id) if cfg.watching_channel_id else "uit"),
        ],
    ))
    return out


def overview(bot: "DuckyBot") -> dict[str, Any]:
    cfg = bot.config
    guild = bot.get_guild(cfg.guild_id)
    me = bot.user
    day = bot.traffic.counts(time.time() - 86400)
    return {
        "name": me.display_name if me else "Kwakkel",
        "avatar": me.display_avatar.url if me else None,
        "version": __version__,
        "ready": bot.is_ready(),
        "started_at": bot.started_at,
        "latency_ms": round(bot.latency * 1000) if bot.is_ready() and bot.latency == bot.latency else None,
        "guild": guild.name if guild else None,
        "guild_icon": guild.icon.url if guild and guild.icon else None,
        "members": guild.member_count if guild else None,
        "online": getattr(bot, "online_count", None),
        "last_24h": day,
    }


async def accounts(bot: "DuckyBot") -> dict[str, Any]:
    cfg = bot.config
    guild = bot.get_guild(cfg.guild_id)
    departed = set(bot.state.get("departed", []))
    linked_seerr: set[int] = set()
    rows = []
    for discord_id, link in bot.links.all().items():
        member = guild.get_member(discord_id) if guild else None
        user = member or bot.get_user(discord_id)
        linked_seerr.add(link["seerr_id"])
        rows.append({
            "discord_id": str(discord_id),
            "display_name": member.display_name if member else (user.display_name if user else None),
            "username": user.name if user else None,
            "avatar": user.display_avatar.url if user else None,
            "in_server": member is not None,
            "departed": discord_id in departed,
            "joined_at": member.joined_at.timestamp() if member and member.joined_at else None,
            "seerr_id": link["seerr_id"],
            "seerr_name": link["name"],
            "seerr_url": f"{cfg.jellyseerr_public_url}/users/{link['seerr_id']}",
            "warnings": len(bot.moderation.for_user(discord_id, "warn")),
        })
    rows.sort(key=lambda r: (not r["in_server"], (r["display_name"] or r["seerr_name"]).casefold()))

    users, error = await checked(bot.seerr.all_users())
    unlinked = [
        {"seerr_id": u["id"], "name": u.get("displayName") or u.get("username") or u.get("email") or f"#{u['id']}",
         "url": f"{cfg.jellyseerr_public_url}/users/{u['id']}"}
        for u in users or [] if u.get("id") not in linked_seerr
    ]
    return {"linked": rows, "unlinked": unlinked, "unlinked_error": error}


def moderation(bot: "DuckyBot") -> dict[str, Any]:
    return {"cases": bot.moderation.recent(200), "counts": bot.moderation.counts()}


# --- gesprekken --------------------------------------------------------------------

def serialize_message(bot: "DuckyBot", message: discord.Message) -> dict[str, Any]:
    me = bot.user.id if bot.user else 0
    author = message.author
    from_user = author.id != me
    empty = not (message.content or message.embeds or message.attachments or message.stickers)
    return {
        "id": str(message.id),
        "author": {
            "id": str(author.id),
            "name": getattr(author, "display_name", None) or getattr(author, "name", "?"),
            "avatar": author.display_avatar.url if getattr(author, "display_avatar", None) else None,
            "bot": bool(getattr(author, "bot", False)),
        },
        # Zonder Message Content Intent geeft Discord bij kanaalberichten van anderen geen inhoud.
        "content_hidden": empty and from_user and not bot.intents.message_content and message.guild is not None,
        "ts": message.created_at.timestamp(),
        "edited": message.edited_at is not None,
        "from_user": from_user,
        "text": message.content,
        "embeds": [
            {"title": e.title or "", "description": (e.description or "")[:1500], "url": e.url or ""}
            for e in message.embeds if e.title or e.description
        ],
        "attachments": [
            {"name": a.filename, "url": a.url, "image": (a.content_type or "").startswith("image/")}
            for a in message.attachments
        ],
        "stickers": [s.name for s in message.stickers],
        "buttons": bool(message.components),
        "via_admin": bot.conversations.sent_by_admin(message.id),
    }


async def dm_channel(bot: "DuckyBot", user_id: int) -> tuple[discord.User, discord.DMChannel]:
    user = bot.get_user(user_id) or await bot.fetch_user(user_id)
    channel = user.dm_channel or await user.create_dm()
    return user, channel


# --- versturen (DM's en kanalen) --------------------------------------------------------

@dataclass
class Outgoing:
    text: str = ""
    files: list[tuple[str, bytes]] = field(default_factory=list)
    pings: bool = False


class OutgoingError(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status = status
        self.text = text


def human_size(size: int) -> str:
    return f"{size / 1024 / 1024:.0f} MB" if size >= 1024 * 1024 else f"{size // 1024} kB"


async def read_outgoing(request: web.Request, upload_limit: int) -> Outgoing:
    """Tekst en bijlagen uit JSON of multipart/form-data; bijlagen samen hooguit ``upload_limit`` bytes."""
    out = Outgoing()
    if request.content_type == "application/json":
        try:
            body = await request.json()
        except ValueError:
            raise OutgoingError(400, "Geen geldige JSON.")
        if not isinstance(body, dict):
            raise OutgoingError(400, "Verwacht een JSON-object.")
        out.text = str(body.get("text") or "").strip()
        out.pings = body.get("pings") is True
    elif request.content_type == "multipart/form-data":
        reader = await request.multipart()
        total = 0
        async for part in reader:
            if part.name == "text":
                out.text = (await part.text())[: MAX_DM * 2].strip()
            elif part.name == "pings":
                out.pings = (await part.text()).strip() in ("1", "true", "on")
            elif part.name == "files" and part.filename:
                if len(out.files) >= MAX_FILES:
                    raise OutgoingError(400, f"Hooguit {MAX_FILES} bijlagen per bericht.")
                chunks = []
                while chunk := await part.read_chunk(256 * 1024):
                    total += len(chunk)
                    if total > upload_limit:
                        raise OutgoingError(413, f"De bijlagen zijn samen groter dan {human_size(upload_limit)}; "
                                                 "dat laat Discord hier niet toe.")
                    chunks.append(chunk)
                # alleen de naam, geen (gecodeerd) pad; ook niet met Windows-backslashes
                name = Path(unquote(part.filename).replace("\\", "/")).name[:100] or "bestand"
                out.files.append((name, b"".join(chunks)))
    else:
        raise OutgoingError(415, "Stuur JSON of een formulier met bestanden.")
    if not out.text and not out.files:
        raise OutgoingError(400, "Het bericht is leeg.")
    if len(out.text) > MAX_DM:
        raise OutgoingError(400, f"Een bericht mag hooguit {MAX_DM} tekens hebben.")
    return out


async def deliver(channel: discord.abc.Messageable, out: Outgoing) -> discord.Message:
    files = [discord.File(io.BytesIO(data), filename=name) for name, data in out.files]
    mentions = discord.AllowedMentions.all() if out.pings else discord.AllowedMentions.none()
    return await channel.send(out.text or None, files=files, allowed_mentions=mentions)


# --- kanalen ----------------------------------------------------------------------------

SENDABLE = (discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.Thread)


def channel_kind(channel: Any) -> str:
    if isinstance(channel, discord.Thread):
        return "draadje"
    if isinstance(channel, discord.ForumChannel):
        return "forum"
    if isinstance(channel, discord.StageChannel):
        return "podium"
    if isinstance(channel, discord.VoiceChannel):
        return "spraak"
    if isinstance(channel, discord.TextChannel) and channel.is_news():
        return "aankondigingen"
    return "tekst"


def channel_info(channel: Any, me: discord.Member) -> dict[str, Any]:
    perms = channel.permissions_for(me)
    in_thread = isinstance(channel, discord.Thread)
    sendable = isinstance(channel, SENDABLE)
    return {
        "id": str(channel.id),
        "name": channel.name,
        "kind": channel_kind(channel),
        "topic": getattr(channel, "topic", None) or "",
        "can_read": sendable and perms.read_message_history,
        "can_send": sendable and (perms.send_messages_in_threads if in_thread else perms.send_messages),
        "can_attach": sendable and perms.attach_files,
        "can_ping_everyone": perms.mention_everyone,
    }


def list_channels(bot: "DuckyBot") -> list[dict[str, Any]]:
    """Alle kanalen waar de bot kan kijken, per categorie, met actieve draadjes onder hun kanaal."""
    guild = bot.get_guild(bot.config.guild_id)
    me = guild.me if guild else None
    if guild is None or me is None:
        return []
    threads: dict[int, list[discord.Thread]] = {}
    for thread in guild.threads:
        if not thread.archived and thread.permissions_for(me).view_channel:
            threads.setdefault(thread.parent_id, []).append(thread)
    categories = []
    for category, channels in guild.by_category():
        rows = []
        for channel in channels:
            if not isinstance(channel, (*SENDABLE, discord.ForumChannel)) or not channel.permissions_for(me).view_channel:
                continue
            info = channel_info(channel, me)
            info["threads"] = [channel_info(t, me) for t in sorted(threads.get(channel.id, []), key=lambda t: t.name.casefold())]
            if info["kind"] == "forum" and not info["threads"]:
                continue  # een forum zonder open draadjes heeft hier niets te bieden
            rows.append(info)
        if rows:
            categories.append({"id": str(category.id) if category else None,
                               "name": category.name if category else "Zonder categorie", "channels": rows})
    return categories


def resolve_channel(bot: "DuckyBot", channel_id: int) -> Any:
    guild = bot.get_guild(bot.config.guild_id)
    channel = guild.get_channel_or_thread(channel_id) if guild else None
    if channel is None or guild is None or guild.me is None or not channel.permissions_for(guild.me).view_channel:
        return None
    return channel


def search_members(bot: "DuckyBot", query: str) -> list[dict[str, Any]]:
    guild = bot.get_guild(bot.config.guild_id)
    if guild is None:
        return []
    needle = query.casefold().strip()
    out = []
    for member in guild.members:
        if member.bot:
            continue
        names = (member.name, member.display_name, member.global_name or "")
        if needle and not any(needle in n.casefold() for n in names) and needle != str(member.id):
            continue
        out.append({
            "user_id": str(member.id), "name": member.display_name, "username": member.name,
            "avatar": member.display_avatar.url, "linked": bot.links.get(member.id) is not None,
        })
    out.sort(key=lambda m: m["name"].casefold())
    return out[:MEMBER_RESULTS]


# --- de app ----------------------------------------------------------------------

def setup_admin(app: web.Application, bot: "DuckyBot") -> None:
    cfg = bot.config
    if not cfg.admin_password:
        async def disabled(_request: web.Request) -> web.Response:
            return web.Response(text="De beheerpagina staat uit. Stel ADMIN_PASSWORD in (minstens 12 tekens) en herstart de bot.",
                                status=404)
        app.router.add_get("/admin", disabled)
        return

    salt = bot.state.get("admin_salt")
    if not salt:
        salt = secrets.token_hex(16)
        bot.state.set("admin_salt", salt)
    key = session_key(cfg, salt)
    limiter = LoginLimiter()
    cache: dict[str, Any] = {"at": 0.0, "data": None}
    closing = asyncio.Event()

    def is_https(request: web.Request) -> bool:
        return request.secure or request.headers.get("X-Forwarded-Proto", "").lower() == "https"

    def client_ip(request: web.Request) -> str:
        return request.remote or "?"

    def authed(request: web.Request) -> bool:
        return valid_token(key, request.cookies.get(COOKIE, ""), time.time())

    def same_origin(request: web.Request) -> bool:
        origin = request.headers.get("Origin")
        return origin is None or urlsplit(origin).netloc == request.host

    def secure_headers(resp: web.StreamResponse) -> web.StreamResponse:
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        # same-origin, niet no-referrer: anders sturen browsers "Origin: null" bij het inlogformulier
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    def page(name: str) -> web.Response:
        return secure_headers(web.Response(body=(STATIC / name).read_bytes(), content_type="text/html", charset="utf-8"))

    def api(handler: Callable[[web.Request], Awaitable[web.StreamResponse]]):
        async def wrapped(request: web.Request) -> web.StreamResponse:
            if not authed(request):
                return secure_headers(web.json_response({"error": "niet ingelogd"}, status=401))
            resp = await handler(request)
            return resp if resp.prepared else secure_headers(resp)  # een stream heeft ze al
        return wrapped

    def json_response(data: Any) -> web.Response:
        return web.json_response(data, dumps=lambda d: json.dumps(d, ensure_ascii=False, default=str))

    # pagina's
    async def index(request: web.Request) -> web.StreamResponse:
        if request.path == "/admin":
            raise web.HTTPFound("/admin/")
        return page("index.html" if authed(request) else "login.html")

    async def static(request: web.Request) -> web.StreamResponse:
        name = request.match_info["name"]
        path = STATIC / name
        if "/" in name or name.startswith(".") or path.suffix not in STATIC_TYPES or not path.is_file():
            raise web.HTTPNotFound()
        resp = web.Response(body=path.read_bytes(), content_type=STATIC_TYPES[path.suffix])
        resp.headers["Cache-Control"] = "no-cache"
        return secure_headers(resp)

    async def login(request: web.Request) -> web.StreamResponse:
        now = time.time()
        ip = client_ip(request)
        if not same_origin(request):
            raise web.HTTPForbidden(text="andere herkomst")
        if limiter.blocked(ip, now):
            bot.traffic.record("in", "beheer", "Inlogpoging geblokkeerd", status="fout", actor=ip)
            raise web.HTTPFound("/admin/?fout=wacht")
        form = await request.post()
        password = str(form.get("password", ""))
        if not hmac.compare_digest(password.encode(), cfg.admin_password.encode()):
            limiter.fail(ip, now)
            bot.traffic.record("in", "beheer", "Inloggen mislukt", status="fout", actor=ip)
            log.warning("Mislukte inlogpoging op de beheerpagina vanaf %s", ip)
            raise web.HTTPFound("/admin/?fout=wachtwoord")
        limiter.reset(ip)
        bot.traffic.record("in", "beheer", "Ingelogd op de beheerpagina", actor=ip)
        resp = web.HTTPFound("/admin/")
        resp.set_cookie(COOKIE, make_token(key, now), max_age=SESSION_SECONDS, path="/admin",
                        httponly=True, samesite="Strict", secure=is_https(request))
        raise resp

    async def logout(request: web.Request) -> web.StreamResponse:
        if not same_origin(request):
            raise web.HTTPForbidden(text="andere herkomst")
        resp = web.HTTPFound("/admin/")
        resp.del_cookie(COOKIE, path="/admin")
        raise resp

    # API
    async def api_overview(_request: web.Request) -> web.Response:
        return json_response(overview(bot))

    async def api_integrations(request: web.Request) -> web.Response:
        now = time.time()
        if request.query.get("vers") or cache["data"] is None or now - cache["at"] > INTEGRATION_CACHE:
            cache["data"], cache["at"] = await integrations(bot), now
        return json_response({"checked_at": cache["at"], "items": cache["data"]})

    async def api_accounts(_request: web.Request) -> web.Response:
        return json_response(await accounts(bot))

    async def api_moderation(_request: web.Request) -> web.Response:
        return json_response(moderation(bot))

    async def api_activity(request: web.Request) -> web.Response:
        q = request.query
        before = q.get("before")
        events = bot.traffic.recent(
            min(int(q.get("limit", "200") or 200), 500),
            before_id=int(before) if before and before.isdigit() else None,
            direction=q.get("direction") or None,
            status=q.get("status") or None,
            source=q.get("source") or None,
            query=q.get("q") or None,
        )
        return json_response({"events": as_dicts(events)})

    async def api_stream(request: web.Request) -> web.StreamResponse:
        """Live: verkeer als gewone berichten, nieuwe DM's als ``event: dm``."""
        resp = web.StreamResponse(headers={
            "Content-Type": "text/event-stream", "Cache-Control": "no-store", "X-Accel-Buffering": "no",
        })
        secure_headers(resp)
        await resp.prepare(request)
        traffic = bot.traffic.subscribe()
        dms = bot.conversations.subscribe()
        stop = asyncio.ensure_future(closing.wait())
        pending: dict[asyncio.Future, str] = {}
        try:
            while not closing.is_set():
                if "traffic" not in pending.values():
                    pending[asyncio.ensure_future(traffic.get())] = "traffic"
                if "dm" not in pending.values():
                    pending[asyncio.ensure_future(dms.get())] = "dm"
                done, _ = await asyncio.wait({*pending, stop}, timeout=20, return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    await resp.write(b": ping\n\n")  # houdt proxy's en de verbinding wakker
                for task in done:
                    kind = pending.pop(task, None)
                    if kind == "traffic":
                        event = task.result()
                        data = json.dumps(asdict(event), ensure_ascii=False, default=str)
                        await resp.write(f"id: {event.id}\ndata: {data}\n\n".encode())
                    elif kind == "dm":
                        update = task.result()
                        data = json.dumps(update, ensure_ascii=False)
                        await resp.write(f"event: {update.get('type', 'dm')}\ndata: {data}\n\n".encode())
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            stop.cancel()
            for task in pending:
                task.cancel()
            bot.traffic.unsubscribe(traffic)
            bot.conversations.unsubscribe(dms)
        return resp

    def user_id_of(request: web.Request) -> int:
        raw = request.match_info["user_id"]
        if not raw.isdigit():
            raise web.HTTPNotFound()
        return int(raw)

    def error(status: int, text: str) -> web.Response:
        return web.json_response({"error": text}, status=status)

    async def api_conversations(_request: web.Request) -> web.Response:
        return json_response({"items": bot.conversations.all(), "unread": bot.conversations.unread_count()})

    async def api_conversation(request: web.Request) -> web.Response:
        user_id = user_id_of(request)
        before = request.query.get("before", "")
        try:
            user, channel = await dm_channel(bot, user_id)
            messages = [m async for m in channel.history(
                limit=HISTORY_PAGE, before=discord.Object(int(before)) if before.isdigit() else None)]
        except discord.NotFound:
            return error(404, "Deze Discord-gebruiker bestaat niet (meer).")
        except discord.HTTPException as exc:
            return error(502, f"Discord gaf een fout: {exc.text or exc.status}")
        messages.reverse()  # oudste eerst
        if not before:  # alles tot nu is gezien; ook als de serverklok iets achterloopt op Discord
            newest = messages[-1].created_at.timestamp() if messages else 0
            bot.conversations.mark_read(user_id, max(time.time(), newest))
        guild = bot.get_guild(cfg.guild_id)
        member = guild.get_member(user_id) if guild else None
        return json_response({
            "user": {
                "user_id": str(user.id), "name": member.display_name if member else user.display_name,
                "username": user.name, "avatar": user.display_avatar.url, "in_server": member is not None,
                "linked": bot.links.get(user_id) is not None,
            },
            "messages": [serialize_message(bot, m) for m in messages],
            "more": len(messages) == HISTORY_PAGE,
        })

    def post_allowed(request: web.Request) -> bool:
        return same_origin(request) and request.headers.get(CSRF_HEADER) == "1"

    async def api_send(request: web.Request) -> web.Response:
        if not post_allowed(request):
            return error(403, "Verzoek geweigerd.")
        user_id = user_id_of(request)
        try:
            out = await read_outgoing(request, DM_UPLOAD_LIMIT)
            out.pings = False  # in een DM valt niemand te pingen
            user, channel = await dm_channel(bot, user_id)
            if user.bot:
                return error(400, "Een bot kan geen DM's van Kwakkel krijgen.")
            message = await deliver(channel, out)
        except OutgoingError as exc:
            return error(exc.status, exc.text)
        except discord.NotFound:
            return error(404, "Deze Discord-gebruiker bestaat niet (meer).")
        except discord.Forbidden:
            return error(409, "Dit lid accepteert geen DM's van Kwakkel (DM's dicht of geen gedeelde server).")
        except discord.HTTPException as exc:
            return error(502, f"Discord gaf een fout: {exc.text or exc.status}")
        bot.conversations.add_admin_message(message.id)
        bot.traffic.record("in", "beheer", "DM verstuurd via de beheerpagina", actor=client_ip(request),
                           naar=str(user), tekst=out.text, bijlagen=[name for name, _ in out.files])
        return json_response({"message": serialize_message(bot, message)})

    def channel_id_of(request: web.Request) -> int:
        raw = request.match_info["channel_id"]
        if not raw.isdigit():
            raise web.HTTPNotFound()
        return int(raw)

    async def api_channels(_request: web.Request) -> web.Response:
        return json_response({"categories": list_channels(bot), "message_content": bot.intents.message_content})

    async def api_channel(request: web.Request) -> web.Response:
        channel = resolve_channel(bot, channel_id_of(request))
        if channel is None:
            return error(404, "Dit kanaal bestaat niet of Kwakkel kan er niet in kijken.")
        info = channel_info(channel, channel.guild.me)
        messages: list[discord.Message] = []
        if info["can_read"]:
            before = request.query.get("before", "")
            try:
                messages = [m async for m in channel.history(
                    limit=HISTORY_PAGE, before=discord.Object(int(before)) if before.isdigit() else None)]
            except discord.HTTPException as exc:
                return error(502, f"Discord gaf een fout: {exc.text or exc.status}")
            messages.reverse()
        parent = getattr(channel, "parent", None)
        info["parent"] = parent.name if isinstance(channel, discord.Thread) and parent else None
        info["upload_limit"] = channel.guild.filesize_limit
        return json_response({
            "channel": info,
            "message_content": bot.intents.message_content,
            "messages": [serialize_message(bot, m) for m in messages],
            "more": len(messages) == HISTORY_PAGE,
        })

    async def api_channel_send(request: web.Request) -> web.Response:
        if not post_allowed(request):
            return error(403, "Verzoek geweigerd.")
        channel = resolve_channel(bot, channel_id_of(request))
        if channel is None or not isinstance(channel, SENDABLE):
            return error(404, "Dit kanaal bestaat niet of Kwakkel kan er niet in kijken.")
        info = channel_info(channel, channel.guild.me)
        try:
            out = await read_outgoing(request, channel.guild.filesize_limit)
            if not info["can_send"]:
                return error(403, "Kwakkel mag in dit kanaal niet schrijven.")
            if out.files and not info["can_attach"]:
                return error(403, "Kwakkel mag in dit kanaal geen bijlagen plaatsen.")
            message = await deliver(channel, out)
        except OutgoingError as exc:
            return error(exc.status, exc.text)
        except discord.Forbidden:
            return error(403, "Discord weigert het bericht: Kwakkel mist rechten in dit kanaal.")
        except discord.HTTPException as exc:
            return error(502, f"Discord gaf een fout: {exc.text or exc.status}")
        bot.conversations.add_admin_message(message.id)
        bot.traffic.record("in", "beheer", "Bericht verstuurd via de beheerpagina", actor=client_ip(request),
                           naar=f"#{channel.name}", tekst=out.text, bijlagen=[name for name, _ in out.files],
                           pings="aan" if out.pings else None)
        return json_response({"message": serialize_message(bot, message)})

    async def api_members(request: web.Request) -> web.Response:
        return json_response({"items": search_members(bot, request.query.get("q", ""))})

    async def on_shutdown(_app: web.Application) -> None:
        closing.set()

    app.on_shutdown.append(on_shutdown)
    r = app.router
    r.add_get("/admin", index)
    r.add_get("/admin/", index)
    r.add_get("/admin/static/{name}", static)
    r.add_post("/admin/login", login)
    r.add_post("/admin/logout", logout)
    r.add_get("/admin/api/overview", api(api_overview))
    r.add_get("/admin/api/integrations", api(api_integrations))
    r.add_get("/admin/api/accounts", api(api_accounts))
    r.add_get("/admin/api/moderation", api(api_moderation))
    r.add_get("/admin/api/activity", api(api_activity))
    r.add_get("/admin/api/activity/stream", api(api_stream))
    r.add_get("/admin/api/conversations", api(api_conversations))
    r.add_get("/admin/api/conversations/{user_id}", api(api_conversation))
    r.add_post("/admin/api/conversations/{user_id}", api(api_send))
    r.add_get("/admin/api/members", api(api_members))
    r.add_get("/admin/api/channels", api(api_channels))
    r.add_get("/admin/api/channels/{channel_id}", api(api_channel))
    r.add_post("/admin/api/channels/{channel_id}", api(api_channel_send))
