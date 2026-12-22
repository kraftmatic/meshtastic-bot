import asyncio
import re
import time

import pytest
from textual.events import Click
from textual.widgets import Input, Static

from meshchat.app import ChatApp, ChatLine, HelpScreen, NodeLine, NodePanel
from meshchat.bot import BotEngine, ChatContext
from meshchat.events import NodesEvent, NodeSnapshot
from meshchat.mock_backend import MOCK_NODES, MockBackend


class FakeSend:
    def __init__(self):
        self.sent = []
        self.dests = []
        self.reply_tos = []
        self.channels = []

    async def __call__(self, text, dest=None, reply_to=None, channel=None):
        self.sent.append(text)
        self.dests.append(dest)
        self.reply_tos.append(reply_to)
        self.channels.append(channel)


class FakeLLM:
    def __init__(self, reply_text="llm reply here", spark_text="llm fact"):
        self.reply_text = reply_text
        self.spark_text = spark_text
        self.last_error = None
        self.calls = []

    async def reply(self, ctx):
        self.calls.append(("reply", ctx.text))
        return self.reply_text

    async def spark(self):
        self.calls.append(("spark", None))
        return self.spark_text


def make_bot(cfg=None, llm=None, state_path=None):
    bot = BotEngine(
        cfg, reply_delay=(0, 0.001), llm=llm, state_path=state_path
    )
    bot.my_id = "!me"
    bot.wire(FakeSend())
    return bot


async def test_keyword_trigger_replies_tagged():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/ping")
    await asyncio.sleep(0.05)
    assert bot._send.sent == ["[bot] pong"]


async def test_trigger_with_punctuation():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/ping!")
    await asyncio.sleep(0.05)
    assert bot._send.sent == ["[bot] pong"]


async def test_bare_keyword_does_not_trigger():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "ping")
    await asyncio.sleep(0.05)
    assert bot._send.sent == []


async def test_plain_chatter_never_replies():
    # even addressing the bot by name no longer does anything — slash only
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "bot what's life like?")
    bot.observe("!abc", "can anyone help me with this")
    await asyncio.sleep(0.05)
    assert bot._send.sent == []


async def test_unknown_command_is_silent():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/bogus")
    await asyncio.sleep(0.05)
    assert bot._send.sent == []


async def test_disabled_bot_is_silent():
    bot = make_bot({"enabled": False})
    bot.observe("!abc", "/ping")
    await asyncio.sleep(0.05)
    assert bot._send.sent == []


async def test_ignores_own_messages():
    bot = make_bot({"enabled": True})
    bot.observe("!me", "/ping")
    await asyncio.sleep(0.05)
    assert bot._send.sent == []
    assert "!me" not in bot._seen


async def test_per_node_cooldown():
    bot = make_bot(
        {"enabled": True, "cooldown_seconds": 60, "global_gap_seconds": 0}
    )
    bot.observe("!abc", "/ping")
    bot.observe("!abc", "/ping")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 1
    # a different node is not cooldown-blocked
    bot.observe("!other", "/ping")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 2


async def test_global_gap_limits_all_replies():
    bot = make_bot(
        {"enabled": True, "global_gap_seconds": 60, "cooldown_seconds": 0}
    )
    bot.observe("!a", "/ping")
    bot.observe("!b", "/ping")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 1


async def test_custom_trigger_from_config():
    bot = make_bot(
        {"enabled": True, "triggers": [{"match": "weather?", "reply": "sunny"}]}
    )
    bot.observe("!abc", "/weather")
    await asyncio.sleep(0.05)
    assert bot._send.sent == ["[bot] sunny"]


async def test_custom_trigger_overrides_builtin():
    bot = make_bot(
        {"enabled": True, "triggers": [{"match": "ping", "reply": "custompong"}]}
    )
    bot.observe("!abc", "/ping")
    await asyncio.sleep(0.05)
    assert bot._send.sent == ["[bot] custompong"]


async def test_list_reply_picks_one():
    bot = make_bot(
        {
            "enabled": True,
            "triggers": [{"match": "test", "reply": ["one", "two", "three"]}],
        }
    )
    bot.observe("!abc", "/test")
    await asyncio.sleep(0.05)
    assert bot._send.sent[0] in ("[bot] one", "[bot] two", "[bot] three")


# --- info commands ---


async def test_time_reply():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/time")
    await asyncio.sleep(0.05)
    assert re.search(r"it's \d{2}:\d{2}", bot._send.sent[0])


async def test_uptime_reply():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/uptime")
    await asyncio.sleep(0.05)
    assert "up " in bot._send.sent[0]


async def test_nodes_reply():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/nodes", nodes=list(MOCK_NODES))
    await asyncio.sleep(0.05)
    assert "4 nodes" in bot._send.sent[0]
    assert "BaseStation" in bot._send.sent[0]


async def test_who_alias():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/who", nodes=list(MOCK_NODES))
    await asyncio.sleep(0.05)
    assert "4 nodes" in bot._send.sent[0]


# --- /lastseen ---


async def test_lastseen_lists_recent_senders():
    nodes = [
        NodeSnapshot("!a", "Alpha", "A"),
        NodeSnapshot("!b", "Bravo", "B"),
    ]
    bot = make_bot({"enabled": True, "cooldown_seconds": 0, "global_gap_seconds": 0})
    bot.observe("!a", "hello", nodes=nodes)
    bot.observe("!b", "hi", nodes=nodes)
    bot.observe("!a", "/lastseen", nodes=nodes)
    await asyncio.sleep(0.05)
    reply = bot._send.sent[0]
    assert "last seen:" in reply
    # most recent sender (Alpha, who issued the command) listed first
    assert reply.index("Alpha") < reply.index("Bravo")


async def test_lastseen_caps_at_ten():
    bot = make_bot({"enabled": True, "cooldown_seconds": 0, "global_gap_seconds": 0})
    for i in range(12):
        bot.observe(f"!node{i}", f"msg {i}")
    bot.observe("!asker", "/lastseen")
    await asyncio.sleep(0.05)
    reply = bot._send.sent[0]
    # 10 most recent + the asker = 11 recorded; list shows at most 10
    assert reply.count("!node") <= 10
    assert "!node0" not in reply  # oldest dropped
    assert "!node11" in reply


async def test_lastseen_user_by_long_name():
    bot = make_bot({"enabled": True, "cooldown_seconds": 0, "global_gap_seconds": 0})
    bot.observe("!a1b2c3d4", "hi", nodes=list(MOCK_NODES))
    bot._seen["!a1b2c3d4"]["ts"] = time.time() - 600
    bot.observe("!asker", "/lastseen BaseStation", nodes=list(MOCK_NODES))
    await asyncio.sleep(0.05)
    assert "BaseStation was last seen 10m ago" in bot._send.sent[0]


async def test_lastseen_user_by_short_name_and_id():
    bot = make_bot({"enabled": True, "cooldown_seconds": 0, "global_gap_seconds": 0})
    bot.observe("!a1b2c3d4", "hi", nodes=list(MOCK_NODES))
    bot.observe("!asker", "/lastseen BASE", nodes=list(MOCK_NODES))
    await asyncio.sleep(0.05)
    assert any("BaseStation" in m for m in bot._send.sent)
    bot.observe("!asker2", "/lastseen !a1b2c3d4", nodes=list(MOCK_NODES))
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 2


async def test_lastseen_unknown_user():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/lastseen Ghost")
    await asyncio.sleep(0.05)
    assert "don't know anyone named 'Ghost'" in bot._send.sent[0]


async def test_lastseen_node_without_messages():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/lastseen BaseStation", nodes=list(MOCK_NODES))
    await asyncio.sleep(0.05)
    reply = bot._send.sent[0]
    assert "no messages from BaseStation" in reply
    assert "node was heard" in reply


def test_lastseen_nobody_yet():
    bot = make_bot({"enabled": True})
    reply = bot._cmd_lastseen(ChatContext(sender_id="!x", text="/lastseen"))
    assert reply == "haven't seen anyone yet"


async def test_seen_tracking_works_while_disabled():
    bot = make_bot({"enabled": False})
    bot.observe("!abc", "just chatter", nodes=list(MOCK_NODES))
    assert "!abc" in bot._seen


async def test_seen_and_names_persist(tmp_path):
    state = tmp_path / "bot_state.json"
    b1 = make_bot({"enabled": True}, state_path=state)
    b1.observe("!a1b2c3d4", "hi", nodes=list(MOCK_NODES))
    saved_ts = b1._seen["!a1b2c3d4"]["ts"]
    b2 = make_bot({"enabled": True}, state_path=state)
    assert b2._seen["!a1b2c3d4"]["name"] == "BaseStation"
    assert abs(b2._seen["!a1b2c3d4"]["ts"] - saved_ts) < 0.01


# --- /hug ---


async def test_hug_replies_and_counts():
    bot = make_bot({"enabled": True, "cooldown_seconds": 0, "global_gap_seconds": 0})
    bot.observe("!5e6f7a8b", "/hug BaseStation", nodes=list(MOCK_NODES))
    await asyncio.sleep(0.05)
    reply = bot._send.sent[0]
    assert "Hilltop Relay sends BaseStation a big hug" in reply
    assert "hug #1" in reply


async def test_hug_count_increments():
    bot = make_bot({"enabled": True, "cooldown_seconds": 0, "global_gap_seconds": 0})
    bot.observe("!a", "/hug Rover", nodes=list(MOCK_NODES))
    bot.observe("!b", "/hug Rover", nodes=list(MOCK_NODES))
    await asyncio.sleep(0.05)
    # the two replies race their random delays, so don't rely on order
    assert any("hug #1" in m for m in bot._send.sent)
    assert any("hug #2" in m for m in bot._send.sent)
    assert bot._hugs["!33445566"] == 2


async def test_hug_unknown_user():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/hug Ghost")
    await asyncio.sleep(0.05)
    assert "i don't see 'Ghost' on the mesh" in bot._send.sent[0]


async def test_hug_no_args():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/hug")
    await asyncio.sleep(0.05)
    assert "/hug <name>" in bot._send.sent[0]


async def test_hug_self():
    bot = make_bot({"enabled": True})
    bot.observe("!a1b2c3d4", "/hug BaseStation", nodes=list(MOCK_NODES))
    await asyncio.sleep(0.05)
    assert "gives themselves a hug" in bot._send.sent[0]


async def test_hugs_leaderboard():
    bot = make_bot({"enabled": True, "cooldown_seconds": 0, "global_gap_seconds": 0})
    bot.observe("!a", "/hug Rover", nodes=list(MOCK_NODES))
    bot.observe("!b", "/hug Rover", nodes=list(MOCK_NODES))
    bot.observe("!c", "/hug BaseStation", nodes=list(MOCK_NODES))
    bot.observe("!d", "/hugs", nodes=list(MOCK_NODES))
    await asyncio.sleep(0.05)
    reply = next(m for m in bot._send.sent if "hugs given" in m)
    assert "3 hugs given" in reply
    assert "Rover x2" in reply and "BaseStation x1" in reply
    assert reply.index("Rover") < reply.index("BaseStation")


async def test_hugs_empty():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/hugs")
    await asyncio.sleep(0.05)
    assert "no hugs given yet" in bot._send.sent[0]


async def test_hugs_persist_across_instances(tmp_path):
    state = tmp_path / "bot_state.json"
    b1 = make_bot({"enabled": True}, state_path=state)
    b1.observe("!a", "/hug Rover", nodes=list(MOCK_NODES))
    await asyncio.sleep(0.05)
    b2 = make_bot({"enabled": True}, state_path=state)
    assert b2._hugs["!33445566"] == 1
    b2.observe("!b", "/hugs", nodes=list(MOCK_NODES))
    await asyncio.sleep(0.05)
    assert any("Rover x1" in m for m in b2._send.sent)


# --- /help ---


async def test_help_gets_dm_not_broadcast():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/help")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 1
    assert bot._send.dests == ["!abc"]
    assert "/ping" in bot._send.sent[0]
    assert "/lastseen" in bot._send.sent[0]
    assert "/hug" in bot._send.sent[0]


async def test_bare_help_does_nothing():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "help")
    await asyncio.sleep(0.05)
    assert bot._send.sent == []


# --- /ask (llm) ---


async def test_ask_routes_to_llm():
    llm = FakeLLM()
    bot = make_bot({"enabled": True}, llm=llm)
    bot.set_ai_enabled(True)
    bot.observe("!abc", "/ask what is life?")
    await asyncio.sleep(0.05)
    assert llm.calls == [("reply", "what is life?")]
    assert bot._send.sent == ["[bot] llm reply here"]


async def test_ask_no_args():
    llm = FakeLLM()
    bot = make_bot({"enabled": True}, llm=llm)
    bot.set_ai_enabled(True)
    bot.observe("!abc", "/ask")
    await asyncio.sleep(0.05)
    assert llm.calls == []
    assert "/ask <question>" in bot._send.sent[0]


async def test_ask_without_llm():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/ask anything")
    await asyncio.sleep(0.05)
    assert "ai brain configured" in bot._send.sent[0]


async def test_ask_ai_disabled():
    llm = FakeLLM()
    bot = make_bot({"enabled": True}, llm=llm)
    bot.set_ai_enabled(False)
    bot.observe("!abc", "/ask anything")
    await asyncio.sleep(0.05)
    assert llm.calls == []
    assert "ai is switched off" in bot._send.sent[0]


async def test_ask_llm_failure_falls_back():
    llm = FakeLLM(reply_text=None)
    llm.last_error = "boom"
    notes = []
    bot = make_bot({"enabled": True}, llm=llm)
    bot._notify = notes.append
    bot.set_ai_enabled(True)
    bot.observe("!abc", "/ask anything")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 1
    assert bot._send.sent[0] != "None"
    assert any("llm failed" in n for n in notes)


async def test_ask_empty_llm_reply_falls_back():
    llm = FakeLLM(reply_text="")
    bot = make_bot({"enabled": True}, llm=llm)
    bot.set_ai_enabled(True)
    bot.observe("!abc", "/ask anything")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent[0]) > len("[bot] ")


# --- /roll, /8ball, /fact ---


async def test_roll_default_d6():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/roll")
    await asyncio.sleep(0.05)
    m = re.search(r"rolls a d6: (\d+)", bot._send.sent[0])
    assert m and 1 <= int(m.group(1)) <= 6


async def test_roll_ndm():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/roll 2d6")
    await asyncio.sleep(0.05)
    m = re.search(r"rolls 2d6: (\d+) \+ (\d+) = (\d+)", bot._send.sent[0])
    assert m
    assert int(m.group(1)) + int(m.group(2)) == int(m.group(3))


async def test_roll_d20():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/roll d20")
    await asyncio.sleep(0.05)
    m = re.search(r"rolls a d20: (\d+)", bot._send.sent[0])
    assert m and 1 <= int(m.group(1)) <= 20


async def test_roll_bad_input():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/roll xyz")
    await asyncio.sleep(0.05)
    assert "usage:" in bot._send.sent[0]


async def test_roll_out_of_bounds():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/roll 50d6")
    await asyncio.sleep(0.05)
    assert "keep it sane" in bot._send.sent[0]


async def test_8ball_answers():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/8ball will it rain?")
    await asyncio.sleep(0.05)
    assert "shakes the 8-ball:" in bot._send.sent[0]


async def test_8ball_needs_question():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/8ball")
    await asyncio.sleep(0.05)
    assert "/8ball <question>" in bot._send.sent[0]


async def test_fact_uses_spark():
    llm = FakeLLM()
    bot = make_bot({"enabled": True}, llm=llm)
    bot.set_ai_enabled(True)
    bot.observe("!abc", "/fact")
    await asyncio.sleep(0.05)
    assert llm.calls == [("spark", None)]
    assert bot._send.sent == ["[bot] llm fact"]


async def test_fact_without_llm():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/fact")
    await asyncio.sleep(0.05)
    assert "ai brain configured" in bot._send.sent[0]


async def test_fact_ai_disabled():
    llm = FakeLLM()
    bot = make_bot({"enabled": True}, llm=llm)
    bot.set_ai_enabled(False)
    bot.observe("!abc", "/fact")
    await asyncio.sleep(0.05)
    assert llm.calls == []
    assert "ai is switched off" in bot._send.sent[0]


# --- handles() / local_command() ---


def test_handles():
    bot = make_bot({"enabled": False})
    assert bot.handles("/ping")
    assert bot.handles("/hug someone")
    assert not bot.handles("/bogus")
    assert not bot.handles("not a command")


async def test_local_command_answers_operator():
    bot = make_bot({"enabled": True})
    bot.local_command("/ping")
    await asyncio.sleep(0.05)
    assert bot._send.sent == ["[bot] pong"]


async def test_local_command_ignores_non_commands():
    bot = make_bot({"enabled": True})
    bot.local_command("hello mesh")
    await asyncio.sleep(0.05)
    assert bot._send.sent == []


# --- app-level integration ---


async def test_operator_command_goes_to_mesh_and_gets_answer():
    backend = MockBackend(script=[])
    bot = BotEngine({"enabled": True}, reply_delay=(0, 0.001))
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/ping"
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert "/ping" in backend.sent
        assert "[bot] pong" in backend.sent
        assert any("<you> /ping" in line for line in app.history)
        assert any("<you> [bot] pong" in line for line in app.history)


async def test_unknown_slash_command_not_sent():
    backend = MockBackend(script=[])
    bot = BotEngine({"enabled": True}, reply_delay=(0, 0.001))
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/bogus"
        await pilot.press("enter")
        await pilot.pause()
        assert backend.sent == []
        assert any("unknown command" in line for line in app.history)


async def test_slash_bot_command_not_sent_to_mesh():
    backend = MockBackend(script=[])
    bot = BotEngine({"enabled": False}, reply_delay=(0, 0.001))
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/bot on"
        await pilot.press("enter")
        await pilot.pause()
        assert "/bot on" not in backend.sent
        assert bot.enabled
        assert any("bot enabled" in line for line in app.history)


async def test_bot_reply_flows_through_backend():
    backend = MockBackend(script=[])
    bot = BotEngine(
        {"enabled": True, "global_gap_seconds": 0}, reply_delay=(0, 0.001)
    )
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!a1b2c3d4", "/ping")
        await pilot.pause(0.1)
        assert any("<you> [bot] pong" in line for line in app.history)
        assert "[bot] pong" in backend.sent


async def test_bot_status_command():
    backend = MockBackend(script=[])
    bot = BotEngine({"enabled": True})
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/bot"
        await pilot.press("enter")
        await pilot.pause()
        assert any("bot is on" in line for line in app.history)


async def test_msg_command_sends_dm():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/msg BaseStation hello there"
        await pilot.press("enter")
        await pilot.pause()
        assert backend.sent == ["hello there"]
        assert backend.dests == ["!a1b2c3d4"]
        assert any("you→BaseStation" in line for line in app.history)


async def test_msg_unknown_node():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/msg GhostNode hi"
        await pilot.press("enter")
        await pilot.pause()
        assert backend.sent == []
        assert any("unknown node" in line for line in app.history)


async def test_incoming_help_triggers_bot_dm():
    backend = MockBackend(script=[])
    bot = BotEngine(
        {"enabled": True, "global_gap_seconds": 0}, reply_delay=(0, 0.001)
    )
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!a1b2c3d4", "/help")
        await pilot.pause(0.1)
        assert backend.dests[-1] == "!a1b2c3d4"
        assert any("you→BaseStation" in line for line in app.history)


async def test_channel_traffic_feeds_lastseen():
    backend = MockBackend(script=[])
    bot = BotEngine({"enabled": True}, reply_delay=(0, 0.001))
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!a1b2c3d4", "just chatting")
        await pilot.pause()
        assert bot._seen["!a1b2c3d4"]["name"] == "BaseStation"


async def test_botstate_indicator_shows_and_follows_toggle():
    backend = MockBackend(script=[])
    bot = BotEngine({"enabled": True})
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        w = app.query_one("#botstate", Static)
        assert str(w.render()) == "bot:on"
        assert "on" in w.classes
        await pilot.press("ctrl+b")
        await pilot.pause()
        assert str(w.render()) == "bot:off"
        assert "off" in w.classes


async def test_botstate_indicator_off_without_bot():
    backend = MockBackend(script=[])
    app = ChatApp(backend)  # no bot at all
    async with app.run_test() as pilot:
        await pilot.pause()
        w = app.query_one("#botstate", Static)
        assert str(w.render()) == "bot:off"


# --- reply-to ---


async def test_bot_reply_quotes_invoking_message():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/ping", packet_id=42)
    await asyncio.sleep(0.05)
    assert bot._send.reply_tos == [42]


async def test_reply_command_sends_reply_to_packet():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        pid = backend.inject_message("!a1b2c3d4", "anyone copy?")
        await pilot.pause()
        app.query_one("#input", Input).value = "/reply 1 loud and clear"
        await pilot.press("enter")
        await pilot.pause()
        assert backend.sent == ["loud and clear"]
        assert backend.reply_tos == [pid]
        assert any("↳ BaseStation: anyone copy?" in l for l in app.history)


async def test_reply_by_user_name():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!a1b2c3d4", "first")
        backend.inject_message("!5e6f7a8b", "second")
        pid = backend.inject_message("!a1b2c3d4", "third")
        await pilot.pause()
        app.query_one("#input", Input).value = "/reply BaseStation gotcha"
        await pilot.press("enter")
        await pilot.pause()
        # resolves to BaseStation's most recent message
        assert backend.reply_tos == [pid]


async def test_reply_no_target():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/reply 5 hello"
        await pilot.press("enter")
        await pilot.pause()
        assert backend.sent == []
        assert any("nothing to reply to" in l for l in app.history)


async def test_reply_usage():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/reply"
        await pilot.press("enter")
        await pilot.pause()
        assert any("usage:" in l for l in app.history)


async def test_incoming_reply_renders_quote():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        pid = backend.inject_message("!a1b2c3d4", "original msg")
        await pilot.pause()
        backend.inject_message("!5e6f7a8b", "replying here", reply_id=pid)
        await pilot.pause()
        assert any("↳ BaseStation: original msg" in l for l in app.history)
        assert any("<Hilltop Relay> replying here" in l for l in app.history)


async def test_bot_answer_quotes_command_message():
    backend = MockBackend(script=[])
    bot = BotEngine(
        {"enabled": True, "global_gap_seconds": 0}, reply_delay=(0, 0.001)
    )
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        pid = backend.inject_message("!a1b2c3d4", "/ping")
        await pilot.pause(0.1)
        assert "[bot] pong" in backend.sent
        assert backend.reply_tos == [pid]
        assert any("↳ BaseStation: /ping" in l for l in app.history)


async def test_right_click_arms_reply():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        pid = backend.inject_message("!a1b2c3d4", "click me")
        await pilot.pause()
        line = next(w for w in app.query(ChatLine) if w.packet_id == pid)
        line.on_click(
            Click(line, 0, 0, 0, 0, 3, False, False, False)
        )
        await pilot.pause()
        assert app._reply_target is line
        assert "reply-target" in line.classes
        assert "↳ BaseStation" in str(
            app.query_one("#status", Static).render()
        )
        app.query_one("#input", Input).value = "replying via click"
        await pilot.press("enter")
        await pilot.pause()
        assert backend.sent == ["replying via click"]
        assert backend.reply_tos == [pid]
        assert app._reply_target is None
        assert any("↳ BaseStation: click me" in l for l in app.history)


async def test_left_click_does_not_arm_reply():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        pid = backend.inject_message("!a1b2c3d4", "click me")
        await pilot.pause()
        line = next(w for w in app.query(ChatLine) if w.packet_id == pid)
        line.on_click(Click(line, 0, 0, 0, 0, 1, False, False, False))
        await pilot.pause()
        assert app._reply_target is None


async def test_escape_cancels_reply():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        pid = backend.inject_message("!a1b2c3d4", "click me")
        await pilot.pause()
        line = next(w for w in app.query(ChatLine) if w.packet_id == pid)
        app._start_reply(line)
        await pilot.pause()
        assert app._reply_target is line
        await pilot.press("escape")
        await pilot.pause()
        assert app._reply_target is None
        assert "reply-target" not in line.classes


async def test_second_right_click_toggles_reply_off():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        pid = backend.inject_message("!a1b2c3d4", "click me")
        await pilot.pause()
        line = next(w for w in app.query(ChatLine) if w.packet_id == pid)
        app._start_reply(line)
        await pilot.pause()
        line.on_click(Click(line, 0, 0, 0, 0, 3, False, False, False))
        await pilot.pause()
        assert app._reply_target is None


# --- direct messages ---


async def test_right_click_node_arms_dm():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        line = next(
            w for w in app.query(NodeLine) if w.node_id == "!a1b2c3d4"
        )
        line.on_click(Click(line, 0, 0, 0, 0, 3, False, False, False))
        await pilot.pause()
        assert app._dm_target == "!a1b2c3d4"
        assert "dm-target" in line.classes
        assert "BaseStation" in app.query_one("#input", Input).placeholder
        app.query_one("#input", Input).value = "private hello"
        await pilot.press("enter")
        await pilot.pause()
        assert backend.dests == ["!a1b2c3d4"]
        assert any("you→BaseStation" in l for l in app.history)
        # dm mode stays armed for a conversation
        assert app._dm_target == "!a1b2c3d4"


async def test_dm_mode_persists_and_esc_exits():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._start_dm("!a1b2c3d4")
        await pilot.pause()
        for text in ("one", "two"):
            app.query_one("#input", Input).value = text
            await pilot.press("enter")
            await pilot.pause()
        assert backend.dests == ["!a1b2c3d4", "!a1b2c3d4"]
        await pilot.press("escape")
        await pilot.pause()
        assert app._dm_target is None
        app.query_one("#input", Input).value = "broadcast again"
        await pilot.press("enter")
        await pilot.pause()
        assert backend.dests[-1] is None


async def test_right_click_same_node_exits_dm():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        line = next(
            w for w in app.query(NodeLine) if w.node_id == "!a1b2c3d4"
        )
        app._start_dm("!a1b2c3d4")
        await pilot.pause()
        line.on_click(Click(line, 0, 0, 0, 0, 3, False, False, False))
        await pilot.pause()
        assert app._dm_target is None


async def test_dm_target_survives_node_refresh():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._start_dm("!a1b2c3d4")
        await pilot.pause()
        app.events.put_nowait(NodesEvent(list(MOCK_NODES)))
        await pilot.pause()
        line = next(
            w for w in app.query(NodeLine) if w.node_id == "!a1b2c3d4"
        )
        assert "dm-target" in line.classes


async def test_incoming_dm_rendered():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!a1b2c3d4", "psst", dest="!deadc0de")
        await pilot.pause()
        assert any("<BaseStation→you> psst" in l for l in app.history)


async def test_bot_answers_dm_commands_by_dm():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/ping", dm=True)
    await asyncio.sleep(0.05)
    assert bot._send.dests == ["!abc"]


# --- /help window ---


async def test_help_opens_window_not_sent_to_mesh():
    backend = MockBackend(script=[])
    bot = BotEngine({"enabled": True}, reply_delay=(0, 0.001))
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/help"
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, HelpScreen)
        assert backend.sent == []
        # bot commands and app commands both listed
        texts = [str(w.render()) for w in app.screen.query(ChatLine)]
        assert any("/ping" in t for t in texts)
        assert any("/lastseen" in t for t in texts)
        assert any("/msg" in t for t in texts)


async def test_help_window_lists_custom_triggers():
    backend = MockBackend(script=[])
    bot = BotEngine(
        {"enabled": True, "triggers": [{"match": "weather", "reply": "sunny"}]}
    )
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/help"
        await pilot.press("enter")
        await pilot.pause()
        texts = [str(w.render()) for w in app.screen.query(ChatLine)]
        assert any("/weather" in t for t in texts)


async def test_help_window_dismisses():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/help"
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, HelpScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, HelpScreen)


def test_llm_truncate():
    from meshchat.llm import LLMClient

    client = LLMClient("http://x", "k", "m", "s", "sp", max_chars=30)
    long_text = "word " * 30 + "tail"
    out = client._truncate(long_text)
    assert len(out) <= 30
    assert not out.endswith(" ") and "word" in out
    assert client._truncate("short") == "short"
    assert client._truncate("a\nb\n\nc") == "a b c"


def test_llm_from_config_needs_key(monkeypatch):
    from meshchat.llm import LLMClient

    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert LLMClient.from_config({"provider": "x"}) is None
    assert LLMClient.from_config({}) is None
    client = LLMClient.from_config({"provider": "p", "api_key": "k"})
    assert client is not None
    monkeypatch.setenv("GROQ_API_KEY", "envkey")
    env_client = LLMClient.from_config({"provider": "p"})
    assert env_client is not None


# --- dm tabs ---------------------------------------------------------------


async def _open_dm_tab(app, pilot, node_id="!a1b2c3d4"):
    """Right-click a sidebar node and wait for its DM tab to activate."""
    line = next(w for w in app.query(NodeLine) if w.node_id == node_id)
    line.on_click(Click(line, 0, 0, 0, 0, 3, False, False, False))
    await pilot.pause()
    await pilot.pause()


async def test_right_click_node_opens_dm_tab():
    from textual.widgets import TabbedContent

    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_dm_tab(app, pilot)
        tabbed = app.query_one(TabbedContent)
        assert tabbed.active_pane.id == "dm-a1b2c3d4"
        assert app._dm_peers["dm-a1b2c3d4"] == "!a1b2c3d4"
        app.query_one("#input", Input).value = "hey there"
        await pilot.press("enter")
        await pilot.pause()
        assert backend.dests == ["!a1b2c3d4"]
        # the sent DM lands in the DM pane, not the channel tab
        dm_scroll = app._scrolls["dm-a1b2c3d4"]
        assert any("you→BaseStation" in str(w.render()) for w in dm_scroll.children)


async def test_incoming_dm_opens_tab_with_unread_badge():
    from textual.widgets import TabbedContent

    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!a1b2c3d4", "psst", dest="!deadc0de")
        await pilot.pause()
        tabbed = app.query_one(TabbedContent)
        # pane exists but does not steal focus
        assert "dm-a1b2c3d4" in app._dm_peers
        assert tabbed.active_pane.id == "tab-main"
        assert "dm-a1b2c3d4" in app._unread
        assert tabbed.get_tab("dm-a1b2c3d4").label_text.startswith("•")


async def test_switching_back_to_main_tab_sends_broadcast():
    from textual.widgets import TabbedContent

    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_dm_tab(app, pilot)
        app.query_one(TabbedContent).active = "tab-main"
        await pilot.pause()
        assert app._dm_target is None
        app.query_one("#input", Input).value = "hello channel"
        await pilot.press("enter")
        await pilot.pause()
        assert backend.dests == [None]


async def test_dm_tab_switching_clears_unread():
    from textual.widgets import TabbedContent

    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!a1b2c3d4", "psst", dest="!deadc0de")
        await pilot.pause()
        await _open_dm_tab(app, pilot)
        assert "dm-a1b2c3d4" not in app._unread
        assert (
            app.query_one(TabbedContent)
            .get_tab("dm-a1b2c3d4")
            .label_text
            == "BaseStation"
        )


async def test_channel_message_marks_main_tab_unread_while_in_dm():
    from textual.widgets import TabbedContent

    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_dm_tab(app, pilot)
        backend.inject_message("!33445566", "channel chatter")
        await pilot.pause()
        assert "tab-main" in app._unread
        assert (
            app.query_one(TabbedContent)
            .get_tab("tab-main")
            .label_text.startswith("•")
        )


async def test_ctrl_w_closes_dm_tab():
    from textual.widgets import TabbedContent

    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_dm_tab(app, pilot)
        await pilot.press("ctrl+t")
        await pilot.pause()
        tabbed = app.query_one(TabbedContent)
        assert "dm-a1b2c3d4" not in app._dm_peers
        assert tabbed.active_pane.id == "tab-main"
        assert app._dm_target is None


async def test_multiple_dm_tabs():
    from textual.widgets import TabbedContent

    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_dm_tab(app, pilot, "!a1b2c3d4")
        await _open_dm_tab(app, pilot, "!33445566")
        tabbed = app.query_one(TabbedContent)
        assert tabbed.active_pane.id == "dm-33445566"
        # each conversation keeps its own scroll
        assert set(app._dm_peers) == {"dm-a1b2c3d4", "dm-33445566"}
        app.query_one("#input", Input).value = "hi fe"
        await pilot.press("enter")
        await pilot.pause()
        assert backend.dests == ["!33445566"]


async def test_right_click_on_sender_name_opens_dm_tab():
    from textual.widgets import TabbedContent

    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!a1b2c3d4", "hi there")
        await pilot.pause()
        line = next(
            w
            for w in app.query(ChatLine)
            if w.sender_id == "!a1b2c3d4"
        )
        # "BaseStation" occupies columns 6..17 — click inside it
        line.on_click(Click(line, 8, 0, 0, 0, 3, False, False, False))
        await pilot.pause()
        await pilot.pause()
        assert app._dm_target == "!a1b2c3d4"
        assert (
            app.query_one(TabbedContent).active_pane.id == "dm-a1b2c3d4"
        )
        assert app._reply_target is None


async def test_right_click_off_name_arms_reply_not_dm():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!a1b2c3d4", "hi there")
        await pilot.pause()
        line = next(
            w
            for w in app.query(ChatLine)
            if w.sender_id == "!a1b2c3d4"
        )
        # click past the end of the name — on the message text
        line.on_click(Click(line, 40, 0, 0, 0, 3, False, False, False))
        await pilot.pause()
        assert app._reply_target is line
        assert app._dm_target is None


# --- per-message send status -----------------------------------------------


async def test_own_message_gets_ack_marker():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "hello"
        await pilot.press("enter")
        await pilot.pause()
        line = next(
            w for w in app.query(ChatLine) if w.sender_id == app.my_id
        )
        assert line.status == "✓"
        assert "·✓" in str(line.render())


async def test_dm_send_status_marks_line_in_dm_pane():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_dm_tab(app, pilot)
        app.query_one("#input", Input).value = "hey"
        await pilot.press("enter")
        await pilot.pause()
        dm_scroll = app._scrolls["dm-a1b2c3d4"]
        line = next(
            w for w in dm_scroll.children if w.sender_id == app.my_id
        )
        assert line.status == "✓"


async def test_failed_send_marks_line():
    backend = MockBackend(script=[])
    app = ChatApp(backend)

    async def failing_send(text, dest=None, reply_to=None, channel=None):
        return None

    async with app.run_test() as pilot:
        await pilot.pause()
        backend.send = failing_send
        app.query_one("#input", Input).value = "won't make it"
        await pilot.press("enter")
        await pilot.pause()
        line = next(
            w for w in app.query(ChatLine) if w.sender_id == app.my_id
        )
        assert line.status == "✗"


# --- history replay ---------------------------------------------------------


HIST = (
    "2026-12-11 14:14 <BaseStation> hello channel\n"
    "2026-12-11 14:15 <you→BaseStation> hi back\n"
    "2026-12-11 14:16 <BaseStation→you> psst\n"
    "2026-12-11 14:17 -- bot enabled\n"
)


async def test_history_dms_replay_into_dm_tab(tmp_path):
    hist = tmp_path / "history.log"
    hist.write_text(HIST)
    backend = MockBackend(script=[])
    app = ChatApp(backend, history_path=hist)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.pause()
        # NodesEvent resolved "BaseStation" → DM pane created and filled
        assert "dm-a1b2c3d4" in app._dm_peers
        dm_texts = [
            str(w.render()) for w in app._scrolls["dm-a1b2c3d4"].children
        ]
        assert any("hi back" in t for t in dm_texts)
        assert any("psst" in t for t in dm_texts)
        main_texts = [
            str(w.render()) for w in app._scrolls["tab-main"].children
        ]
        assert any("hello channel" in t for t in main_texts)
        assert not any("psst" in t for t in main_texts)


async def test_history_dm_unresolved_peer_stays_in_main(tmp_path):
    hist = tmp_path / "history.log"
    hist.write_text("2026-12-11 14:15 <Ghost→you> ooo\n")
    backend = MockBackend(script=[])
    app = ChatApp(backend, history_path=hist)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.pause()
        main_texts = [
            str(w.render()) for w in app._scrolls["tab-main"].children
        ]
        assert any("ooo" in t for t in main_texts)
        assert "dm-Ghost" not in app._dm_peers


async def test_right_click_historic_name_opens_dm(tmp_path):
    hist = tmp_path / "history.log"
    hist.write_text(HIST)
    backend = MockBackend(script=[])
    app = ChatApp(backend, history_path=hist)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.pause()
        line = next(
            w
            for w in app.query(ChatLine)
            if w.historic and "hello channel" in str(w.render())
        )
        # "<BaseStation>" starts at column 17 — click inside it
        line.on_click(Click(line, 20, 0, 0, 0, 3, False, False, False))
        await pilot.pause()
        await pilot.pause()
        assert app._dm_target == "!a1b2c3d4"


# --- node info / reachability ------------------------------------------------


async def test_nodeinfo_shows_key_and_route():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/nodeinfo BaseStation"
        await pilot.press("enter")
        await pilot.pause()
        sys_lines = [l for l in app.history if "-- nodeinfo" in l]
        assert any("!a1b2c3d4" in l for l in sys_lines)
        assert any("public_key=bW9ja2tleTEyMzQ1" in l for l in app.history)
        assert any("route=direct" in l for l in app.history)


async def test_nodeinfo_keyless_node_warns():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/nodeinfo PocketNode"
        await pilot.press("enter")
        await pilot.pause()
        assert any("public_key=none" in l for l in app.history)
        assert any("can't receive encrypted DMs" in l for l in app.history)


async def test_nodeinfo_mqtt_node_hints():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/nodeinfo Rover"
        await pilot.press("enter")
        await pilot.pause()
        assert any("heard via mqtt" in l for l in app.history)


async def test_nodeinfo_unknown_node():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/nodeinfo Nobody"
        await pilot.press("enter")
        await pilot.pause()
        assert any("no node info" in l for l in app.history)


async def test_keyless_node_shows_nokey_tag():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        line = next(
            w for w in app.query(NodeLine) if w.node_id == "!9c0d1e2f"
        )
        assert "·nokey" in str(line.render())


async def test_open_dm_to_keyless_node_warns():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_dm_tab(app, pilot, "!9c0d1e2f")
        assert any("no public key" in l for l in app.history)


async def test_open_dm_to_mqtt_node_warns():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_dm_tab(app, pilot, "!33445566")
        assert any("only heard via mqtt" in l for l in app.history)


# --- secondary channels ---


async def test_channels_event_creates_secondary_tab():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert "chan-1" in app._chan_panes.values()
        assert app._chan_indexes["chan-1"] == 1
        assert app._tab_labels["chan-1"] == "#altnet"


async def test_secondary_channel_message_routes_to_tab():
    from textual.widgets import TabbedContent

    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!a1b2c3d4", "alt chatter", channel=1)
        await pilot.pause()
        scroll = app._scrolls["chan-1"]
        assert any("alt chatter" in str(w.render()) for w in scroll.children)
        # doesn't steal focus but marks the tab unread
        assert app.query_one(TabbedContent).active_pane.id == "tab-main"
        assert "chan-1" in app._unread


async def test_send_on_channel_tab_uses_channel_index():
    from textual.widgets import TabbedContent

    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "chan-1"
        await pilot.pause()
        app.query_one("#input", Input).value = "hello altnet"
        await pilot.press("enter")
        await pilot.pause()
        assert backend.channels_sent[-1] == 1
        scroll = app._scrolls["chan-1"]
        assert any("hello altnet" in str(w.render()) for w in scroll.children)


async def test_bot_replies_on_the_channel_it_heard():
    backend = MockBackend(script=[])
    bot = BotEngine({"enabled": True}, reply_delay=(0, 0.001))
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!a1b2c3d4", "/ping", channel=1)
        await pilot.pause(0.1)
        assert backend.channels_sent[-1] == 1
        scroll = app._scrolls["chan-1"]
        assert any("[bot] pong" in str(w.render()) for w in scroll.children)


async def test_ctrl_t_closes_channel_tab():
    from textual.widgets import TabbedContent

    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "chan-1"
        await pilot.pause()
        await pilot.press("ctrl+t")
        await pilot.pause()
        assert "chan-1" not in app._chan_panes.values()
        assert app.query_one(TabbedContent).active_pane.id == "tab-main"


async def test_esc_from_channel_tab_returns_to_main():
    from textual.widgets import TabbedContent

    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one(TabbedContent).active = "chan-1"
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert app.query_one(TabbedContent).active_pane.id == "tab-main"
