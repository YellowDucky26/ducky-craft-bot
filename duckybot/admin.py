"""Beheerpagina op /admin: status, integraties, gekoppelde accounts, moderatie en live verkeer.

Inloggen met ADMIN_PASSWORD. De sessie is een ondertekend cookie (HMAC met een sleutel die
afhangt van het wachtwoord), dus een nieuw wachtwoord logt iedereen uit. Zonder ADMIN_PASSWORD
staat de pagina uit.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections import defaultdict, deque
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable
from urllib.parse import urlsplit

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
            ("Message Content Intent", "aan" if bot.intents.message_content else "uit (niet nodig)"),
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
        resp = web.StreamResponse(headers={
            "Content-Type": "text/event-stream", "Cache-Control": "no-store", "X-Accel-Buffering": "no",
        })
        secure_headers(resp)
        await resp.prepare(request)
        queue = bot.traffic.subscribe()
        stop = asyncio.ensure_future(closing.wait())
        try:
            while not closing.is_set():
                get = asyncio.ensure_future(queue.get())
                done, _ = await asyncio.wait({get, stop}, timeout=20, return_when=asyncio.FIRST_COMPLETED)
                if get in done:
                    event = get.result()
                    data = json.dumps(asdict(event), ensure_ascii=False, default=str)
                    await resp.write(f"id: {event.id}\ndata: {data}\n\n".encode())
                else:
                    get.cancel()
                    if not done:
                        await resp.write(b": ping\n\n")  # houdt proxy's en de verbinding wakker
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            stop.cancel()
            bot.traffic.unsubscribe(queue)
        return resp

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
