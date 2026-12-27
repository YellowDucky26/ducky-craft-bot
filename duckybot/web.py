"""HTTP-server voor inkomende meldingen (Jellyseerr-webhook en generiek /notify)."""
import hmac
import logging
from typing import TYPE_CHECKING

from aiohttp import web

from . import __version__
from .admin import setup_admin

if TYPE_CHECKING:
    from .bot import DuckyBot

log = logging.getLogger(__name__)


def authorized(request: web.Request, secret: str) -> bool:
    supplied = request.headers.get("Authorization", "")
    if supplied.lower().startswith("bearer "):
        supplied = supplied[7:]
    return bool(secret) and hmac.compare_digest(supplied.strip().encode(), secret.encode())


def create_app(bot: "DuckyBot") -> web.Application:
    secret = bot.config.webhook_secret

    async def read_json(request: web.Request) -> dict:
        if not authorized(request, secret):
            # Zonder deze regel valt een verkeerd ingestelde webhook nergens op.
            log.warning("Geweigerd: %s %s van %s (Authorization-header klopt niet met WEBHOOK_SECRET)",
                        request.method, request.path, request.remote)
            bot.traffic.record("in", "webhook", f"{request.method} {request.path} geweigerd", status="fout",
                                actor=request.remote or "", http=401)
            raise web.HTTPUnauthorized(text="ongeldige Authorization-header")
        try:
            payload = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text="body is geen geldige JSON")
        if not isinstance(payload, dict):
            raise web.HTTPBadRequest(text="verwacht een JSON-object")
        return payload

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "discord": bot.is_ready(), "version": __version__})

    async def jellyseerr_webhook(request: web.Request) -> web.Response:
        payload = await read_json(request)
        cog = bot.get_cog("Notifications")
        notice = await cog.handle_seerr_webhook(payload)  # type: ignore[union-attr]
        bot.traffic.record("in", "webhook", f"Jellyseerr: {notice.heading}", actor=request.remote or "",
                            type=notice.notification_type, titel=notice.title)
        return web.json_response({"ok": True, "type": notice.notification_type})

    async def notify(request: web.Request) -> web.Response:
        payload = await read_json(request)
        cog = bot.get_cog("Notifications")
        summary = f"/notify: {str(payload.get('title') or payload.get('message') or '')[:80]}"
        try:
            delivered = await cog.handle_notify(payload)  # type: ignore[union-attr]
        except (ValueError, TypeError) as exc:
            bot.traffic.record("in", "webhook", summary, status="fout", actor=request.remote or "", fout=str(exc))
            raise web.HTTPBadRequest(text=str(exc))
        bot.traffic.record("in", "webhook", summary, status="ok" if delivered else "fout",
                            actor=request.remote or "", tekst=str(payload.get("message") or ""))
        if not delivered:
            return web.json_response({"ok": False, "error": "afleveren in Discord mislukt"}, status=502)
        return web.json_response({"ok": True})

    async def read_agent(request: web.Request, enabled: bool, secret: str, name: str) -> dict:
        """Aanvraag van homelab-update of n8n, met het gedeelde geheim ``name`` in X-Agent-Secret."""
        if not enabled or not secret:
            raise web.HTTPNotFound(text="staat uit")
        supplied = request.headers.get("X-Agent-Secret", "")
        if not hmac.compare_digest(supplied.encode(), secret.encode()):
            log.warning("Geweigerd: %s van %s (X-Agent-Secret klopt niet met %s)", request.path, request.remote, name)
            bot.traffic.record("in", "webhook", f"{request.path} geweigerd", status="fout",
                               actor=request.remote or "", http=401)
            raise web.HTTPUnauthorized(text="ongeldige X-Agent-Secret")
        try:
            payload = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text="body is geen geldige JSON")
        if not isinstance(payload, dict):
            raise web.HTTPBadRequest(text="verwacht een JSON-object")
        return payload

    async def agent_call(request: web.Request, payload: dict, cog_name: str, summary: str, handler: str,
                         failed: int) -> web.Response:
        cog = bot.get_cog(cog_name)
        if cog is None or not bot.is_ready():
            raise web.HTTPServiceUnavailable(text="nog niet verbonden met Discord")
        summary = f"{summary}: {str(payload.get('name') or payload.get('host') or payload.get('title') or '')[:80]}"
        try:
            ok = await getattr(cog, handler)(payload)
        except ValueError as exc:
            log.warning("%s geweigerd: %s", request.path, exc)
            bot.traffic.record("in", "webhook", summary, status="fout", actor=request.remote or "", fout=str(exc))
            raise web.HTTPBadRequest(text=str(exc))
        bot.traffic.record("in", "webhook", summary, status="ok" if ok else "fout", actor=request.remote or "")
        return web.json_response({"ok": ok}, status=200 if ok else failed)

    async def read_update(request: web.Request) -> dict:
        cfg = bot.config
        return await read_agent(request, cfg.updates_enabled, cfg.updates_report_secret, "UPDATES_REPORT_SECRET")

    async def read_approval(request: web.Request) -> dict:
        return await read_agent(request, bot.config.approvals_enabled, bot.config.agent_secret, "AGENT_SECRET")

    async def updates_overview(request: web.Request) -> web.Response:
        return await agent_call(request, await read_update(request), "Updates", "Updateoverzicht", "handle_overview", 502)

    async def updates_result(request: web.Request) -> web.Response:
        return await agent_call(request, await read_update(request), "Updates", "Uitslag van update", "handle_result", 404)

    async def agent_approval(request: web.Request) -> web.Response:
        return await agent_call(request, await read_approval(request), "Approvals", "Akkoordverzoek", "handle_approval", 502)

    async def agent_result(request: web.Request) -> web.Response:
        return await agent_call(request, await read_approval(request), "Approvals", "Uitslag van agent", "handle_result", 404)

    app = web.Application(client_max_size=256 * 1024)
    app.router.add_get("/health", health)
    app.router.add_post("/webhook/jellyseerr", jellyseerr_webhook)
    app.router.add_post("/notify", notify)
    app.router.add_post("/updates/overview", updates_overview)
    app.router.add_post("/updates/result", updates_result)
    app.router.add_post("/agent/approval", agent_approval)
    app.router.add_post("/agent/result", agent_result)
    setup_admin(app, bot)
    return app


async def start_web_server(bot: "DuckyBot") -> web.AppRunner:
    # Korte shutdown_timeout: open live-streams van de beheerpagina mogen een herstart niet ophouden.
    runner = web.AppRunner(create_app(bot), access_log=None, shutdown_timeout=3)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", bot.config.web_port).start()
    log.info("Webhook-server luistert op poort %d%s", bot.config.web_port,
             "; beheerpagina op /admin" if bot.config.admin_password else "")
    return runner
