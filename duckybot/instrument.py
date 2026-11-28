"""Verkeer vastleggen zonder elke cog aan te passen.

- Uitgaand naar Discord: de REST-client van discord.py (``bot.http.request``) en de
  webhook-adapter waarmee antwoorden op slash-commando's en knoppen worden verstuurd.
- Uitgaand naar Jellyseerr, Jellyfin en de AI: een aiohttp-``TraceConfig`` op de gedeelde sessie.
- Binnenkomend: zie ``DuckyBot.on_interaction`` en ``web.py``.

Alleen paden-sjablonen worden gelogd (``/webhooks/{webhook_id}/{webhook_token}``), nooit
tokens of querystrings: daarin kan een API-sleutel staan.
"""
import json
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urlsplit

import aiohttp
import discord

from .activity import ActivityLog, short

if TYPE_CHECKING:
    from .bot import DuckyBot

# (methode, pad-sjabloon) -> omschrijving
DISCORD_ROUTES: dict[tuple[str, str], str] = {
    ("POST", "/channels/{channel_id}/messages"): "Bericht versturen",
    ("PATCH", "/channels/{channel_id}/messages/{message_id}"): "Bericht bijwerken",
    ("DELETE", "/channels/{channel_id}/messages/{message_id}"): "Bericht verwijderen",
    ("POST", "/channels/{channel_id}/messages/bulk-delete"): "Berichten opruimen",
    ("GET", "/channels/{channel_id}/messages"): "Berichten ophalen",
    ("GET", "/channels/{channel_id}/messages/{message_id}"): "Bericht ophalen",
    ("PUT", "/channels/{channel_id}/messages/{message_id}/reactions/{emoji}/@me"): "Reactie plaatsen",
    ("POST", "/channels/{channel_id}/invites"): "Invite maken",
    ("PATCH", "/channels/{channel_id}"): "Kanaal bijwerken",
    ("GET", "/channels/{channel_id}"): "Kanaal ophalen",
    ("POST", "/users/@me/channels"): "DM-kanaal openen",
    ("GET", "/users/{user_id}"): "Gebruiker ophalen",
    ("GET", "/guilds/{guild_id}"): "Server ophalen",
    ("GET", "/guilds/{guild_id}/members/{user_id}"): "Lid ophalen",
    ("PATCH", "/guilds/{guild_id}/members/{user_id}"): "Lid bijwerken",
    ("DELETE", "/guilds/{guild_id}/members/{user_id}"): "Lid kicken",
    ("PUT", "/guilds/{guild_id}/members/{user_id}/roles/{role_id}"): "Rol geven",
    ("DELETE", "/guilds/{guild_id}/members/{user_id}/roles/{role_id}"): "Rol afnemen",
    ("PUT", "/guilds/{guild_id}/bans/{user_id}"): "Lid bannen",
    ("DELETE", "/guilds/{guild_id}/bans/{user_id}"): "Ban opheffen",
    ("GET", "/guilds/{guild_id}/audit-logs"): "Auditlog lezen",
    ("PUT", "/applications/{application_id}/guilds/{guild_id}/commands"): "Slash-commando's registreren",
    ("POST", "/interactions/{webhook_id}/{webhook_token}/callback"): "Antwoord op interactie",
    ("POST", "/webhooks/{webhook_id}/{webhook_token}"): "Vervolgbericht",
    ("PATCH", "/webhooks/{webhook_id}/{webhook_token}/messages/{message_id}"): "Antwoord bijwerken",
    ("DELETE", "/webhooks/{webhook_id}/{webhook_token}/messages/{message_id}"): "Antwoord verwijderen",
}
# Te vaak en te weinig zeggend om te loggen.
SKIP_ROUTES = {
    ("POST", "/channels/{channel_id}/typing"),
    ("GET", "/gateway/bot"),
    ("GET", "/gateway"),
    ("GET", "/users/@me"),
    ("GET", "/oauth2/applications/@me"),
}
# Soorten interactie-antwoorden (InteractionResponseType)
CALLBACK_TYPES = {
    4: "Antwoord",
    5: "Even geduld (uitgesteld antwoord)",
    6: "Knop verwerkt",
    7: "Bericht bijgewerkt",
    8: None,  # autocomplete: zeer veel en niet interessant
    9: "Formulier geopend",
}


def payload_summary(payload: dict[str, Any] | None) -> dict[str, Any]:
    """De leesbare inhoud van een bericht: tekst, embed-titels, knoppen en bijlagen."""
    if not isinstance(payload, dict):
        return {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    out: dict[str, Any] = {}
    if data.get("content"):
        out["tekst"] = short(data["content"])
    titles = [
        short(e.get("title") or e.get("description") or (e.get("author") or {}).get("name") or "", 120)
        for e in data.get("embeds") or [] if isinstance(e, dict)
    ]
    if any(titles):
        out["embeds"] = [t for t in titles if t]
    if data.get("title") and data.get("custom_id"):  # modal
        out["formulier"] = short(data["title"], 120)
    labels = [
        c.get("label") or c.get("placeholder") or c.get("custom_id")
        for row in data.get("components") or [] if isinstance(row, dict)
        for c in row.get("components") or [] if isinstance(c, dict)
    ]
    if any(labels):
        out["knoppen"] = [short(label, 60) for label in labels if label][:10]
    if data.get("attachments"):
        out["bijlagen"] = [a.get("filename") for a in data["attachments"] if isinstance(a, dict) and a.get("filename")]
    return out


def form_payload(form: Any) -> dict[str, Any] | None:
    """Bij bijlagen zet discord.py de JSON in een ``payload_json``-veld van het formulier."""
    for part in form or []:
        if isinstance(part, dict) and part.get("name") == "payload_json":
            try:
                return json.loads(part.get("value") or "null")
            except ValueError:
                return None
    return None


def describe_route(method: str, path: str) -> str:
    return DISCORD_ROUTES.get((method, path), f"{method} {path}")


def where(bot: "DuckyBot", route: Any) -> str:
    """'#kanaal', 'DM met naam' of leeg."""
    channel_id = getattr(route, "channel_id", None)
    if not channel_id:
        return ""
    channel = bot.get_channel(int(channel_id))
    if isinstance(channel, discord.DMChannel):
        return f"DM met {channel.recipient}" if channel.recipient else "DM"
    if channel is not None and getattr(channel, "name", None):
        return f"#{channel.name}"
    return f"kanaal {channel_id}"


def wrap_request(original: Callable, record: Callable[..., Any], payload_of: Callable[[dict], Any]) -> Callable:
    """Wikkel een ``request(route, ...)``-functie zodat elke aanroep wordt vastgelegd."""

    async def request(route, *args, **kwargs):
        key = (route.method, route.path)
        payload = payload_of(kwargs)
        skip = key in SKIP_ROUTES or (
            key[1].endswith("/callback") and isinstance(payload, dict) and CALLBACK_TYPES.get(payload.get("type"), "") is None
        )
        reason = kwargs.get("reason")  # auditlog-reden, bv. bij kick/ban/time-out
        start = time.perf_counter()
        try:
            result = await original(route, *args, **kwargs)
        except Exception as exc:
            if not skip:
                record(route, payload, (time.perf_counter() - start) * 1000, exc, reason)
            raise
        if not skip:
            record(route, payload, (time.perf_counter() - start) * 1000, None, reason)
        return result

    request.__kwakkel_wrapped__ = True  # type: ignore[attr-defined]
    return request


def instrument_discord(bot: "DuckyBot", activity: ActivityLog) -> None:
    def record(route, payload, ms, exc, reason) -> None:
        summary = describe_route(route.method, route.path)
        if route.path.endswith("/callback") and isinstance(payload, dict):
            summary = CALLBACK_TYPES.get(payload.get("type")) or summary
        detail = payload_summary(payload)
        if reason:
            detail["reden"] = short(reason, 300)
        if exc is not None:
            detail["fout"] = short(f"{type(exc).__name__}: {exc}", 300)
        activity.record(
            "out", "discord", summary, status="fout" if exc else "ok",
            actor=where(bot, route), duration_ms=ms, route=f"{route.method} {route.path}", **detail,
        )

    def rest_payload(kwargs: dict) -> Any:
        return kwargs.get("json") if kwargs.get("json") is not None else form_payload(kwargs.get("form"))

    def webhook_payload(kwargs: dict) -> Any:
        if kwargs.get("payload") is not None:
            return kwargs["payload"]
        return form_payload(kwargs.get("multipart"))

    if not getattr(bot.http.request, "__kwakkel_wrapped__", False):
        bot.http.request = wrap_request(bot.http.request, record, rest_payload)  # type: ignore[method-assign]

    # Antwoorden op interacties lopen niet via bot.http, maar via de (gedeelde) webhook-adapter.
    adapter = discord.webhook.async_.async_context.get()
    if not getattr(adapter.request, "__kwakkel_wrapped__", False):
        adapter.request = wrap_request(adapter.request, record, webhook_payload)  # type: ignore[method-assign]


def http_trace(activity: ActivityLog, sources: Callable[[], dict[str, str]]) -> aiohttp.TraceConfig:
    """Uitgaande HTTP-aanroepen; ``sources`` geeft {basis-URL: bronnaam}."""

    def source_of(url: str) -> str:
        for base, name in sources().items():
            if base and url.startswith(base):
                return name
        return "http"

    async def on_start(_session, ctx: SimpleNamespace, _params) -> None:
        ctx.start = time.perf_counter()

    def log(params, ctx, status: str, **detail) -> None:
        url = str(params.url)
        parts = urlsplit(url)
        activity.record(
            "out", source_of(url), f"{params.method} {parts.path or '/'}", status=status,
            actor=parts.netloc, duration_ms=(time.perf_counter() - getattr(ctx, "start", time.perf_counter())) * 1000,
            **detail,
        )

    async def on_end(_session, ctx, params: aiohttp.TraceRequestEndParams) -> None:
        code = params.response.status
        log(params, ctx, "fout" if code >= 400 else "ok", http=code)

    async def on_exception(_session, ctx, params: aiohttp.TraceRequestExceptionParams) -> None:
        log(params, ctx, "fout", fout=short(f"{type(params.exception).__name__}: {params.exception}", 300))

    trace = aiohttp.TraceConfig()
    trace.on_request_start.append(on_start)
    trace.on_request_end.append(on_end)
    trace.on_request_exception.append(on_exception)
    return trace


def describe_interaction(interaction: discord.Interaction) -> tuple[str, dict[str, Any]] | None:
    """Omschrijving van een binnenkomende interactie, of None voor autocomplete."""
    itype = interaction.type
    data = interaction.data or {}
    if itype == discord.InteractionType.autocomplete:
        return None
    if itype == discord.InteractionType.application_command:
        name = data.get("name", "?")
        options: dict[str, Any] = {}

        def walk(opts: list[dict[str, Any]]) -> None:
            nonlocal name
            for opt in opts or []:
                if opt.get("type") in (1, 2):  # subcommando (groep)
                    name = f"{name} {opt['name']}"
                    walk(opt.get("options") or [])
                else:
                    options[opt["name"]] = short(opt.get("value"), 120)

        walk(data.get("options") or [])
        if data.get("type") in (2, 3):  # contextmenu op gebruiker of bericht
            return f"Contextmenu: {name}", {}
        return f"/{name}", {"opties": options} if options else {}
    if itype == discord.InteractionType.component:
        custom_id = data.get("custom_id", "")
        values = data.get("values")
        detail: dict[str, Any] = {"id": short(custom_id, 100)}
        if values:
            detail["keuze"] = [short(v, 60) for v in values][:10]
        return ("Keuzelijst gebruikt" if values is not None else "Knop ingedrukt"), detail
    if itype == discord.InteractionType.modal_submit:
        fields = {
            c.get("custom_id"): short(c.get("value"), 200)
            for row in data.get("components") or []
            # Rij met componenten, of (nieuwer) een label met één component
            for c in (row.get("components") or ([row["component"]] if row.get("component") else []))
            if c.get("custom_id")
        }
        return "Formulier ingevuld", {"velden": fields} if fields else {}
    return str(itype), {}
