import asyncio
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
from duckybot.cogs import approvals as a
from duckybot.config import Config
from duckybot.web import create_app

OWNER, CHANNEL, SECRET = 42, 77, "agentgeheim"
KEY = "123-1"


def config(tmp_path, **kwargs):
    base = dict(discord_token="x", guild_id=1, jellyseerr_url="http://seerr", jellyseerr_api_key="k", webhook_secret="s",
                data_dir=str(tmp_path), prompt_user_ids=frozenset({OWNER}), agent_url="http://127.0.0.1:1/webhook/storing",
                agent_secret=SECRET, agent_channel_id=CHANNEL)
    return Config(**(base | kwargs))


def request(round_=1, **kw):
    return {"execution": "123", "round": round_, "resume": "https://n8n.local/webhook-waiting/123?signature=tok3n", "valid_hours": 4,
            "title": "🔴 Jellyfin is down", "url": "https://jf.example", "color": 15158332, "report": "Container is gestopt.",
            "info": [{"name": "Melding van Kuma", "value": "timeout"}], "why": ["titan: stoppen"],
            "actions": [{"host": "titan", "command": "docker rm -f jellyfin", "reason": "opnieuw maken"}]} | kw


class Bot:
    def __init__(self, cfg, http=None):
        self.config, self.http_session, self.traffic = cfg, http, ActivityLog(None)
        self.ready, self.fail, self.edit_error, self.shown = True, False, None, {}
        self.cog = a.Approvals(self)

    def is_ready(self):
        return self.ready

    def get_cog(self, name):
        return self.cog if name == "Approvals" else None

    async def send_to(self, channel_id, *, embed, view=None, allowed_mentions=None):
        assert channel_id == CHANNEL
        if self.fail:
            return None
        mid = 1000 + len(self.shown)
        self.shown[mid] = (embed, view)
        return SimpleNamespace(id=mid)

    async def channel(self, channel_id):
        def partial(mid):
            async def edit(*, embed, view):
                if self.edit_error:
                    raise self.edit_error
                self.shown[mid] = (embed, view)
            return SimpleNamespace(edit=edit)
        return SimpleNamespace(get_partial_message=partial)

    def status(self, i=-1):
        return list(self.shown.values())[i][0].fields[-1].value

    def disabled(self, i=-1):
        return [b.item.disabled for b in list(self.shown.values())[i][1].children]


def click_by(user=OWNER):
    return SimpleNamespace(user=SimpleNamespace(id=user), response=SimpleNamespace(send_message=mock.AsyncMock(), defer=mock.AsyncMock()))


def refusal(i):
    assert i.response.send_message.call_args.kwargs["ephemeral"] is True
    return i.response.send_message.call_args.args[0]


@pytest.fixture
async def n8n(aiohttp_server, monkeypatch):
    seen, statuses = [], [200]
    monkeypatch.setattr(a, "RETRY_DELAY", 0)

    async def handler(req):
        seen.append(req.path_qs)
        status = statuses.pop(0) if len(statuses) > 1 else statuses[0]
        if status == "traag":
            await asyncio.sleep(0.3)
            status = 200
        return web.Response(status=status)
    app = web.Application()
    app.router.add_get("/webhook-waiting/{id}", handler)
    server = await aiohttp_server(app)
    async with aiohttp.ClientSession() as http:
        yield SimpleNamespace(seen=seen, statuses=statuses, http=http, url=str(server.make_url("/webhook/storing")))


@pytest.fixture
def bot(tmp_path, n8n):
    return Bot(config(tmp_path, agent_url=n8n.url), n8n.http)


async def test_request_shows_exact_commands_without_link(bot):
    assert await bot.cog.handle_approval(request())
    (embed, view), = bot.shown.values()
    text = str(embed.to_dict())
    assert "docker rm -f jellyfin" in text and "Container is gestopt." in text and "titan: stoppen" in text
    assert "⏳" in bot.status() and bot.disabled() == [False, False]
    assert not any(x in text + str(view.to_components()) for x in ("tok3n", "webhook-waiting", SECRET))


async def test_approve_and_result(bot, n8n):
    await bot.cog.handle_approval(request())
    await bot.cog.click(click_by(), "ok", KEY)
    # Naar ons eigen n8n-adres, niet naar de host uit het verzoek
    assert n8n.seen == ["/webhook-waiting/123?signature=tok3n&d=ok&r=1&via=bot"]
    assert "🔄 bezig" in bot.status() and f"<@{OWNER}>" in bot.status() and bot.disabled() == [True, True]
    assert await bot.cog.handle_result({"execution": "123", "round": 1, "ok": True, "done": 1})
    assert "✅ uitgevoerd" in bot.status()


async def test_partial_failure_and_unknown_result(bot):
    await bot.cog.handle_approval(request(actions=request()["actions"] * 3))
    await bot.cog.click(click_by(), "ok", KEY)
    assert await bot.cog.handle_result({"execution": "123", "round": 1, "ok": False, "done": 1})
    assert "❌ mislukt · 1 van 3 gelukt" in bot.status()
    assert not await bot.cog.handle_result({"execution": "9", "round": 1, "ok": True})
    with pytest.raises(ValueError):
        await bot.cog.handle_result({"execution": "123", "round": 1, "ok": "true"})


async def test_deny(bot, n8n):
    await bot.cog.handle_approval(request())
    await bot.cog.click(click_by(), "nee", KEY)
    assert "d=nee" in n8n.seen[0] and "⛔ afgewezen" in bot.status()
    late = click_by()
    await bot.cog.click(late, "ok", KEY)
    assert "afgewezen" in refusal(late) and len(n8n.seen) == 1


async def test_unknown_user(bot, n8n):
    await bot.cog.handle_approval(request())
    for action in ("ok", "nee"):
        i = click_by(99)
        await bot.cog.click(i, action, KEY)
        assert "niet voor jou" in refusal(i)
    assert not n8n.seen and "⏳" in bot.status()


async def test_double_click_resumes_once(bot, n8n):
    await bot.cog.handle_approval(request())
    clicks = [click_by() for _ in range(4)]
    await asyncio.gather(*(bot.cog.click(c, "ok", KEY) for c in clicks))
    assert len(n8n.seen) == 1 and sum(c.response.send_message.called for c in clicks) == 3


async def test_old_round_cannot_approve_new_one(bot, n8n):
    await bot.cog.handle_approval(request())
    await bot.cog.handle_approval(request(2))
    assert "⌛" in bot.status(0) and bot.disabled(0) == [True, True]
    old = click_by()
    await bot.cog.click(old, "ok", KEY)
    assert refusal(old) and not n8n.seen
    await bot.cog.click(click_by(), "ok", "123-2")
    assert "r=2" in n8n.seen[0]


@pytest.mark.parametrize("statuses,shown,calls", [
    ([404, 409, 200], "🔄", 3), ([409], "⌛", a.RETRIES), ([401], "⏳", 1), ([500], "🔄", 1)])
async def test_resume_outcomes(bot, n8n, statuses, shown, calls):
    n8n.statuses[:] = statuses
    await bot.cog.handle_approval(request())
    await bot.cog.click(click_by(), "ok", KEY)
    assert shown in bot.status() and len(n8n.seen) == calls


async def test_timeout_is_not_repeated(bot, n8n, monkeypatch):
    monkeypatch.setattr(a, "RESUME_TIMEOUT", 0.05)
    n8n.statuses[:] = ["traag"]
    await bot.cog.handle_approval(request())
    await bot.cog.click(click_by(), "ok", KEY)
    await bot.cog.click(click_by(), "ok", KEY)
    assert "🔄" in bot.status() and len(n8n.seen) == 1


async def test_n8n_unreachable_can_be_retried(tmp_path, n8n):
    bot = Bot(config(tmp_path), n8n.http)
    await bot.cog.handle_approval(request())
    await bot.cog.click(click_by(), "ok", KEY)
    assert "niet bereikbaar" in bot.status() and bot.disabled() == [False, False]


async def test_expiry_restart_and_stuck(bot, n8n):
    await bot.cog.handle_approval(request())
    await bot.cog.handle_approval(request(execution="124", resume="http://x/webhook-waiting/124"))
    await bot.cog.click(click_by(), "ok", "124-1")
    bot.cog = a.Approvals(bot)  # herstart: alleen approvals.json blijft over
    bot.cog.store.rows["124-1"]["started"] = time.time() - a.RESULT_TIMEOUT - 1
    bot.cog.store.rows[KEY]["expires"] = 1
    i = click_by()
    match = re.fullmatch(a.ApprovalButton.__discord_ui_compiled_template__, f"agent:ok:{KEY}")
    i.client = bot
    await (await a.ApprovalButton.from_custom_id(None, None, match)).callback(i)
    assert "⌛ verlopen" in bot.status(0) and len(n8n.seen) == 1
    await bot.cog.check_rows()
    assert "geen uitslag" in bot.status(1)


async def test_failed_edit_is_retried(bot):
    await bot.cog.handle_approval(request())
    bot.edit_error = discord.HTTPException(SimpleNamespace(status=503, reason="weg"), "weg")
    await bot.cog.click(click_by(), "nee", KEY)
    assert "⏳" in bot.status()
    bot.edit_error = None
    await bot.cog.check_rows()
    assert "⛔" in bot.status()


async def test_long_report_gets_own_message(bot):
    actions = [{"host": "apollo", "command": "x" * 400, "reason": "r" * 200}] * 3
    await bot.cog.handle_approval(request(report="r" * 3500, actions=actions, info=[{"name": "n" * 300, "value": "v" * 2000}] * 3, why=["w" * 500] * 5))
    assert len(bot.shown) == 2
    bot.cog.store.rows[KEY].update(status=a.FAILED, detail="d" * 100, by=10**18)
    await bot.cog.refresh(KEY)
    for embed, _ in bot.shown.values():
        assert len(embed) <= 6000 and all(len(f.value) <= 1024 and len(f.name) <= 256 for f in embed.fields)
    assert str(list(bot.shown.values())[1][0].to_dict()).count("x" * 400) == 3


@pytest.mark.parametrize("bad", [
    {"actions": []}, {"actions": [{"host": "apollo", "command": "x" * 401}]}, {"actions": [{"host": "apollo", "command": "a```b"}]},
    {"actions": [{"host": "apollo", "command": "a\u202eb"}]}, {"actions": ["x"]}, {"actions": [{"host": "apollo", "command": "x" * 400}] * 11},
    {"resume": "http://x/webhook-waiting/999"}, {"resume": "http://x/webhook/storing"}, {"resume": "http://x/webhook-waiting/123/../x"},
    {"resume": None}, {"execution": "abc"}, {"round": "1"}, {"round": True}, {"valid_hours": 0}, {"info": ["x"]}])
async def test_rejects(bot, bad):
    with pytest.raises(ValueError):
        await bot.cog.handle_approval(request(**bad))
    assert not bot.shown and not bot.cog.store.rows


async def test_endpoints(bot, tmp_path, aiohttp_client):
    client = await aiohttp_client(create_app(bot))
    good = {"X-Agent-Secret": SECRET}
    for path in ("/agent/approval", "/agent/result"):
        assert (await client.post(path, json=request(), headers={"X-Agent-Secret": "fout"})).status == 401
    bot.fail = True
    assert (await client.post("/agent/approval", json=request(), headers=good)).status == 502 and not bot.cog.store.rows
    bot.fail, bot.ready = False, False
    assert (await client.post("/agent/approval", json=request(), headers=good)).status == 503
    bot.ready = True
    assert await (await client.post("/agent/approval", json=request(), headers=good)).json() == {"ok": True}
    assert (await client.post("/agent/approval", json=request(), headers=good)).status == 400  # niet twee keer
    result = {"execution": "123", "round": 1, "ok": True}
    assert (await client.post("/agent/result", json=result, headers=good)).status == 200
    assert (await client.post("/agent/result", json=result | {"round": 5}, headers=good)).status == 404


async def test_off_without_channel(tmp_path, aiohttp_client):
    client = await aiohttp_client(create_app(Bot(config(tmp_path, agent_channel_id=0))))
    assert (await client.post("/agent/approval", json={}, headers={"X-Agent-Secret": SECRET})).status == 404


def test_config_channel_default():
    env = {"DISCORD_TOKEN": "x", "GUILD_ID": "1", "JELLYSEERR_URL": "http://s", "JELLYSEERR_API_KEY": "k", "WEBHOOK_SECRET": "w",
           "AGENT_URL": "http://n/webhook/storing", "AGENT_SECRET": "a", "PROMPT_USER_IDS": "42", "AGENT_CHANNEL_ID": ""}
    updates = {"UPDATES_CHANNEL_ID": "7", "UPDATES_REPORT_SECRET": "r", "UPDATES_EXEC_URL": "http://e/update", "UPDATE_SECRET": "u",
               "PROMPT_EXEC_SECRET": "p"}
    for extra, channel in (({}, 0), (updates, 7), (updates | {"AGENT_CHANNEL_ID": "8"}, 8)):
        with mock.patch.dict(os.environ, env | extra, clear=True):
            cfg = Config.from_env()
        assert cfg.agent_channel_id == channel and cfg.approvals_enabled is bool(channel)
