import time
from types import SimpleNamespace

import pytest

from duckybot.activity import ActivityLog
from duckybot.admin import COOKIE, make_token, valid_token
from duckybot.config import Config
from duckybot.storage import ConversationStore, LinkStore, ModerationStore, StateStore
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
        self.conversations = ConversationStore(str(tmp_path))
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


# --- gesprekken -----------------------------------------------------------------------

from datetime import datetime, timedelta, timezone  # noqa: E402

import discord  # noqa: E402

from duckybot.bot import DuckyBot, message_preview  # noqa: E402

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def fake_message(id_, author_id, text="", minutes=0, embeds=(), attachments=()):
    return SimpleNamespace(
        id=id_, author=SimpleNamespace(id=author_id, bot=author_id == 1), content=text,
        created_at=NOW - timedelta(minutes=minutes), edited_at=None,
        embeds=[SimpleNamespace(title=t, description=d, url=None) for t, d in embeds],
        attachments=[SimpleNamespace(filename=f, url=f"https://cdn.discordapp.com/{f}", content_type=ct) for f, ct in attachments],
        stickers=[], components=[],
    )


class FakeDM:
    def __init__(self, messages, fail=None):
        self.messages = list(messages)
        self.fail = fail
        self.sent = []

    async def history(self, limit, before=None):
        ordered = sorted(self.messages, key=lambda m: m.id, reverse=True)
        if before is not None:
            ordered = [m for m in ordered if m.id < before.id]
        for message in ordered[:limit]:
            yield message

    async def send(self, text, allowed_mentions=None):
        if self.fail:
            raise self.fail
        self.sent.append((text, allowed_mentions))
        message = fake_message(1000 + len(self.sent), 1, text)
        self.messages.append(message)
        return message


def fake_user(id_, name, channel, bot=False):
    return SimpleNamespace(id=id_, name=name, display_name=name.title(), bot=bot, dm_channel=channel,
                           display_avatar=SimpleNamespace(url=f"https://cdn.discordapp.com/{id_}.png"),
                           __str__=lambda self: name)


class ChatBot(FakeBot):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.user = SimpleNamespace(id=1)
        self.dm = FakeDM([
            fake_message(10, 500, "Hoi Kwakkel", minutes=10),
            fake_message(11, 1, "", minutes=9, embeds=[("🍿 Nu beschikbaar", "Dune staat klaar")]),
            fake_message(12, 500, "Kijk", minutes=1, attachments=[("shot.png", "image/png"), ("log.txt", "text/plain")]),
        ])
        self.users = {500: fake_user(500, "kwak", self.dm), 600: fake_user(600, "dicht", FakeDM([], fail=discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), {"code": 50007, "message": "Cannot send messages to this user"})))}
        member = SimpleNamespace(id=500, bot=False, name="kwak", display_name="Kwak", global_name=None,
                                 display_avatar=SimpleNamespace(url="https://cdn.discordapp.com/500.png"))
        other = SimpleNamespace(id=700, bot=False, name="piet", display_name="Piet", global_name="Pietje",
                                display_avatar=SimpleNamespace(url="https://cdn.discordapp.com/700.png"))
        robot = SimpleNamespace(id=800, bot=True, name="pietbot", display_name="Pietbot", global_name=None,
                                display_avatar=SimpleNamespace(url=""))
        self.guild = SimpleNamespace(members=[member, other, robot], get_member={500: member}.get)

    def get_guild(self, _id):
        return self.guild

    def get_user(self, user_id):
        return self.users.get(user_id)

    async def fetch_user(self, user_id):
        raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown User")


async def test_conversation_read_and_send(tmp_path, aiohttp_client):
    bot = ChatBot(tmp_path)
    bot.conversations.note(500, name="Kwak", avatar=None, ts=(NOW - timedelta(minutes=1)).timestamp(), preview="Kijk", from_user=True)
    client = await aiohttp_client(create_app(bot))
    await login(client)

    listing = await (await client.get("/admin/api/conversations")).json()
    assert listing["unread"] == 1 and listing["items"][0]["user_id"] == "500"

    thread = await (await client.get("/admin/api/conversations/500")).json()
    assert thread["user"]["name"] == "Kwak" and thread["user"]["in_server"] is True
    assert [m["id"] for m in thread["messages"]] == ["10", "11", "12"]  # oudste eerst
    assert thread["messages"][0]["from_user"] and not thread["messages"][1]["from_user"]
    assert thread["messages"][1]["embeds"] == [{"title": "🍿 Nu beschikbaar", "description": "Dune staat klaar", "url": ""}]
    assert [a["image"] for a in thread["messages"][2]["attachments"]] == [True, False]
    assert bot.conversations.unread_count() == 0  # openen = gelezen

    older = await (await client.get("/admin/api/conversations/500?before=12")).json()
    assert [m["id"] for m in older["messages"]] == ["10", "11"]

    sent = await client.post("/admin/api/conversations/500", json={"text": "  Komt goed!  "})
    assert sent.status == 200
    message = (await sent.json())["message"]
    assert message["text"] == "Komt goed!" and message["via_admin"] is True and not message["from_user"]
    text, mentions = bot.dm.sent[0]
    assert text == "Komt goed!" and mentions.everyone is False  # nooit iemand pingen
    assert bot.traffic.recent(source="beheer")[0].summary == "DM verstuurd via de beheerpagina"


async def test_send_errors(tmp_path, aiohttp_client):
    client = await aiohttp_client(create_app(ChatBot(tmp_path)))
    await login(client)
    assert (await client.post("/admin/api/conversations/500", json={"text": "   "})).status == 400
    assert (await client.post("/admin/api/conversations/500", json={"text": "x" * 2001})).status == 400
    assert (await client.post("/admin/api/conversations/500", data="text=hoi")).status == 403  # geen JSON: geweigerd
    assert (await client.post("/admin/api/conversations/500", json={"text": "hoi"},
                              headers={"Origin": "https://evil.example"})).status == 403
    closed = await client.post("/admin/api/conversations/600", json={"text": "hoi"})
    assert closed.status == 409 and "DM's" in (await closed.json())["error"]
    assert (await client.get("/admin/api/conversations/999")).status == 404
    assert (await client.get("/admin/api/conversations/abc")).status == 404


async def test_conversations_need_login(tmp_path, aiohttp_client):
    client = await aiohttp_client(create_app(ChatBot(tmp_path)))
    assert (await client.get("/admin/api/conversations")).status == 401
    assert (await client.post("/admin/api/conversations/500", json={"text": "hoi"})).status == 401
    assert (await client.get("/admin/api/members?q=k")).status == 401


async def test_member_search(tmp_path, aiohttp_client):
    bot = ChatBot(tmp_path)
    bot.links.set(500, 1, "Kwak")
    client = await aiohttp_client(create_app(bot))
    await login(client)
    found = (await (await client.get("/admin/api/members?q=piet")).json())["items"]
    assert [m["user_id"] for m in found] == ["700"]  # geen bots
    everyone = (await (await client.get("/admin/api/members")).json())["items"]
    assert [m["name"] for m in everyone] == ["Kwak", "Piet"] and everyone[0]["linked"] is True


async def test_dm_updates_reach_the_stream(tmp_path, aiohttp_client):
    import asyncio
    import json

    bot = ChatBot(tmp_path)
    client = await aiohttp_client(create_app(bot))
    await login(client)
    resp = await client.get("/admin/api/activity/stream")
    await asyncio.sleep(0.05)
    bot.conversations.note(500, name="Kwak", avatar=None, ts=NOW.timestamp(), preview="hoi", from_user=True, message_id=13)
    lines = []
    while not lines or not lines[-1].startswith(b"data: "):
        lines.append(await asyncio.wait_for(resp.content.readline(), 2))
    assert b"event: dm\n" in lines
    assert json.loads(lines[-1][6:]) == {"user_id": "500", "message_id": "13", "from_user": True, "unread": 1}
    resp.close()


def test_conversation_store(tmp_path):
    store = ConversationStore(str(tmp_path))
    store.note(5, name="Kwak", avatar=None, ts=100, preview="hoi", from_user=True)
    store.note(6, name="Kwek", avatar=None, ts=200, preview="melding", from_user=False)
    assert [c["user_id"] for c in store.all()] == ["6", "5"]  # nieuwste eerst
    assert store.unread_count() == 1  # een bericht van de bot zelf is nooit ongelezen
    store.mark_read(5, 100)
    assert store.unread_count() == 0
    store.note(5, name="Kwak", avatar=None, ts=150, preview="nog iets", from_user=True)
    assert store.unread_count() == 1
    store.note(5, name="Kwak", avatar=None, ts=160, preview="antwoord", from_user=False)
    assert store.unread_count() == 0  # beantwoord = gelezen

    store.add_admin_message(42)
    reloaded = ConversationStore(str(tmp_path))
    assert reloaded.sent_by_admin(42) and not reloaded.sent_by_admin(43)
    assert reloaded.get(5)["preview"] == "antwoord"


def test_message_preview():
    assert message_preview(fake_message(1, 5, "hoi")) == "hoi"
    assert message_preview(fake_message(1, 5, embeds=[("Titel", "tekst")])) == "Titel"
    assert message_preview(fake_message(1, 5, attachments=[("a.png", "image/png")])) == "📎 a.png"


def test_bot_notes_dms_both_ways(tmp_path):
    cfg = Config(discord_token="x", guild_id=1, jellyseerr_url="http://s", jellyseerr_api_key="k",
                 webhook_secret="s", data_dir=str(tmp_path))
    bot = DuckyBot(cfg)
    bot._connection.user = SimpleNamespace(id=1)  # type: ignore[assignment]
    kwak = SimpleNamespace(id=5, bot=False, name="kwak", display_name="Kwak",
                           display_avatar=SimpleNamespace(url="a.png"))
    incoming = fake_message(20, 5, "hoi")
    incoming.author = kwak
    incoming.channel = SimpleNamespace(recipient=kwak)
    bot.note_dm(incoming)
    assert bot.conversations.get(5)["last_from"] == "user"

    reply = fake_message(21, 1, "Kwak terug")
    reply.channel = SimpleNamespace(recipient=kwak)
    bot.note_dm(reply)
    entry = bot.conversations.get(5)
    assert entry["last_from"] == "bot" and entry["preview"] == "Kwak terug" and entry["name"] == "Kwak"

    other_bot = fake_message(22, 9, "spam")
    other_bot.author = SimpleNamespace(id=9, bot=True)
    other_bot.channel = SimpleNamespace(recipient=None)
    bot.note_dm(other_bot)
    assert bot.conversations.get(9) is None
