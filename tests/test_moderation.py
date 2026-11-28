from datetime import timedelta
from types import SimpleNamespace

from duckybot.cogs.moderation import Moderation, case_embed, format_duration, hierarchy_problem, parse_duration
from duckybot.config import Config
from duckybot.storage import ModerationStore


def test_parse_duration():
    assert parse_duration("10m") == timedelta(minutes=10)
    assert parse_duration("10") == timedelta(minutes=10)  # kaal getal = minuten
    assert parse_duration("2u") == parse_duration("2h") == timedelta(hours=2)
    assert parse_duration("1h30m") == timedelta(minutes=90)
    assert parse_duration("1d 12u") == timedelta(hours=36)
    assert parse_duration("1w") == timedelta(days=7)
    assert parse_duration("45s") == timedelta(seconds=45)
    for bad in ("", "abc", "10x", "m10", "0m", "1h abc"):
        assert parse_duration(bad) is None, bad


def test_format_duration():
    assert format_duration(timedelta(minutes=1)) == "1 minuut"
    assert format_duration(timedelta(minutes=90)) == "1 uur en 30 minuten"
    assert format_duration(timedelta(days=2, hours=3, minutes=5)) == "2 dagen en 3 uur"
    assert format_duration(timedelta(seconds=30)) == "30 seconden"


def member(id_, top, *, bot=False, owner_id=1):
    guild = SimpleNamespace(owner_id=owner_id)
    return SimpleNamespace(id=id_, top_role=top, bot=bot, guild=guild, mention=f"<@{id_}>")


def test_hierarchy():
    me = member(100, 50)
    mod = member(2, 20)
    assert hierarchy_problem(mod, member(3, 10), me) is None
    assert "Jezelf" in hierarchy_problem(mod, mod, me)
    assert "zichzelf" in hierarchy_problem(mod, member(100, 50), me)
    assert "eigenaar" in hierarchy_problem(mod, member(1, 5), me)
    assert "Bots" in hierarchy_problem(mod, member(4, 5, bot=True), me)
    assert "hogere rol" in hierarchy_problem(mod, member(5, 20), me)
    # de eigenaar mag iedereen onder de bot modereren
    assert hierarchy_problem(member(1, 99), member(6, 30), me) is None
    assert "rollenlijst" in hierarchy_problem(member(1, 99), member(7, 60), me)


def test_store(tmp_path):
    store = ModerationStore(str(tmp_path))
    first = store.add("warn", user_id=5, user_name="kwak", moderator_id=2, moderator_name="mod", reason="spam", ts="t")
    store.add("timeout", user_id=5, user_name="kwak", moderator_id=2, moderator_name="mod", reason="", ts="t", minutes=60)
    store.add("warn", user_id=6, user_name="kwek", moderator_id=2, moderator_name="mod", reason="", ts="t")
    assert first["id"] == 1
    assert len(store.for_user(5)) == 2 and len(store.for_user(5, "warn")) == 1
    assert [c["id"] for c in store.recent()] == [3, 2, 1]
    assert store.counts() == {"warn": 2, "timeout": 1}

    reloaded = ModerationStore(str(tmp_path))
    assert reloaded.get(2)["minutes"] == 60
    assert reloaded.remove(1)["reason"] == "spam"
    assert reloaded.get(1) is None
    # nummers worden niet hergebruikt
    assert reloaded.add("kick", user_id=7, user_name="k", moderator_id=2, moderator_name="m", reason="", ts="t")["id"] == 4


def test_case_embed_for_channel_purge():
    case = {"id": 9, "action": "purge", "user_id": 3, "user_name": "#algemeen", "moderator_id": 2,
            "moderator_name": "mod", "reason": "12 bericht(en) in #algemeen", "ts": "t"}
    embed = case_embed(case)
    assert embed.fields[0].name == "Kanaal" and embed.fields[0].value == "#algemeen"
    assert "#9" in embed.title


class FakeMember:
    def __init__(self):
        self.id = 5
        self.timeouts = []
        self.guild = SimpleNamespace(name="Ducky-Craft")

    async def timeout(self, delta, reason=None):
        self.timeouts.append((delta, reason))

    def __str__(self):
        return "kwak"


async def test_escalation_after_every_third_warning(tmp_path):
    cfg = Config(discord_token="x", guild_id=1, jellyseerr_url="http://s", jellyseerr_api_key="k",
                 webhook_secret="s", data_dir=str(tmp_path), warn_timeout_after=3, warn_timeout_minutes=30,
                 admin_channel_id=77)
    sent, dms = [], []

    async def send_to(channel_id, **kwargs):
        sent.append(channel_id)

    async def dm(user_id, **kwargs):
        dms.append(user_id)
        return True

    bot = SimpleNamespace(config=cfg, moderation=ModerationStore(str(tmp_path)), send_to=send_to, dm=dm)
    cog = Moderation(bot)  # type: ignore[arg-type]
    target = FakeMember()

    await cog.escalate(target, 2)
    assert target.timeouts == []
    await cog.escalate(target, 3)
    assert target.timeouts == [(timedelta(minutes=30), "Automatisch na 3 waarschuwingen")]
    case = bot.moderation.recent()[0]
    assert case["action"] == "timeout" and case["moderator_id"] == 0 and "automatisch" in case["moderator_name"]
    assert sent == [77] and dms == [5]  # modlog valt terug op het adminkanaal
