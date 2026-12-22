import asyncio
import time

import pytest
from textual.widgets import Input, Static

from meshchat.app import ChatApp, NodePanel
from meshchat.bot import BotEngine
from meshchat.events import MessageEvent, NodesEvent, NodeSnapshot
from meshchat.history import (
    MAX_FILE_LINES,
    HistoryLogger,
    load_history,
)
from meshchat.mock_backend import MOCK_NODES, MockBackend


@pytest.fixture
def backend():
    return MockBackend(script=[])


@pytest.fixture
def app(backend):
    return ChatApp(backend)


async def test_startup_loads_nodes(app):
    async with app.run_test() as pilot:
        await pilot.pause()
        assert len(app.nodes) == len(MOCK_NODES)
        panel = app.query_one("#sidebar", NodePanel)
        assert any("BaseStation" in line for line in panel.lines)


async def test_nodes_sorted_newest_first(app):
    now = time.time()
    nodes = [
        NodeSnapshot("!old", "Oldest", "OLD", last_heard=now - 3600),
        NodeSnapshot("!new", "Newest", "NEW", last_heard=now),
        NodeSnapshot("!mid", "Middle", "MID", last_heard=now - 60),
    ]
    async with app.run_test() as pilot:
        await pilot.pause()
        app.events.put_nowait(NodesEvent(nodes))
        await pilot.pause()
        lines = app.query_one("#sidebar", NodePanel).lines
        assert "Newest" in lines[1]
        assert "Middle" in lines[2]
        assert "Oldest" in lines[3]


async def test_node_route_tags(app):
    now = time.time()
    nodes = [
        NodeSnapshot("!d", "Direct", "DIR", last_heard=now, hops_away=0),
        NodeSnapshot("!r", "Relayed", "REL", last_heard=now, hops_away=3),
        NodeSnapshot("!m", "Mqtt", "MQT", last_heard=now, via_mqtt=True),
        NodeSnapshot("!u", "Unknown", "UNK", last_heard=now,
                     public_key="a2V5"),
        NodeSnapshot("!k", "Keyless", "KEY", last_heard=now),
    ]
    async with app.run_test() as pilot:
        await pilot.pause()
        app.events.put_nowait(NodesEvent(nodes))
        await pilot.pause()
        lines = app.query_one("#sidebar", NodePanel).lines
        assert any("Direct" in l and "·direct" in l for l in lines)
        assert any("Relayed" in l and "·3h" in l for l in lines)
        assert any("Mqtt" in l and "·mqtt" in l for l in lines)
        assert any("Unknown" in l and "·" not in l for l in lines)
        assert any("Keyless" in l and "·nokey" in l for l in lines)


async def test_send_message(app, backend):
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "hello mesh"
        await pilot.press("enter")
        await pilot.pause()
        assert backend.sent == ["hello mesh"]
        assert any("<you> hello mesh" in line for line in app.history)
        assert app.query_one("#input", Input).value == ""


async def test_send_ack_status(app):
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#input", Input).value = "ping"
        await pilot.press("enter")
        await pilot.pause()
        status = app.query_one("#status", Static)
        assert "ack" in str(status.render())


async def test_incoming_message_uses_node_name(app, backend):
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!a1b2c3d4", "hi there")
        await pilot.pause()
        assert any("<BaseStation> hi there" in line for line in app.history)


async def test_incoming_message_unknown_sender(app, backend):
    async with app.run_test() as pilot:
        await pilot.pause()
        backend.inject_message("!ffffffff", "who dis")
        await pilot.pause()
        assert any("<!ffffffff> who dis" in line for line in app.history)


async def test_scripted_messages_arrive():
    backend = MockBackend(script=[(0.05, "!5e6f7a8b", "scripted hello")])
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        assert any("<Hilltop Relay> scripted hello" in line for line in app.history)


async def test_empty_message_not_sent(app, backend):
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert backend.sent == []


async def _drain(events, n):
    for _ in range(n):
        await asyncio.wait_for(events.get(), 1)


async def test_mock_heard_packet_bumps_last_heard():
    backend = MockBackend(script=[])
    events = asyncio.Queue()
    await backend.start(events)
    await _drain(events, 4)  # Ready, Channels, Nodes, Status

    node = next(n for n in backend._nodes if n.node_id == "!a1b2c3d4")
    node.last_heard = 0
    backend.inject_message("!a1b2c3d4", "hi")

    ev = await asyncio.wait_for(events.get(), 1)
    assert isinstance(ev, NodesEvent)
    assert next(n for n in ev.nodes if n.node_id == "!a1b2c3d4").last_heard > 0
    assert isinstance(await asyncio.wait_for(events.get(), 1), MessageEvent)
    await backend.stop()


async def test_mock_periodic_node_refresh():
    backend = MockBackend(script=[], refresh_interval=0.02)
    events = asyncio.Queue()
    await backend.start(events)
    await _drain(events, 4)

    for _ in range(2):
        while True:
            ev = await asyncio.wait_for(events.get(), 1)
            if isinstance(ev, NodesEvent):
                break
    await backend.stop()


# --- history ---


def test_history_logger_roundtrip(tmp_path):
    path = tmp_path / "history.log"
    logger = HistoryLogger(path)
    logger.write("2026-12-11 14:00 <Node> hello")
    logger.write("2026-12-11 14:01 -- system line")
    logger.close()
    assert load_history(path, 200) == [
        "2026-12-11 14:00 <Node> hello",
        "2026-12-11 14:01 -- system line",
    ]


def test_history_load_respects_max_lines(tmp_path):
    path = tmp_path / "h.log"
    path.write_text("\n".join(f"line{i}" for i in range(10)))
    assert load_history(path, 3) == ["line7", "line8", "line9"]


def test_history_trim(tmp_path):
    path = tmp_path / "h.log"
    path.write_text("\n".join(f"l{i}" for i in range(MAX_FILE_LINES + 10)))
    logger = HistoryLogger(path)
    logger.close()
    lines = path.read_text().splitlines()
    assert len(lines) == 500
    assert lines[-1] == f"l{MAX_FILE_LINES + 9}"


async def test_history_replays_into_new_session(tmp_path):
    log_file = tmp_path / "chat.log"
    app1 = ChatApp(MockBackend(script=[]), history_path=log_file)
    async with app1.run_test() as pilot:
        await pilot.pause()
        app1.query_one("#input", Input).value = "first session msg"
        await pilot.press("enter")
        await pilot.pause()

    app2 = ChatApp(MockBackend(script=[]), history_path=log_file)
    async with app2.run_test() as pilot:
        await pilot.pause()
        assert any("first session msg" in l for l in app2.history)
        assert any("<you>" in l for l in app2.history)


async def test_history_disabled_by_default(backend):
    app = ChatApp(backend)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app._history_logger is None


async def test_ctrl_b_toggles_bot():
    backend = MockBackend(script=[])
    bot = BotEngine({"enabled": False})
    app = ChatApp(backend, bot=bot)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("ctrl+b")
        await pilot.pause()
        assert bot.enabled
        assert any("bot enabled" in l for l in app.history)
        await pilot.press("ctrl+b")
        await pilot.pause()
        assert not bot.enabled
