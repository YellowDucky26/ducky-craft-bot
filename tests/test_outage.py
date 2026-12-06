import os
from types import SimpleNamespace
from unittest import mock

import aiohttp
import pytest
from aiohttp import web

from duckybot.cogs.outage import (
    AgentAnswer, AgentBusy, AgentError, HourlyLimiter, Outage, answer_embed, ask_agent,
)
from duckybot.config import Config

SECRET = "geheim"


def config(**kwargs):
    base = dict(discord_token="x", guild_id=1, jellyseerr_url="http://seerr", jellyseerr_api_key="k",
                webhook_secret="s", agent_url="http://agent/webhook/storing", agent_secret=SECRET)
    base.update(kwargs)
    return Config(**base)


async def agent_server(aiohttp_server, reply, status=200):
    seen = []

    async def handler(request):
        seen.append((request.headers.get("X-Agent-Secret"), await request.json()))
        return web.json_response(reply, status=status)

    app = web.Application()
    app.router.add_post("/webhook/storing", handler)
    server = await aiohttp_server(app)
    return str(server.make_url("/webhook/storing")), seen


async def test_ask_agent_sends_secret_and_parses(aiohttp_server):
    url, seen = await agent_server(aiohttp_server, {"ok": True, "verdict": "probleem", "reply": "Ruben kijkt ernaar."})
    async with aiohttp.ClientSession() as session:
        answer = await ask_agent(session, url, SECRET, service="Jellyfin", description="laadt niet",
                                 reporter="Kwak (@kwak)", timeout=5)
    assert answer == AgentAnswer("probleem", "Ruben kijkt ernaar.")
    assert seen == [(SECRET, {"service": "Jellyfin", "description": "laadt niet", "reporter": "Kwak (@kwak)"})]


async def test_ask_agent_unknown_verdict_and_truncation(aiohttp_server):
    url, seen = await agent_server(aiohttp_server, {"ok": True, "verdict": "???", "reply": ""})
    async with aiohttp.ClientSession() as session:
        answer = await ask_agent(session, url, SECRET, service="x" * 500, description="y" * 5000,
                                 reporter="r", timeout=5)
    assert answer.verdict == "onduidelijk"
    assert len(seen[0][1]["service"]) == 100 and len(seen[0][1]["description"]) == 1000


async def test_ask_agent_errors(aiohttp_server):
    async with aiohttp.ClientSession() as session:
        url, _ = await agent_server(aiohttp_server, {"ok": False, "busy": True})
        with pytest.raises(AgentBusy):
            await ask_agent(session, url, SECRET, service="a", description="b", reporter="r", timeout=5)
        url, _ = await agent_server(aiohttp_server, {"ok": False, "error": "geweigerd"}, status=403)
        with pytest.raises(AgentError, match="403"):
            await ask_agent(session, url, SECRET, service="a", description="b", reporter="r", timeout=5)
        url, _ = await agent_server(aiohttp_server, {"ok": False})
        with pytest.raises(AgentError):
            await ask_agent(session, url, SECRET, service="a", description="b", reporter="r", timeout=5)
        with pytest.raises(AgentError, match="niet bereikbaar"):
            await ask_agent(session, "http://127.0.0.1:9/x", SECRET, service="a", description="b",
                            reporter="r", timeout=5)


def test_hourly_limiter():
    limiter = HourlyLimiter(2)
    assert limiter.allow(1, now=0) and limiter.allow(1, now=10)
    assert not limiter.allow(1, now=20)
    assert limiter.allow(2, now=20)  # per lid
    assert limiter.allow(1, now=3601)  # na een uur weer
    assert all(HourlyLimiter(0).allow(1, now=i) for i in range(50))


def test_answer_embed():
    embed = answer_embed("Jellyfin", "laadt niet", AgentAnswer("geen probleem", "Bij ons werkt alles."))
    assert embed.title.startswith("✅")
    assert embed.description == "Bij ons werkt alles."
    assert "Jellyfin" in embed.fields[0].value
    assert answer_embed("a", "b", AgentAnswer("probleem", "")).description  # nooit leeg


def test_may_report():
    import discord
    role = SimpleNamespace(id=77)
    bot = SimpleNamespace(config=config(agent_role_ids=frozenset({77})), is_admin=lambda u: getattr(u, "admin", False))
    cog = Outage(bot)
    member = mock.Mock(spec=discord.Member)
    member.roles = [role]
    assert cog.may_report(member)
    member.roles = [SimpleNamespace(id=1)]
    assert not cog.may_report(member)
    assert cog.may_report(SimpleNamespace(admin=True))
    # zonder AGENT_ROLE_IDS alleen admins
    cog = Outage(SimpleNamespace(config=config(), is_admin=lambda u: False))
    member.roles = [role]
    assert not cog.may_report(member)


def env(**values):
    base = {"DISCORD_TOKEN": "x", "GUILD_ID": "1", "JELLYSEERR_URL": "http://s", "JELLYSEERR_API_KEY": "k",
            "WEBHOOK_SECRET": "s"}
    base.update(values)
    return mock.patch.dict(os.environ, base, clear=True)


def test_config_agent():
    with env():
        assert not Config.from_env().agent_enabled
    with env(AGENT_URL="http://n8n:5678/webhook/storing", AGENT_SECRET="x", AGENT_ROLE_IDS="5, 6"):
        cfg = Config.from_env()
        assert cfg.agent_enabled and cfg.agent_role_ids == {5, 6} and cfg.agent_rate_limit == 3
    with env(AGENT_URL="http://n8n/x"), pytest.raises(SystemExit, match="AGENT_SECRET"):
        Config.from_env()
    with env(AGENT_URL="n8n/x", AGENT_SECRET="x"), pytest.raises(SystemExit, match="http"):
        Config.from_env()
    with env(AGENT_URL="http://n8n/x", AGENT_SECRET="x", AGENT_TIMEOUT="5000"), pytest.raises(SystemExit, match="840"):
        Config.from_env()
