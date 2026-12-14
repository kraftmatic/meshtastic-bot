import asyncio
import re
import time

import pytest
from textual.widgets import Input

from meshchat.app import ChatApp
from meshchat.bot import BotEngine
from meshchat.events import NodeSnapshot
from meshchat.mock_backend import MOCK_NODES, MockBackend


class FakeSend:
    def __init__(self):
        self.sent = []
        self.dests = []

    async def __call__(self, text, dest=None):
        self.sent.append(text)
        self.dests.append(dest)


class FakeLLM:
    def __init__(self, reply_text="llm reply here", spark_text="llm spark"):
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


def make_bot(cfg=None, llm=None):
    bot = BotEngine(cfg, reply_delay=(0, 0.001), llm=llm)
    bot.my_id = "!me"
    bot.wire(FakeSend())
    return bot


async def test_keyword_trigger_replies_tagged():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "ping")
    await asyncio.sleep(0.05)
    assert bot._send.sent == ["[bot] pong"]


async def test_trigger_with_punctuation():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "ping!")
    await asyncio.sleep(0.05)
    assert bot._send.sent == ["[bot] pong"]


async def test_substring_does_not_trigger():
    bot = make_bot({"enabled": True, "reply_chance": 0})
    bot.observe("!abc", "I'm testing the radio")
    await asyncio.sleep(0.05)
    assert bot._send.sent == []


async def test_disabled_bot_is_silent():
    bot = make_bot({"enabled": False})
    bot.observe("!abc", "ping")
    await asyncio.sleep(0.05)
    assert bot._send.sent == []


async def test_ignores_own_messages():
    bot = make_bot({"enabled": True})
    bot.observe("!me", "ping")
    await asyncio.sleep(0.05)
    assert bot._send.sent == []


async def test_per_node_cooldown():
    bot = make_bot({"enabled": True, "cooldown_seconds": 60, "global_gap_seconds": 0})
    bot.observe("!abc", "ping")
    bot.observe("!abc", "ping")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 1
    # a different node is not cooldown-blocked
    bot.observe("!other", "ping")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 2


async def test_global_gap_limits_all_replies():
    bot = make_bot({"enabled": True, "global_gap_seconds": 60, "cooldown_seconds": 0})
    bot.observe("!a", "ping")
    bot.observe("!b", "ping")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 1


async def test_ambient_reply_chance():
    bot = make_bot({"enabled": True, "reply_chance": 1.0, "global_gap_seconds": 0})
    bot.observe("!abc", "unrelated chatter")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 1
    assert bot._send.sent[0].startswith("[bot] ")


async def test_no_ambient_when_chance_zero():
    bot = make_bot({"enabled": True, "reply_chance": 0})
    bot.observe("!abc", "unrelated chatter")
    await asyncio.sleep(0.05)
    assert bot._send.sent == []


async def test_directed_message_always_replies():
    # reply_chance 0 silences ambient chat, but "bot" addresses it directly
    bot = make_bot({"enabled": True, "reply_chance": 0, "global_gap_seconds": 0})
    bot.observe("!abc", "bot what's life like?")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 1
    assert bot._send.sent[0].startswith("[bot]")


async def test_directed_uses_shorter_cooldown():
    bot = make_bot({
        "enabled": True, "reply_chance": 0, "global_gap_seconds": 0,
        "cooldown_seconds": 60, "directed_cooldown_seconds": 20,
    })
    bot.observe("!abc", "bot hi")
    bot.observe("!abc", "bot you there?")  # inside 20s directed cooldown
    bot.observe("!abc", "unrelated chat")  # not addressed, chance 0 anyway
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 1


async def test_directed_uses_llm_when_ai_on():
    llm = FakeLLM()
    bot = make_bot({"enabled": True, "reply_chance": 0, "global_gap_seconds": 0}, llm=llm)
    bot.set_ai_enabled(True)
    bot.observe("!abc", "bot what's life like?")
    await asyncio.sleep(0.05)
    assert bot._send.sent == ["[bot] llm reply here"]
    assert llm.calls[0][0] == "reply"


async def test_undirected_respects_reply_chance_zero():
    bot = make_bot({"enabled": True, "reply_chance": 0, "global_gap_seconds": 0})
    bot.observe("!abc", "just some chatter")
    await asyncio.sleep(0.05)
    assert bot._send.sent == []


async def test_periodic_sends_quiet_notices():
    bot = make_bot({"enabled": True, "interval_seconds": 0.01, "jitter_seconds": 0})
    await bot.start()
    await asyncio.sleep(0.06)
    await bot.stop()
    assert len(bot._send.sent) >= 2
    assert all("say 'bot' to start the chatbot" in m for m in bot._send.sent)
    assert all(m.startswith("[bot] ") for m in bot._send.sent)


async def test_quiet_notice_reports_verbose_span_since_traffic():
    import time

    bot = make_bot({"enabled": True, "interval_seconds": 3600, "jitter_seconds": 0})
    bot._last_traffic = time.time() - (1 * 86400 + 2 * 3600 + 5 * 60)
    await bot.start()
    await asyncio.sleep(0.05)
    await bot.stop()
    assert "quiet for 1 day, 2 hours, and 5 minutes" in bot._send.sent[0]


async def test_incoming_traffic_resets_quiet_timer():
    import time

    bot = make_bot({"enabled": False})  # disabled still tracks traffic
    bot._last_traffic = 0
    bot.observe("!abc", "hi")
    assert time.time() - bot._last_traffic < 5


def test_traffic_timestamp_persists_across_instances(tmp_path):
    import time

    state = tmp_path / "bot_state.json"
    b1 = BotEngine({"enabled": False}, state_path=state)
    b1.wire(FakeSend())
    b1._last_traffic = 0  # pretend no traffic for hours
    b1.observe("!abc", "hi")
    saved = b1._last_traffic
    assert state.exists()
    b2 = BotEngine({"enabled": False}, state_path=state)
    assert abs(b2._last_traffic - saved) < 0.01
    assert time.time() - saved < 5


async def test_enable_at_runtime_starts_periodic():
    bot = make_bot({"enabled": False, "interval_seconds": 0.01, "jitter_seconds": 0})
    await bot.start()
    await asyncio.sleep(0.04)
    assert bot._send.sent == []
    bot.set_enabled(True)
    await asyncio.sleep(0.04)
    assert bot._send.sent
    bot.set_enabled(False)
    sent_at_off = len(bot._send.sent)
    await asyncio.sleep(0.04)
    assert len(bot._send.sent) == sent_at_off
    await bot.stop()


async def test_custom_trigger_from_config():
    bot = make_bot(
        {"enabled": True, "triggers": [{"match": "weather?", "reply": "sunny"}]}
    )
    bot.observe("!abc", "how's the weather?")
    await asyncio.sleep(0.05)
    assert bot._send.sent == ["[bot] sunny"]


# --- dynamic responders ---


async def test_dynamic_time_reply():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "what time is it?")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 1
    assert re.search(r"it's \d{2}:\d{2}", bot._send.sent[0])


async def test_dynamic_nodes_reply():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "who is online", nodes=list(MOCK_NODES))
    await asyncio.sleep(0.05)
    assert "4 nodes" in bot._send.sent[0]
    assert "BaseStation" in bot._send.sent[0]


async def test_dynamic_last_heard_reply():
    bot = make_bot({"enabled": True})
    nodes = [
        NodeSnapshot("!a", "Alpha", "A", last_heard=time.time() - 600),
        NodeSnapshot("!b", "Bravo", "B", last_heard=time.time()),
    ]
    bot.observe("!abc", "last heard?", nodes=nodes)
    await asyncio.sleep(0.05)
    assert "Bravo" in bot._send.sent[0]


async def test_dynamic_help_reply():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "help")
    await asyncio.sleep(0.05)
    assert "ping" in bot._send.sent[0]


async def test_ambient_reply_uses_sender_name():
    nodes = [NodeSnapshot("!abc", "Friendly Node", "FN", last_heard=0)]
    bot = make_bot({"enabled": True, "reply_chance": 1.0, "global_gap_seconds": 0})
    # seed canned replies deterministic enough: any {name} reply resolves
    bot.observe("!abc", "random thoughts", nodes=nodes)
    await asyncio.sleep(0.05)
    sent = bot._send.sent[0]
    if "{name}" in sent:
        pytest.fail("unresolved {name} template")
    # if the chosen canned reply had a {name} slot, it shows the node name
    assert isinstance(sent, str) and sent


# --- /help direct message ---


async def test_help_gets_dm_not_broadcast():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "/help")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 1
    assert bot._send.dests == ["!abc"]
    assert "ping" in bot._send.sent[0]


async def test_bare_help_also_dms():
    bot = make_bot({"enabled": True})
    bot.observe("!abc", "help")
    await asyncio.sleep(0.05)
    assert bot._send.dests == ["!abc"]


async def test_help_in_sentence_is_not_a_dm():
    bot = make_bot({"enabled": True, "global_gap_seconds": 0})
    bot.observe("!abc", "can anyone help me with this")
    await asyncio.sleep(0.05)
    # dynamic "help" trigger fires, but as a broadcast (dest=None)
    assert bot._send.dests == [None]


async def test_help_respects_cooldown():
    bot = make_bot({"enabled": True, "cooldown_seconds": 60, "global_gap_seconds": 0})
    bot.observe("!abc", "/help")
    bot.observe("!abc", "/help")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 1


async def test_help_disabled_is_silent():
    bot = make_bot({"enabled": False})
    bot.observe("!abc", "/help")
    await asyncio.sleep(0.05)
    assert bot._send.sent == []


# --- app-level integration ---


async def test_slash_bot_command_not_sent_to_mesh():
    backend = MockBackend(script=[])
    bot = BotEngine({"enabled": False}, reply_delay=(0, 0.001))
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/bot on"
        await pilot.press("enter")
        await pilot.pause()
        # the command itself is not sent; the immediate periodic send is bot-tagged
        assert "/bot on" not in backend.sent
        assert all(m.startswith("[bot]") for m in backend.sent)
        assert bot.enabled
        assert any("bot enabled" in line for line in app.history)


async def test_bot_reply_flows_through_backend():
    backend = MockBackend(script=[])
    bot = BotEngine({"enabled": True, "global_gap_seconds": 0}, reply_delay=(0, 0.001))
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!a1b2c3d4", "ping")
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


async def test_unknown_slash_command():
    backend = MockBackend(script=[])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "/bogus"
        await pilot.press("enter")
        await pilot.pause()
        assert any("unknown command" in line for line in app.history)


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
    bot = BotEngine({"enabled": True, "global_gap_seconds": 0}, reply_delay=(0, 0.001))
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!a1b2c3d4", "/help")
        await pilot.pause(0.1)
        assert backend.dests[-1] == "!a1b2c3d4"  # last send is the DM (periodic fires first)
        assert any("you→BaseStation" in line for line in app.history)


# --- ai (llm) mode ---


async def test_ai_ambient_reply_uses_llm():
    llm = FakeLLM()
    bot = make_bot({"enabled": True, "reply_chance": 1.0, "global_gap_seconds": 0}, llm=llm)
    bot.set_ai_enabled(True)
    bot.observe("!abc", "unrelated chatter")
    await asyncio.sleep(0.05)
    assert llm.calls == [("reply", "unrelated chatter")]
    assert bot._send.sent == ["[bot] llm reply here"]


async def test_ai_off_uses_canned_ambient():
    llm = FakeLLM()
    bot = make_bot({"enabled": True, "reply_chance": 1.0, "global_gap_seconds": 0}, llm=llm)
    # ai_enabled left False
    bot.observe("!abc", "unrelated chatter")
    await asyncio.sleep(0.05)
    assert llm.calls == []
    assert bot._send.sent  # canned reply, not llm text
    assert "llm reply here" not in bot._send.sent[0]


async def test_ai_on_suppresses_quiet_notices():
    llm = FakeLLM()
    bot = make_bot({"enabled": True, "interval_seconds": 0.01, "jitter_seconds": 0}, llm=llm)
    bot.set_ai_enabled(True)  # fresh — not yet idle
    await bot.start()
    await asyncio.sleep(0.05)
    await bot.stop()
    assert bot._send.sent == []
    assert llm.calls == []


async def test_ai_idle_disables_and_announces():
    llm = FakeLLM()
    bot = make_bot(
        {
            "enabled": True,
            "interval_seconds": 0.02,
            "jitter_seconds": 0,
            "ai_idle_seconds": 0.03,
        },
        llm=llm,
    )
    bot.set_ai_enabled(True)
    await bot.start()
    await asyncio.sleep(0.2)
    await bot.stop()
    assert not bot.ai_enabled
    assert any("idled out" in m for m in bot._send.sent)
    # quiet notices resume after auto-disable
    assert any("say 'bot' to start the chatbot" in m for m in bot._send.sent)


async def test_llm_failure_falls_back_to_canned():
    llm = FakeLLM(reply_text=None)
    llm.last_error = "boom"
    notes = []
    bot = make_bot({"enabled": True, "reply_chance": 1.0, "global_gap_seconds": 0}, llm=llm)
    bot._notify = notes.append
    bot.set_ai_enabled(True)
    bot.observe("!abc", "unrelated chatter")
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 1
    assert bot._send.sent[0] != "None"
    assert any("llm failed" in n for n in notes)


async def test_empty_llm_reply_falls_back_to_canned():
    llm = FakeLLM(reply_text="")
    bot = make_bot({"enabled": True, "reply_chance": 1.0, "global_gap_seconds": 0}, llm=llm)
    bot.set_ai_enabled(True)
    bot.observe("!abc", "unrelated chatter")
    await asyncio.sleep(0.05)
    # bare "[bot]" must never go out — empty llm output falls back to canned
    assert len(bot._send.sent) == 1
    assert len(bot._send.sent[0]) > len("[bot] ")


async def test_ctrl_g_toggles_ai():
    backend = MockBackend(script=[])
    bot = BotEngine({"enabled": True}, llm=FakeLLM())
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("ctrl+g")
        await pilot.pause()
        assert bot.ai_enabled
        assert any("ai enabled" in l for l in app.history)


async def test_ctrl_g_without_llm():
    backend = MockBackend(script=[])
    bot = BotEngine({"enabled": True})  # no llm configured
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("ctrl+g")
        await pilot.pause()
        assert not bot.ai_enabled
        assert any("no ai configured" in l for l in app.history)


async def test_triggers_stay_static_in_ai_mode():
    llm = FakeLLM()
    bot = make_bot({"enabled": True, "global_gap_seconds": 0}, llm=llm)
    bot.set_ai_enabled(True)
    bot.observe("!abc", "ping")
    await asyncio.sleep(0.05)
    assert llm.calls == []
    assert bot._send.sent == ["[bot] pong"]


async def test_enable_sends_immediately():
    bot = make_bot({"enabled": False, "interval_seconds": 3600, "jitter_seconds": 0})
    await bot.start()
    bot.set_enabled(True)
    await asyncio.sleep(0.05)
    assert len(bot._send.sent) == 1
    assert bot._send.sent[0].startswith("[bot] channel quiet for")
    await bot.stop()


async def test_enable_with_ai_on_sends_nothing_initially():
    llm = FakeLLM()
    bot = make_bot({"enabled": False, "interval_seconds": 3600, "jitter_seconds": 0}, llm=llm)
    bot.set_ai_enabled(True)
    await bot.start()
    bot.set_enabled(True)
    await asyncio.sleep(0.05)
    assert llm.calls == []
    assert bot._send.sent == []
    await bot.stop()


async def test_directed_address_enables_ai():
    llm = FakeLLM()
    notes = []
    bot = make_bot({"enabled": True, "reply_chance": 0, "global_gap_seconds": 0}, llm=llm)
    bot._notify = notes.append
    bot.observe("!abc", "bot how are you?")
    await asyncio.sleep(0.05)
    assert bot.ai_enabled
    assert any("ai enabled" in n for n in notes)
    assert ("reply", "bot how are you?") in llm.calls


async def test_directed_without_llm_still_replies():
    bot = make_bot({"enabled": True, "reply_chance": 0, "global_gap_seconds": 0})
    bot.observe("!abc", "bot how are you?")
    await asyncio.sleep(0.05)
    assert not bot.ai_enabled  # no llm configured
    assert len(bot._send.sent) == 1  # canned reply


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
