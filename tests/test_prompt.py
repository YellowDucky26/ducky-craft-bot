import contextlib
import os
from types import SimpleNamespace
from unittest import mock

import aiohttp
import pytest
from aiohttp import web

from duckybot.cogs.chat import chat_trigger
from duckybot.cogs.inbox import Inbox
from duckybot.cogs.prompt import Approval, Prompt
from duckybot.config import Config

OWNER = 42


def config(**kwargs):
    base = dict(discord_token="x", guild_id=1, jellyseerr_url="http://seerr", jellyseerr_api_key="k",
                webhook_secret="s", prompt_url="http://agent/chat", prompt_secret="geheim",
                prompt_user_ids=frozenset({OWNER}), prompt_timeout=5)
    base.update(kwargs)
    return Config(**base)


def dm(author_id=OWNER, content="hoi", guild=None, bot=False):
    @contextlib.asynccontextmanager
    async def typing():
        yield

    return SimpleNamespace(
        guild=guild, content=content, reply=mock.AsyncMock(), mentions=[], role_mentions=[],
        author=SimpleNamespace(id=author_id, bot=bot),
        channel=SimpleNamespace(id=7, typing=typing, send=mock.AsyncMock()),
    )


@contextlib.asynccontextmanager
async def running(aiohttp_server, reply, status=200):
    seen = []

    async def handler(request):
        seen.append((request.headers.get("X-Agent-Secret"), await request.json()))
        return web.json_response(reply, status=status)

    app = web.Application()
    app.router.add_post("/chat", handler)
    server = await aiohttp_server(app)
    async with aiohttp.ClientSession() as http:
        yield Prompt(SimpleNamespace(config=config(prompt_url=str(server.make_url("/chat"))), http_session=http)), seen


async def test_dm_answers_and_continues_session(aiohttp_server):
    async with running(aiohttp_server, {"ok": True, "reply": "a" * 2500, "session": "s1"}) as (cog, seen):
        msg = dm()
        await cog.on_message(msg)
        assert [len(c.args[0]) for c in msg.channel.send.call_args_list] == [2000, 500]
        await cog.on_message(dm(content="en nu?"))
    assert seen == [("geheim", {"prompt": "hoi", "session": "", "execute": False}),
                    ("geheim", {"prompt": "en nu?", "session": "s1", "execute": False})]


async def test_ignores_others_and_guild(aiohttp_server):
    async with running(aiohttp_server, {"ok": True, "reply": "x"}) as (cog, seen):
        for msg in (dm(author_id=5), dm(guild=object()), dm(bot=True)):
            await cog.on_message(msg)
            msg.reply.assert_not_called()
            msg.channel.send.assert_not_called()
    assert not seen


@pytest.mark.parametrize("status,text", [(429, "⏳"), (403, "403"), (500, "500")])
async def test_errors(aiohttp_server, status, text):
    async with running(aiohttp_server, {"ok": False}, status) as (cog, _):
        send = mock.AsyncMock()
        await cog.converse(OWNER, "hoi", send)
        assert text in send.call_args.args[0]
        assert not cog._busy


async def test_command(aiohttp_server):
    async with running(aiohttp_server, {"ok": True, "reply": "kwak", "session": "s2"}) as (cog, seen):
        def interaction(uid):
            return SimpleNamespace(user=SimpleNamespace(id=uid), followup=SimpleNamespace(send=mock.AsyncMock()),
                                   response=SimpleNamespace(defer=mock.AsyncMock(), send_message=mock.AsyncMock()))

        stranger = interaction(5)
        await cog.prompt.callback(cog, stranger, "hoi")
        stranger.response.send_message.assert_awaited_once()
        assert not seen
        cog.sessions[OWNER] = "oud"
        owner = interaction(OWNER)
        await cog.prompt.callback(cog, owner, "hoi", True)
        assert seen[0][1]["session"] == ""
        assert owner.followup.send.call_args.kwargs["ephemeral"] is True


async def test_other_cogs_leave_prompt_dm_alone():
    cfg = config(ai_url="http://ai/v1", ai_model="m", forward_user_id=9)
    me = SimpleNamespace(id=1000)
    assert chat_trigger(dm(), me, cfg) is None
    assert chat_trigger(dm(author_id=5), me, cfg) == "dm"
    bot = SimpleNamespace(config=cfg, user=me, dm=mock.AsyncMock())
    await Inbox(bot).on_message(dm())
    bot.dm.assert_not_called()


def test_config():
    base = {"DISCORD_TOKEN": "x", "GUILD_ID": "1", "JELLYSEERR_URL": "http://s", "JELLYSEERR_API_KEY": "k",
            "WEBHOOK_SECRET": "s"}
    with mock.patch.dict(os.environ, base, clear=True):
        assert not Config.from_env().may_prompt(OWNER)
        os.environ.update(PROMPT_URL="http://a/chat", PROMPT_SECRET="x")
        with pytest.raises(SystemExit, match="PROMPT_USER_IDS"):
            Config.from_env()
        os.environ["PROMPT_USER_IDS"] = str(OWNER)
        assert Config.from_env().may_prompt(OWNER) and not Config.from_env().may_prompt(5)


ACTION = {"host": "apollo", "command": "sudo reboot", "reason": "herstart"}
RESULT = {"host": "apollo", "command": "sudo reboot", "exit": 0, "output": "klaar"}


@contextlib.asynccontextmanager
async def executing(aiohttp_server, *exec_replies):
    chat, runs, todo = [], [], list(exec_replies)

    async def on_chat(request):
        chat.append(await request.json())
        more = len(chat) <= len([r for r in exec_replies if not r.get("needs_approval")]) or len(chat) == 1
        return web.json_response({"ok": True, "reply": "bezig" if more else "klaar", "session": "s",
                                  "actions": [ACTION] if more else []})

    async def on_run(request):
        assert request.headers["X-Agent-Secret"] == "ander"
        runs.append(await request.json())
        return web.json_response(todo.pop(0))

    app = web.Application()
    app.router.add_post("/chat", on_chat)
    app.router.add_post("/run", on_run)
    server = await aiohttp_server(app)
    cfg = config(prompt_url=str(server.make_url("/chat")), prompt_exec_url=str(server.make_url("/run")),
                 prompt_exec_secret="ander")
    async with aiohttp.ClientSession() as http:
        yield Prompt(SimpleNamespace(config=cfg, http_session=http)), chat, runs


def sender(click=None):
    """Een nep-Discord: klikt bij een bevestiging op de knop, of laat hem verlopen."""
    sent = []

    async def send(content=None, **kwargs):
        sent.append(content or kwargs["embed"].title)
        if view := kwargs.get("view"):
            assert ACTION["command"] in kwargs["embed"].fields[0].value
            if click is None:
                view.stop()
            else:
                press = SimpleNamespace(user=SimpleNamespace(id=OWNER), response=SimpleNamespace(edit_message=mock.AsyncMock()))
                await view._finish(press, click)

    return send, sent


async def test_safe_command_runs_without_asking(aiohttp_server):
    async with executing(aiohttp_server, {"ok": True, "results": [RESULT]}) as (cog, chat, runs):
        send, sent = sender()
        await cog.converse(OWNER, "doe", send)
    assert [r["approved"] for r in runs] == [False]
    assert chat[1]["results"] == [RESULT] and sent[-1] == "klaar" and "Automatisch" in sent[1]


NEEDS = {"needs_approval": True, "why": ["apollo: reboot"]}


async def test_critical_runs_only_after_click(aiohttp_server):
    async with executing(aiohttp_server, NEEDS, {"ok": True, "results": [RESULT]}) as (cog, chat, runs):
        send, sent = sender(True)
        await cog.converse(OWNER, "doe", send)
    assert [r["approved"] for r in runs] == [False, True]
    assert runs[0]["actions"] == runs[1]["actions"] == [ACTION]
    assert "na akkoord" in sent[2]


@pytest.mark.parametrize("click", [False, None])
async def test_critical_not_run_when_denied_or_expired(aiohttp_server, click):
    async with executing(aiohttp_server, NEEDS) as (cog, chat, runs):
        send, _ = sender(click)
        await cog.converse(OWNER, "doe", send)
    assert [r["approved"] for r in runs] == [False]
    assert len(chat) == (2 if click is False else 1)
    if click is False:
        assert "afgewezen" in chat[1]["note"]
    assert not cog._busy


async def test_only_owner_can_click():
    view = Approval(OWNER, SimpleNamespace())
    assert await view.interaction_check(SimpleNamespace(user=SimpleNamespace(id=OWNER)))
    assert not await view.interaction_check(SimpleNamespace(user=SimpleNamespace(id=5)))
    view.approved = False
    assert not await view.interaction_check(SimpleNamespace(user=SimpleNamespace(id=OWNER)))
