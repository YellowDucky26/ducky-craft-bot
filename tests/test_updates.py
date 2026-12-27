import asyncio
import hashlib
import hmac
import json
import os
import re
import time
from types import SimpleNamespace
from unittest import mock

import aiohttp
import discord
import pytest
from aiohttp import web

from duckybot.activity import ActivityLog
from duckybot.cogs import updates as u
from duckybot.config import Config
from duckybot.web import create_app

OWNER, CHANNEL = 42, 77
SECRET, REPORT, EXEC = "onderteken", "rapport", "uitvoer"


def config(tmp_path, **kwargs):
    base = dict(discord_token="x", guild_id=1, jellyseerr_url="http://seerr", jellyseerr_api_key="k", webhook_secret="s",
                data_dir=str(tmp_path), prompt_user_ids=frozenset({OWNER}), prompt_exec_secret=EXEC, update_secret=SECRET,
                updates_channel_id=CHANNEL, updates_report_secret=REPORT, updates_exec_url="http://127.0.0.1:1/update")
    return Config(**(base | kwargs))


def token(name="wud", digest="a1" * 8, host="apollo", ttl=8 * 86400, secret=SECRET):
    v = [host, name, digest, str(int(time.time()) + ttl)]
    return dict(zip("hnde", v)) | {"s": hmac.new(secret.encode(), "|".join(v).encode(), hashlib.sha256).hexdigest()[:32]}


def item(name="wud", tok=None, **kw):
    return {"name": name, "text": "1.0 → 1.1", "why": "akkoord nodig", "core": False, "token": tok or token(name)} | kw


def overview(*items, system=()):
    return {"host": "apollo", "system": list(system), "items": list(items)}


class Bot:
    """Houdt per bericht de laatste embed en knoppen bij, zoals Discord."""

    def __init__(self, cfg, http=None):
        self.config, self.http_session = cfg, http
        self.traffic = ActivityLog(None)
        self.ready, self.fail_after, self.edit_error = True, None, None
        self.shown, self.deleted = {}, []
        self.cog = u.Updates(self)

    def is_ready(self):
        return self.ready

    def get_cog(self, name):
        return self.cog if name == "Updates" else None

    async def send_to(self, channel_id, *, embed, view=None, allowed_mentions=None):
        assert channel_id == CHANNEL
        if self.fail_after is not None and len(self.shown) >= self.fail_after:
            return None
        mid = 1000 + len(self.shown)
        self.shown[mid] = (embed, view)

        async def delete():
            self.deleted.append(mid)
        return SimpleNamespace(id=mid, delete=delete)

    async def channel(self, channel_id):
        def partial(mid):
            async def edit(*, embed, view):
                if self.edit_error:
                    raise self.edit_error
                self.shown[mid] = (embed, view)
            return SimpleNamespace(edit=edit)
        return SimpleNamespace(get_partial_message=partial)

    def text(self, i=0):
        return list(self.shown.values())[i][0].description

    def buttons(self, i=0):
        return list(self.shown.values())[i][1].children


def click_by(user=OWNER):
    return SimpleNamespace(user=SimpleNamespace(id=user), response=SimpleNamespace(
        send_message=mock.AsyncMock(), defer=mock.AsyncMock()))


def refusal(interaction):
    call = interaction.response.send_message.call_args
    assert call.kwargs["ephemeral"] is True
    return call.args[0]


@pytest.fixture
async def executor(aiohttp_server):
    """Uitvoerdienst; ``answer`` is aan te passen."""
    seen, answer = [], {"status": 200, "body": {"status": "started", "detail": ""}, "wait": 0}

    async def handler(request):
        seen.append((request.headers.get("X-Agent-Secret"), await request.json()))
        await asyncio.sleep(answer["wait"])
        return web.json_response(answer["body"], status=answer["status"])
    app = web.Application()
    app.router.add_post("/update", handler)
    server = await aiohttp_server(app)
    async with aiohttp.ClientSession() as http:
        yield SimpleNamespace(seen=seen, answer=answer, http=http, url=str(server.make_url("/update")))


@pytest.fixture
def bot(tmp_path, executor):
    return Bot(config(tmp_path, updates_exec_url=executor.url), executor.http)


def only_key(bot):
    key, = bot.cog.store.rows
    return key


# --- handtekening ---

def test_check_token():
    now = time.time()
    assert u.check_token(token(), SECRET, now) == "ok"
    assert u.check_token(token(ttl=-5), SECRET, now) == "expired"
    assert u.check_token(token(secret="anders"), SECRET, now) == "invalid"
    assert u.check_token(token(secret=""), "", now) == "invalid"
    for change in ({"n": "vaultwarden"}, {"e": "99999999999"}, {"d": "b" * 16}, {"h": "titan"}, {"s": "é" * 32}, {"n": 5}, {"x": "y"}):
        assert u.check_token(token() | change, SECRET, now) == "invalid"
    assert u.check_token(None, SECRET, now) == "invalid"


# --- overzicht ---

async def test_overview_shows_lines_and_buttons(bot):
    assert await bot.cog.handle_overview(overview(
        item(), item("vaultwarden", why="kerncontainer: zelf doen", core=True) | {"token": None}, system=["🖥️ Systeem: 3 updates"]))
    text = bot.text()
    assert "⏳ wacht op akkoord" in text and "🔒 **vaultwarden**" in text and "Systeem: 3" in text
    assert [b.item.label for b in bot.buttons()] == ["Bijwerken: wud", "Overslaan: wud"]
    assert not any(b.item.disabled for b in bot.buttons())


async def test_discord_limits(bot):
    names = [f"media-stack_{i:02d}_" + "x" * 90 for i in range(23)]
    await bot.cog.handle_overview(overview(
        *[item(n, text="*" * 300) for n in names], *[item(f"r{i}", why="_" * 300) | {"token": None} for i in range(40)]))
    for key in list(bot.cog.store.rows):  # ook met de langste status en toelichting
        bot.cog.set_status(key, u.FAILED, "*" * 500)
    await bot.cog.refresh(*bot.cog.store.rows)
    seen = []
    for embed, view in bot.shown.values():
        assert len(embed.description) <= 4096 and len(embed) <= 6000
        if view:
            rows = view.to_components()
            assert len(rows) <= 5
            for row in rows:
                assert len(row["components"]) == 2
                for b in row["components"]:
                    assert len(b["custom_id"]) <= 100 and len(b["label"]) <= 80
                    seen.append(b["custom_id"])
    assert len(seen) == len(set(seen)) == 46
    assert sum(e.description.count("❌ mislukt") for e, _ in bot.shown.values()) == 23


@pytest.mark.parametrize("bad", [
    item(tok=token(secret="anders")), item(tok=token(ttl=-5)), item("anders", tok=token()), item(tok=token(host="titan")), "x", {}])
async def test_overview_rejects_bad_tokens(bot, bad):
    with pytest.raises(ValueError):
        await bot.cog.handle_overview(overview(item("goed"), bad))
    assert not bot.shown and not bot.cog.store.rows


async def test_failed_overview_leaves_nothing(bot):
    bot.fail_after = 1
    assert not await bot.cog.handle_overview(overview(*[item(f"c{i}") for i in range(8)]))
    assert bot.deleted == [1000] and not bot.cog.store.rows and not bot.cog.store.messages


async def test_new_overview_expires_old_rows(bot):
    await bot.cog.handle_overview(overview(item()))
    await bot.cog.handle_overview(overview(item(tok=token(digest="b" * 16))))
    assert "⌛ verlopen" in bot.text(0) and all(b.item.disabled for b in bot.buttons(0))
    assert "⏳" in bot.text(1) and not any(b.item.disabled for b in bot.buttons(1))


async def test_running_update_is_shared_with_new_overview(bot, executor):
    await bot.cog.handle_overview(overview(item()))
    key = only_key(bot)
    await bot.cog.click(click_by(), "go", key)
    await bot.cog.handle_overview(overview(item(tok=token(ttl=86400))))
    assert only_key(bot) == key and "🔄 bezig" in bot.text(1)
    await bot.cog.handle_result({"host": "apollo", "name": "wud", "digest": "a1" * 8, "status": "updated"})
    assert "✅ bijgewerkt" in bot.text(0) and "✅ bijgewerkt" in bot.text(1)


# --- klikken ---

async def test_click_starts_update(bot, executor):
    tok = token()
    await bot.cog.handle_overview(overview(item(tok=tok)))
    await bot.cog.click(click_by(), "go", only_key(bot))
    assert executor.seen == [(EXEC, {"confirm": True, "q": tok})]
    assert "🔄 bezig" in bot.text() and all(b.item.disabled for b in bot.buttons())


async def test_unknown_user(bot, executor):
    await bot.cog.handle_overview(overview(item()))
    for action in ("go", "skip"):
        i = click_by(99)
        await bot.cog.click(i, action, only_key(bot))
        assert "niet voor jou" in refusal(i)
    assert not executor.seen and "⏳" in bot.text()


async def test_double_click_starts_once(bot, executor):
    await bot.cog.handle_overview(overview(item()))
    executor.answer["wait"] = 0.05
    clicks = [click_by() for _ in range(4)]
    await asyncio.gather(*(bot.cog.click(c, "go", only_key(bot)) for c in clicks))
    assert len(executor.seen) == 1
    assert sum(c.response.send_message.called for c in clicks) == 3


async def test_skip_then_go(bot, executor):
    await bot.cog.handle_overview(overview(item()))
    await bot.cog.click(click_by(), "skip", only_key(bot))
    assert "⛔ overgeslagen" in bot.text()
    late = click_by()
    await bot.cog.click(late, "go", only_key(bot))
    assert "overgeslagen" in refusal(late) and not executor.seen


@pytest.mark.parametrize("change", [{"n": "vaultwarden"}, {"e": "99999999999"}, {"s": "0" * 32}])
async def test_tampered_store_is_refused(bot, executor, change):
    await bot.cog.handle_overview(overview(item()))
    bot.cog.store.rows[only_key(bot)]["token"].update(change)
    i = click_by()
    await bot.cog.click(i, "go", only_key(bot))
    assert "handtekening" in refusal(i) and not executor.seen


async def test_expired_click_and_unknown_key(bot, executor):
    await bot.cog.handle_overview(overview(item()))
    bot.cog.store.rows[only_key(bot)]["token"] = token(ttl=-5)
    await bot.cog.click(click_by(), "go", only_key(bot))
    assert "⌛ verlopen" in bot.text() and not executor.seen
    i = click_by()
    await bot.cog.click(i, "go", "0" * 16)
    assert "ken ik niet" in refusal(i)


@pytest.mark.parametrize("status,body,shown", [
    (200, {"status": "not_started", "detail": "Connection refused"}, "⏳"), (200, {"status": "invalid"}, "⏳"),
    (403, {}, "⏳"), (200, {"status": "running"}, "🔄"), (200, {"status": "expired"}, "⌛"),
    (200, {"status": "unknown"}, "🔄"), (500, {}, "🔄"), (200, ["raar"], "🔄")])
async def test_start_outcomes(bot, executor, status, body, shown):
    executor.answer.update(status=status, body=body)
    await bot.cog.handle_overview(overview(item()))
    await bot.cog.click(click_by(), "go", only_key(bot))
    assert shown in bot.text()


async def test_unreachable_executor_can_be_retried(tmp_path, executor):
    bot = Bot(config(tmp_path), executor.http)  # poort 1
    await bot.cog.handle_overview(overview(item()))
    await bot.cog.click(click_by(), "go", only_key(bot))
    assert "niet bereikbaar" in bot.text() and not any(b.item.disabled for b in bot.buttons())


async def test_timeout_never_allows_second_start(bot, executor, monkeypatch):
    monkeypatch.setattr(u, "START_TIMEOUT", 0.05)
    executor.answer["wait"] = 0.3
    await bot.cog.handle_overview(overview(item()))
    await bot.cog.click(click_by(), "go", only_key(bot))
    await bot.cog.click(click_by(), "go", only_key(bot))
    assert "🔄" in bot.text() and len(executor.seen) == 1


# --- uitslag, herstart en controle ---

@pytest.mark.parametrize("status,shown", [("updated", "✅ bijgewerkt"), ("rolled_back", "↩️ teruggezet · reden"), ("failed", "❌ mislukt · reden")])
async def test_result_after_restart(bot, executor, tmp_path, status, shown):
    await bot.cog.handle_overview(overview(item()))
    await bot.cog.click(click_by(), "go", only_key(bot))
    bot.cog = u.Updates(bot)  # herstart: alleen updates.json blijft over
    body = {"host": "apollo", "name": "wud", "digest": "a1" * 8, "status": status, "text": "reden"}
    assert await bot.cog.handle_result(body) and shown in bot.text()
    assert await bot.cog.handle_result(body)  # herhaling na een verloren antwoord
    assert not await bot.cog.handle_result(body | {"name": "onbekend"})
    with pytest.raises(ValueError):
        await bot.cog.handle_result(body | {"status": "waiting"})


async def test_button_survives_restart(bot):
    await bot.cog.handle_overview(overview(item()))
    custom_id = bot.buttons()[0].custom_id
    match = re.fullmatch(u.UpdateButton.__discord_ui_compiled_template__, custom_id)
    button = await u.UpdateButton.from_custom_id(None, None, match)
    i = click_by()
    i.client = bot
    bot.cog = u.Updates(bot)
    await button.callback(i)
    assert "🔄" in bot.text()


async def test_sweep_expires_and_limits_waiting(bot):
    await bot.cog.handle_overview(overview(item("a"), item("b"), item("c")))
    a, b, c = bot.cog.store.rows
    bot.cog.store.rows[a]["token"]["e"] = "1"
    bot.cog.store.rows[b].update(status=u.RUNNING, started=time.time() - u.RESULT_TIMEOUT - 1)
    await bot.cog.check_rows()
    assert [r["status"] for r in bot.cog.store.rows.values()] == [u.EXPIRED, u.FAILED, u.WAITING]
    assert "geen uitslag binnen 3 uur" in bot.text() and [x.item.disabled for x in bot.buttons()] == [True] * 4 + [False] * 2


async def test_failed_edit_is_retried(bot):
    await bot.cog.handle_overview(overview(item()))
    response = SimpleNamespace(status=503, reason="weg")
    bot.edit_error = discord.HTTPException(response, "weg")
    await bot.cog.click(click_by(), "skip", only_key(bot))
    assert "⏳" in bot.text()
    bot.edit_error = None
    await bot.cog.check_rows()
    assert "⛔" in bot.text()


async def test_prune(bot):
    await bot.cog.handle_overview(overview(item()))
    assert not bot.cog.store.prune(time.time() - 100)
    assert bot.cog.store.prune(time.time() + 100) and not bot.cog.store.rows and not bot.cog.store.messages


# --- endpoints en config ---

async def test_endpoints(bot, aiohttp_client):
    client = await aiohttp_client(create_app(bot))
    good = {"X-Agent-Secret": REPORT}
    for headers in ({}, {"X-Agent-Secret": "fout"}, {"Authorization": "s"}):
        assert (await client.post("/updates/overview", json=overview(item()), headers=headers)).status == 401
    bot.ready = False
    assert (await client.post("/updates/overview", json=overview(item()), headers=good)).status == 503
    bot.ready = True
    assert (await client.post("/updates/overview", data="x", headers=good)).status == 400
    assert (await client.post("/updates/overview", json=overview(item(tok=token(secret="x"))), headers=good)).status == 400
    resp = await client.post("/updates/overview", json=overview(item()), headers=good)
    assert resp.status == 200 and await resp.json() == {"ok": True}
    result = {"host": "apollo", "name": "wud", "digest": "a1" * 8, "status": "updated", "text": ""}
    assert (await client.post("/updates/result", json=result, headers=good)).status == 200
    assert (await client.post("/updates/result", json=result | {"name": "x"}, headers=good)).status == 404
    bot.fail_after = 0
    assert (await client.post("/updates/overview", json=overview(item("y")), headers=good)).status == 502


async def test_endpoint_off(tmp_path, aiohttp_client):
    client = await aiohttp_client(create_app(Bot(config(tmp_path, updates_channel_id=0))))
    assert (await client.post("/updates/overview", json={}, headers={"X-Agent-Secret": ""})).status == 404


async def test_secrets_not_in_embeds(bot):
    await bot.cog.handle_overview(overview(item()))
    embed, view = bot.shown[1000]
    shown = json.dumps(embed.to_dict()) + json.dumps(view.to_components())
    assert token()["s"] not in shown and not any(s in shown for s in (SECRET, REPORT, EXEC))


def test_config():
    env = {"DISCORD_TOKEN": "x", "GUILD_ID": "1", "JELLYSEERR_URL": "http://s", "JELLYSEERR_API_KEY": "k", "WEBHOOK_SECRET": "w"}
    full = env | {"UPDATES_CHANNEL_ID": "7", "UPDATES_REPORT_SECRET": "r", "UPDATES_EXEC_URL": "http://e/update", "UPDATE_SECRET": "u",
                  "PROMPT_EXEC_SECRET": "p", "PROMPT_USER_IDS": "42"}

    def load(values):
        with mock.patch.dict(os.environ, values, clear=True):
            return Config.from_env()
    assert not load(env).updates_enabled and load(full).updates_enabled
    for bad in ({"UPDATE_SECRET": ""}, {"UPDATES_EXEC_URL": "e/update"}, {"UPDATES_REPORT_SECRET": "u"}, {"PROMPT_USER_IDS": ""}):
        with pytest.raises(SystemExit):
            load(full | bad)
