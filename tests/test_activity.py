import asyncio
import json
import logging
from types import SimpleNamespace

import aiohttp
from aiohttp import web

from duckybot.activity import ActivityLog, ActivityLogHandler
from duckybot.instrument import (
    describe_route,
    form_payload,
    http_trace,
    payload_summary,
    wrap_request,
)


def test_record_and_filter():
    log = ActivityLog(None)
    log.record("in", "discord", "/request", actor="kwak in #films", opties={"title": "Dune"})
    log.record("out", "jellyseerr", "GET /api/v1/search", duration_ms=12.6, http=200)
    log.record("out", "discord", "Bericht versturen", status="fout", fout="Forbidden")

    assert [e.summary for e in log.recent()] == ["Bericht versturen", "GET /api/v1/search", "/request"]
    assert [e.summary for e in log.recent(direction="in")] == ["/request"]
    assert [e.summary for e in log.recent(status="fout")] == ["Bericht versturen"]
    assert [e.summary for e in log.recent(source="jellyseerr")] == ["GET /api/v1/search"]
    assert [e.summary for e in log.recent(query="DUNE")] == ["/request"]  # ook in de details, hoofdletterongevoelig
    assert [e.id for e in log.recent(before_id=3)] == [2, 1]
    assert log.recent(source="jellyseerr")[0].duration_ms == 13
    assert log.counts(0) == {"in": 1, "out": 2, "fout": 1}
    assert log.last("discord").summary == "Bericht versturen"
    assert log.last("discord", direction="in").summary == "/request"


def test_empty_details_are_dropped_and_long_text_cut():
    log = ActivityLog(None)
    event = log.record("in", "discord", "x" * 300, tekst="a" * 900, leeg="", lijst=[])
    assert len(event.summary) == 200 and event.summary.endswith("…")
    assert set(event.detail) == {"tekst"}
    assert len(event.detail["tekst"]) == 500


def test_persists_and_rotates(tmp_path):
    log = ActivityLog(str(tmp_path), max_file_bytes=200)
    for i in range(10):
        log.record("in", "discord", f"bericht {i}")
    assert (tmp_path / "activity.1.jsonl").exists()

    reloaded = ActivityLog(str(tmp_path))
    # Na rotatie staan alleen de laatste regels nog in activity.jsonl; nummering loopt door.
    assert reloaded.recent()[0].summary == "bericht 9"
    assert reloaded.record("in", "discord", "na herstart").id == 11


def test_corrupt_lines_are_skipped(tmp_path):
    (tmp_path / "activity.jsonl").write_text('{"kapot"\n' + json.dumps({
        "id": 4, "ts": 1.0, "direction": "in", "source": "discord", "summary": "goed",
    }) + "\n")
    log = ActivityLog(str(tmp_path))
    assert [e.summary for e in log.recent()] == ["goed"]


async def test_subscribers_get_new_events():
    log = ActivityLog(None)
    queue = log.subscribe()
    log.record("out", "ai", "POST /v1/chat/completions")
    assert (await asyncio.wait_for(queue.get(), 1)).source == "ai"
    log.unsubscribe(queue)
    log.record("out", "ai", "nog een")
    assert queue.empty()


def test_log_handler_records_warnings_only():
    log = ActivityLog(None)
    logger = logging.getLogger("duckybot.test-handler")
    handler = ActivityLogHandler(log)
    logger.addHandler(handler)
    try:
        logger.info("niet interessant")
        logger.warning("Kanaal %s niet bereikbaar", 42)
        try:
            raise RuntimeError("stuk")
        except RuntimeError:
            logger.exception("Fout in /request")
    finally:
        logger.removeHandler(handler)
    events = log.recent()
    assert [e.summary for e in events] == ["Fout in /request", "Kanaal 42 niet bereikbaar"]
    assert events[0].status == "fout" and events[0].detail["fout"] == "RuntimeError: stuk"
    assert events[1].status == "info"


# --- instrumentatie ---------------------------------------------------------------

def test_payload_summary_message_and_interaction():
    message = {"content": "Hoi", "embeds": [{"title": "Dune"}, {"description": "zonder titel"}],
               "components": [{"components": [{"label": "Aanvragen"}, {"custom_id": "x"}]}]}
    assert payload_summary(message) == {
        "tekst": "Hoi", "embeds": ["Dune", "zonder titel"], "knoppen": ["Aanvragen", "x"],
    }
    callback = {"type": 4, "data": {"content": "Klaar"}}
    assert payload_summary(callback) == {"tekst": "Klaar"}
    assert payload_summary(None) == {}


def test_form_payload_reads_payload_json():
    form = [{"name": "payload_json", "value": json.dumps({"content": "met bijlage"})}, {"name": "files[0]"}]
    assert form_payload(form) == {"content": "met bijlage"}
    assert form_payload([{"name": "payload_json", "value": "{kapot"}]) is None


def test_describe_route():
    assert describe_route("PUT", "/guilds/{guild_id}/bans/{user_id}") == "Lid bannen"
    assert describe_route("GET", "/onbekend") == "GET /onbekend"


async def test_wrap_request_records_and_skips_noise():
    calls = []

    async def original(route, **kwargs):
        if route.path == "/stuk":
            raise RuntimeError("kapot")
        return "ok"

    def record(route, payload, ms, exc, reason):
        calls.append((route.path, payload, exc, reason))

    wrapped = wrap_request(original, record, lambda kw: kw.get("json"))
    route = lambda method, path: SimpleNamespace(method=method, path=path)  # noqa: E731

    assert await wrapped(route("POST", "/channels/{channel_id}/messages"), json={"content": "hoi"}, reason="test") == "ok"
    await wrapped(route("POST", "/channels/{channel_id}/typing"))
    # autocomplete-antwoorden (type 8) zijn ruis
    await wrapped(route("POST", "/interactions/{webhook_id}/{webhook_token}/callback"), json={"type": 8})
    try:
        await wrapped(route("GET", "/stuk"))
    except RuntimeError:
        pass

    assert [c[0] for c in calls] == ["/channels/{channel_id}/messages", "/stuk"]
    assert calls[0][1] == {"content": "hoi"} and calls[0][3] == "test"
    assert isinstance(calls[1][2], RuntimeError)
    assert wrapped.__kwakkel_wrapped__


async def test_http_trace_logs_source_without_query(aiohttp_server):
    async def ok(_request):
        return web.json_response({})

    async def fail(_request):
        return web.Response(status=503)

    app = web.Application()
    app.router.add_get("/api/v1/status", ok)
    app.router.add_get("/kapot", fail)
    server = await aiohttp_server(app)
    base = str(server.make_url("")).rstrip("/")

    log = ActivityLog(None)
    async with aiohttp.ClientSession(trace_configs=[http_trace(log, lambda: {base: "jellyseerr"})]) as session:
        async with session.get(f"{base}/api/v1/status?api_key=geheim"):
            pass
        async with session.get(f"{base}/kapot"):
            pass

    kapot, status = log.recent()
    assert status.source == "jellyseerr" and status.summary == "GET /api/v1/status" and status.detail["http"] == 200
    assert "geheim" not in json.dumps(status.detail) + status.summary + status.actor
    assert kapot.status == "fout" and kapot.detail["http"] == 503


async def test_instrument_discord_on_real_client(tmp_path):
    import discord
    from discord.http import Route

    from duckybot.bot import DuckyBot
    from duckybot.config import Config
    from duckybot.instrument import instrument_discord

    cfg = Config(discord_token="x", guild_id=1, jellyseerr_url="http://s", jellyseerr_api_key="k",
                 webhook_secret="s", data_dir=str(tmp_path))
    bot = DuckyBot(cfg)

    async def rest(route, **kwargs):
        return {"id": "1"}

    async def webhook(route, session, **kwargs):
        return None

    adapter = discord.webhook.async_.async_context.get()
    bot.http.request = rest  # type: ignore[method-assign]
    adapter.request = webhook  # type: ignore[method-assign]
    try:
        instrument_discord(bot, bot.traffic)
        instrument_discord(bot, bot.traffic)  # twee keer mag: niet dubbel inpakken
        await bot.http.request(Route("POST", "/channels/{channel_id}/messages", channel_id=5), json={"content": "hoi"})
        await adapter.request(
            Route("POST", "/interactions/{webhook_id}/{webhook_token}/callback", webhook_id=1, webhook_token="TOKEN"),
            None, payload={"type": 4, "data": {"content": "klaar"}},
        )
    finally:
        del adapter.request  # terug naar de methode van de klasse

    answer, sent = bot.traffic.recent()
    assert sent.summary == "Bericht versturen" and sent.actor == "kanaal 5" and sent.detail["tekst"] == "hoi"
    assert answer.summary == "Antwoord" and answer.detail["tekst"] == "klaar"
    assert "TOKEN" not in str(answer)
