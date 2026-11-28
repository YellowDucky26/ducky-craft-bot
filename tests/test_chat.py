from types import SimpleNamespace

import aiohttp
import discord
import pytest
from aiohttp import web

from duckybot.ai import AIError, LocalAI, strip_thinking
from duckybot.cogs.chat import Chat, RateLimiter, chat_trigger, clean_prompt, split_message
from duckybot.config import Config, ai_base_url

ME = SimpleNamespace(id=1000, bot=True)
BOT_ROLE = SimpleNamespace(id=55)


def config(**kwargs):
    base = dict(discord_token="x", guild_id=1, jellyseerr_url="http://seerr", jellyseerr_api_key="k",
                webhook_secret="s", ai_url="http://ai/v1", ai_model="llama3.1:8b")
    base.update(kwargs)
    return Config(**base)


def message(*, guild=True, mentions=(), role_mentions=(), bot=False, channel_id=7, parent_id=None, reply_to=None,
            content="hoi"):
    reference = None
    if reply_to is not None:
        reference = SimpleNamespace(resolved=discord.Message.__new__(discord.Message))
        reference.resolved.author = reply_to  # type: ignore[attr-defined]
    return SimpleNamespace(
        guild=SimpleNamespace(self_role=BOT_ROLE) if guild else None,
        author=SimpleNamespace(id=42, bot=bot, display_name="Kwak"),
        mentions=list(mentions), role_mentions=list(role_mentions), content=content,
        channel=SimpleNamespace(id=channel_id, parent_id=parent_id, name="algemeen"),
        reference=reference,
    )


def test_ai_base_url():
    assert ai_base_url("http://ollama:11434") == "http://ollama:11434/v1"
    assert ai_base_url("http://ollama:11434/") == "http://ollama:11434/v1"
    assert ai_base_url("http://lmstudio:1234/v1") == "http://lmstudio:1234/v1"
    assert ai_base_url("https://proxy.lan/ai/v1/") == "https://proxy.lan/ai/v1"
    assert ai_base_url("") == ""


def test_chat_trigger():
    cfg = config(ai_channel_ids=frozenset({99}))
    assert chat_trigger(message(guild=False), ME, cfg) == "dm"
    assert chat_trigger(message(guild=False), ME, config(ai_dm=False)) is None
    assert chat_trigger(message(mentions=[ME]), ME, cfg) == "ping"
    assert chat_trigger(message(role_mentions=[BOT_ROLE]), ME, cfg) == "ping"
    assert chat_trigger(message(reply_to=ME), ME, cfg) == "reply"
    assert chat_trigger(message(reply_to=SimpleNamespace(id=5)), ME, cfg) is None
    assert chat_trigger(message(channel_id=99), ME, cfg) == "kanaal"
    assert chat_trigger(message(channel_id=123, parent_id=99), ME, cfg) == "kanaal"  # draadje in een AI-kanaal
    assert chat_trigger(message(), ME, cfg) is None
    assert chat_trigger(message(guild=False, bot=True), ME, cfg) is None
    assert chat_trigger(message(guild=False), ME, config(ai_url="", ai_model="")) is None


def test_clean_prompt_and_split():
    assert clean_prompt("<@1000> wat is 2+2? <@!1000>", 1000) == "wat is 2+2?"
    assert len(clean_prompt("x" * 5000, 1)) == 1500

    text = ("a" * 1500) + "\n\n" + ("b" * 1500)
    assert split_message(text) == ["a" * 1500, "b" * 1500]
    chunks = split_message("x" * 4500)
    assert [len(c) for c in chunks] == [2000, 2000, 500]
    assert split_message("kort") == ["kort"]


def test_rate_limiter():
    limiter = RateLimiter(2)
    assert limiter.allow(1, now=0) and limiter.allow(1, now=1)
    assert not limiter.allow(1, now=2)
    assert limiter.allow(2, now=2)  # per gebruiker
    assert limiter.allow(1, now=61)
    assert RateLimiter(0).allow(1, now=0)


def test_strip_thinking():
    assert strip_thinking("<think>hmm, even nadenken</think>\nKwak!") == "Kwak!"
    assert strip_thinking("<think>nooit afgesloten") == ""


async def ai_server(aiohttp_server, handler):
    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)

    async def models(_request):
        return web.json_response({"data": [{"id": "qwen3:14b"}, {"id": "llama3.1:8b"}]})

    app.router.add_get("/v1/models", models)
    server = await aiohttp_server(app)
    return str(server.make_url("/v1"))


async def test_local_ai_chat_and_models(aiohttp_server):
    seen = {}

    async def handler(request):
        seen["body"] = await request.json()
        seen["auth"] = request.headers.get("Authorization")
        return web.json_response({"choices": [{"message": {"content": "<think>...</think>Kwak, hallo!"}}]})

    url = await ai_server(aiohttp_server, handler)
    async with aiohttp.ClientSession() as session:
        ai = LocalAI(session, url, "llama3.1:8b", api_key="sleutel", max_tokens=100)
        assert await ai.chat([{"role": "user", "content": "hoi"}]) == "Kwak, hallo!"
        assert await ai.models() == ["llama3.1:8b", "qwen3:14b"]
    assert seen["body"]["model"] == "llama3.1:8b" and seen["body"]["max_tokens"] == 100
    assert seen["body"]["stream"] is False
    assert seen["auth"] == "Bearer sleutel"


async def test_local_ai_errors(aiohttp_server):
    async def handler(_request):
        return web.json_response({"error": {"message": "model 'x' not found"}}, status=404)

    url = await ai_server(aiohttp_server, handler)
    async with aiohttp.ClientSession() as session:
        with pytest.raises(AIError, match="404: model 'x' not found"):
            await LocalAI(session, url, "x").chat([])
        with pytest.raises(AIError, match="niet bereikbaar"):
            await LocalAI(session, "http://127.0.0.1:9/v1", "x").chat([])


async def test_local_ai_empty_answer(aiohttp_server):
    async def handler(_request):
        return web.json_response({"choices": [{"message": {"content": "<think>alleen denken</think>"}}]})

    url = await ai_server(aiohttp_server, handler)
    async with aiohttp.ClientSession() as session:
        with pytest.raises(AIError, match="leeg"):
            await LocalAI(session, url, "x").chat([])


class FakeAI:
    def __init__(self):
        self.calls = []

    async def chat(self, messages):
        self.calls.append(messages)
        return f"antwoord {len(self.calls)}"


async def test_chat_keeps_history_per_channel():
    bot = SimpleNamespace(config=config(ai_history=4), ai=FakeAI(), is_admin=lambda u: False)
    chat = Chat(bot)  # type: ignore[arg-type]
    author = SimpleNamespace(display_name="Kwak", id=42)

    assert await chat.answer(7, author, "eerste", "in #algemeen") == "antwoord 1"
    await chat.answer(7, author, "tweede", "in #algemeen")
    await chat.answer(8, author, "ander kanaal", "in #anders")
    await chat.answer(7, author, "derde", "in #algemeen")

    last = bot.ai.calls[-1]
    assert last[0]["role"] == "system" and "Kwakkel" in last[0]["content"] and "Kwak" in last[0]["content"]
    # Het andere kanaal telt niet mee; de geschiedenis is hooguit 4 berichten.
    assert [m["content"] for m in last[1:]] == ["Kwak: eerste", "antwoord 1", "Kwak: tweede", "antwoord 2", "Kwak: derde"]
    assert [m["content"] for m in chat.history[7]] == ["Kwak: tweede", "antwoord 2", "Kwak: derde", "antwoord 4"]
    assert chat.stats["answers"] == 4


def test_may_chat_with_roles():
    restricted = SimpleNamespace(config=config(ai_role_ids=frozenset({5})), ai=None, is_admin=lambda u: False,
                                 get_guild=lambda i: None)
    assert Chat(restricted).may_chat(SimpleNamespace(id=9)) is False  # type: ignore[arg-type]
    admin = SimpleNamespace(config=config(ai_role_ids=frozenset({5})), ai=None, is_admin=lambda u: True)
    assert Chat(admin).may_chat(SimpleNamespace(id=9))  # type: ignore[arg-type]
    everyone = SimpleNamespace(config=config(), ai=None, is_admin=lambda u: False)
    assert Chat(everyone).may_chat(SimpleNamespace(id=9))  # type: ignore[arg-type]
