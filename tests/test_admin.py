import time
from types import SimpleNamespace

import pytest

from duckybot.activity import ActivityLog
from duckybot.admin import COOKIE, make_token, valid_token
from duckybot.config import Config
from duckybot.storage import LinkStore, ModerationStore, StateStore
from duckybot.web import create_app

PASSWORD = "een-lang-wachtwoord"


class FakeSeerr:
    async def status(self):
        return {"version": "2.7.3"}

    async def all_users(self):
        return [{"id": 1, "displayName": "Kwak"}, {"id": 2, "displayName": "Niet gekoppeld"}]


class FakeBot:
    def __init__(self, tmp_path, password=PASSWORD):
        self.config = Config(
            discord_token="x", guild_id=1, jellyseerr_url="http://seerr", jellyseerr_api_key="k",
            jellyseerr_public_url="https://seerr.example", webhook_secret="geheim", data_dir=str(tmp_path),
            admin_password=password,
        )
        self.links = LinkStore(str(tmp_path))
        self.state = StateStore(str(tmp_path))
        self.moderation = ModerationStore(str(tmp_path))
        self.traffic = ActivityLog(None)
        self.seerr = FakeSeerr()
        self.jellyfin = None
        self.ai = None
        self.user = None
        self.started_at = time.time() - 60
        self.latency = 0.05
        self.synced_commands = 30
        self.intents = SimpleNamespace(message_content=False)

    def is_ready(self):
        return True

    def get_guild(self, _id):
        return None

    def get_user(self, _id):
        return None

    def get_channel(self, _id):
        return None

    def get_cog(self, _name):
        return None


async def login(client, password=PASSWORD):
    return await client.post("/admin/login", data={"password": password}, allow_redirects=False)


def test_tokens():
    key = b"k" * 32
    token = make_token(key, 1000)
    assert valid_token(key, token, 1001)
    assert not valid_token(key, token, 1000 + 8 * 24 * 3600)  # verlopen
    assert not valid_token(b"x" * 32, token, 1001)            # ander wachtwoord
    expires, _, sig = token.partition(".")
    assert not valid_token(key, f"{int(expires) + 999}.{sig}", 1001)  # vervalste vervaltijd
    assert not valid_token(key, "", 1001) and not valid_token(key, "abc", 1001)


async def test_admin_disabled_without_password(tmp_path, aiohttp_client):
    client = await aiohttp_client(create_app(FakeBot(tmp_path, password="")))
    resp = await client.get("/admin")
    assert resp.status == 404 and "ADMIN_PASSWORD" in await resp.text()
    assert (await client.get("/admin/api/overview")).status == 404


async def test_login_flow(tmp_path, aiohttp_client):
    bot = FakeBot(tmp_path)
    client = await aiohttp_client(create_app(bot))

    page = await client.get("/admin/")
    assert page.status == 200 and 'action="/admin/login"' in await page.text()
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    assert (await client.get("/admin/api/overview")).status == 401

    wrong = await login(client, "fout")
    assert wrong.status == 302 and wrong.headers["Location"] == "/admin/?fout=wachtwoord"
    assert (await client.get("/admin/api/overview")).status == 401

    ok = await login(client)
    assert ok.status == 302 and ok.headers["Location"] == "/admin/"
    cookie = ok.cookies[COOKIE]
    assert cookie["httponly"] and cookie["samesite"] == "Strict" and cookie["path"] == "/admin"

    assert 'id="stream"' in await (await client.get("/admin/")).text()
    overview = await (await client.get("/admin/api/overview")).json()
    assert overview["ready"] is True and overview["latency_ms"] == 50

    summaries = [e["summary"] for e in (await (await client.get("/admin/api/activity")).json())["events"]]
    assert summaries == ["Ingelogd op de beheerpagina", "Inloggen mislukt"]
    assert PASSWORD not in str(bot.traffic.recent())

    await client.post("/admin/logout", allow_redirects=False)
    assert (await client.get("/admin/api/overview")).status == 401


async def test_login_is_rate_limited(tmp_path, aiohttp_client):
    client = await aiohttp_client(create_app(FakeBot(tmp_path)))
    for _ in range(5):
        await login(client, "fout")
    blocked = await login(client)  # ook het goede wachtwoord wordt nu geweigerd
    assert blocked.headers["Location"] == "/admin/?fout=wacht"
    assert (await client.get("/admin/api/overview")).status == 401


async def test_login_from_other_origin_is_refused(tmp_path, aiohttp_client):
    client = await aiohttp_client(create_app(FakeBot(tmp_path)))
    resp = await client.post("/admin/login", data={"password": PASSWORD}, headers={"Origin": "https://evil.example"},
                             allow_redirects=False)
    assert resp.status == 403


async def test_api_data(tmp_path, aiohttp_client):
    bot = FakeBot(tmp_path)
    bot.links.set(500, 1, "Kwak")
    bot.moderation.add("warn", user_id=500, user_name="kwak", moderator_id=2, moderator_name="mod", reason="spam", ts="2026-11-01T10:00:00+00:00")
    bot.traffic.record("out", "jellyseerr", "GET /api/v1/status", http=200)
    client = await aiohttp_client(create_app(bot))
    await login(client)

    integrations = (await (await client.get("/admin/api/integrations")).json())["items"]
    by_id = {i["id"]: i for i in integrations}
    assert by_id["jellyseerr"]["state"] == "ok" and by_id["jellyseerr"]["summary"] == "Versie 2.7.3"
    assert by_id["ai"]["state"] == "uit" and by_id["jellyfin"]["state"] == "uit"
    assert "geheim" not in str(integrations) and PASSWORD not in str(integrations)

    accounts = await (await client.get("/admin/api/accounts")).json()
    assert accounts["linked"][0]["seerr_name"] == "Kwak" and accounts["linked"][0]["warnings"] == 1
    assert accounts["linked"][0]["seerr_url"] == "https://seerr.example/users/1"
    assert [u["name"] for u in accounts["unlinked"]] == ["Niet gekoppeld"]

    moderation = await (await client.get("/admin/api/moderation")).json()
    assert moderation["counts"] == {"warn": 1}

    out = await (await client.get("/admin/api/activity?direction=out&source=jellyseerr")).json()
    assert [e["summary"] for e in out["events"]] == ["GET /api/v1/status"]


@pytest.mark.parametrize("name, status", [
    ("admin.css", 200), ("admin.js", 200), ("kwakkel.svg", 200),
    ("..%2Fadmin.py", 404), (".hidden.css", 404), ("index.py", 404), ("bestaat-niet.js", 404),
])
async def test_static_files(tmp_path, aiohttp_client, name, status):
    client = await aiohttp_client(create_app(FakeBot(tmp_path)))
    assert (await client.get(f"/admin/static/{name}")).status == status


async def test_stream_sends_new_events(tmp_path, aiohttp_client):
    import asyncio
    import json

    bot = FakeBot(tmp_path)
    client = await aiohttp_client(create_app(bot))
    await login(client)
    resp = await client.get("/admin/api/activity/stream")
    assert resp.headers["Content-Type"] == "text/event-stream"
    await asyncio.sleep(0.05)
    bot.traffic.record("in", "discord", "/request", actor="kwak")
    line = b""
    while not line.startswith(b"data: "):
        line = await asyncio.wait_for(resp.content.readline(), 2)
    assert json.loads(line[6:])["summary"] == "/request"
    resp.close()


def test_config_checks(monkeypatch):
    base = {"DISCORD_TOKEN": "x", "GUILD_ID": "1", "JELLYSEERR_URL": "http://s", "JELLYSEERR_API_KEY": "k",
            "WEBHOOK_SECRET": "s"}
    for key, value in base.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("AI_URL", "http://ollama:11434")
    with pytest.raises(SystemExit, match="AI_MODEL"):
        Config.from_env()
    monkeypatch.setenv("AI_MODEL", "llama3.1:8b")
    monkeypatch.setenv("ADMIN_PASSWORD", "kort")
    with pytest.raises(SystemExit, match="ADMIN_PASSWORD"):
        Config.from_env()
    monkeypatch.setenv("ADMIN_PASSWORD", PASSWORD)
    monkeypatch.setenv("AI_DM", "nee")
    monkeypatch.setenv("AI_CHANNEL_IDS", "5, 6")
    cfg = Config.from_env()
    assert cfg.ai_url == "http://ollama:11434/v1" and cfg.ai_dm is False
    assert cfg.ai_channel_ids == {5, 6} and cfg.needs_message_content
    assert "Kwakkel" in cfg.ai_system_prompt
