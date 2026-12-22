import asyncio
from types import SimpleNamespace

import pytest

from meshchat.events import (
    MessageEvent,
    NodesEvent,
    ReadyEvent,
    StatusEvent,
)
from meshchat.real_backend import RealBackend


class FakeThread:
    def __init__(self):
        self._alive = True

    def is_alive(self):
        return self._alive

    def kill(self):
        self._alive = False


class FakeIface:
    def __init__(self):
        self._rxThread = FakeThread()
        self.myInfo = SimpleNamespace(my_node_num=0x1234ABCD)
        self.nodes = {
            "!aaaa1111": {
                "user": {
                    "id": "!aaaa1111",
                    "longName": "Node A",
                    "shortName": "NA",
                },
                "lastHeard": 0,
                "hopsAway": 2,
            },
            "!bbbb2222": {
                "user": {
                    "id": "!bbbb2222",
                    "longName": "Node B",
                    "shortName": "NB",
                },
                "lastHeard": 0,
                "hopsAway": 0,
                "viaMqtt": True,
            },
        }
        self.sent = []
        self.closed = False

    def sendText(self, text, **kwargs):
        self.sent.append((text, kwargs))
        return SimpleNamespace(id=len(self.sent))

    def close(self):
        self.closed = True
        self._rxThread.kill()


def make_backend(ifaces, refresh_interval=30.0):
    items = iter(ifaces)

    def factory():
        item = next(items)
        if isinstance(item, Exception):
            raise item
        return item

    return RealBackend(
        "fake",
        check_interval=0.02,
        retry_delay=0.02,
        refresh_interval=refresh_interval,
        iface_factory=factory,
    )


async def next_event(events, kind=None, timeout=2.0):
    while True:
        ev = await asyncio.wait_for(events.get(), timeout)
        if kind is None or isinstance(ev, kind):
            return ev


async def next_status(events, timeout=2.0):
    return await next_event(events, StatusEvent, timeout)


async def test_connects_and_sends():
    iface = FakeIface()
    backend = make_backend([iface])
    events = asyncio.Queue()
    await backend.start(events)

    ready = await next_event(events, ReadyEvent)
    assert ready.my_id == "!1234abcd"
    nodes = await next_event(events, NodesEvent)
    assert nodes.nodes[0].long_name == "Node A"
    assert nodes.nodes[0].hops_away == 2
    assert nodes.nodes[1].via_mqtt
    status = await next_status(events)
    assert "connected" in status.text

    await backend.send("hello")
    await asyncio.sleep(0.05)
    assert iface.sent[0][0] == "hello"
    await backend.stop()
    assert iface.closed


async def test_reconnects_after_drop():
    first, second = FakeIface(), FakeIface()
    backend = make_backend([first, second])
    events = asyncio.Queue()
    await backend.start(events)
    assert "connected" in (await next_status(events)).text

    first._rxThread.kill()

    assert "disconnected" in (await next_status(events)).text
    assert "reconnecting" in (await next_status(events)).text
    ev = await next_status(events)
    while "connected to" not in ev.text:
        ev = await next_status(events)
    assert first.closed

    await backend.send("on new conn")
    await asyncio.sleep(0.05)
    assert second.sent[0][0] == "on new conn"
    await backend.stop()


async def test_send_passes_reply_id():
    iface = FakeIface()
    backend = make_backend([iface])
    events = asyncio.Queue()
    await backend.start(events)
    await next_status(events)

    await backend.send("re hi", reply_to=77)
    await asyncio.sleep(0.05)
    assert iface.sent[0][0] == "re hi"
    assert iface.sent[0][1]["replyId"] == 77
    await backend.stop()


async def test_incoming_packet_carries_reply_ids():
    iface = FakeIface()
    backend = make_backend([iface])
    events = asyncio.Queue()
    await backend.start(events)
    await next_status(events)

    backend._on_packet(
        {
            "id": 42,
            "decoded": {
                "portnum": "TEXT_MESSAGE_APP",
                "text": "re hi",
                "replyId": 7,
            },
            "fromId": "!a1b2c3d4",
            "channel": 0,
        },
        None,
    )
    msg = await next_event(events, MessageEvent)
    assert msg.packet_id == 42 and msg.reply_id == 7
    await backend.stop()


async def test_retries_when_connect_fails():
    backend = make_backend([OSError("boom"), FakeIface()])
    events = asyncio.Queue()
    await backend.start(events)

    assert "boom" in (await next_status(events)).text
    ev = await next_status(events)
    while "connected to" not in ev.text:
        ev = await next_status(events)
    await backend.stop()


async def test_send_while_down_does_not_raise():
    def failing():
        raise OSError("unreachable")

    backend = RealBackend(
        "fake", check_interval=0.02, retry_delay=0.02, iface_factory=failing
    )
    events = asyncio.Queue()
    await backend.start(events)
    await backend.send("lost")
    status = await next_status(events)
    assert "not connected" in status.text
    await backend.stop()


async def test_packet_routing():
    iface = FakeIface()
    backend = make_backend([iface])
    events = asyncio.Queue()
    await backend.start(events)
    await next_status(events)  # connected

    backend._on_packet(
        {
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": "hi"},
            "fromId": "!a1b2c3d4",
            "channel": 0,
        },
        None,
    )
    msg = await next_event(events, MessageEvent)
    assert msg.sender_id == "!a1b2c3d4" and msg.text == "hi"

    # wrong channel is ignored
    backend._on_packet(
        {
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": "other ch"},
            "fromId": "!a1b2c3d4",
            "channel": 3,
        },
        None,
    )
    await backend.send("ping")
    await asyncio.sleep(0.05)
    backend._on_packet(
        {
            "decoded": {
                "portnum": "ROUTING_APP",
                "requestId": 1,
                "routing": {"errorReason": "NONE"},
            }
        },
        None,
    )
    assert (await next_status(events)).text == "ack"
    with pytest.raises(asyncio.TimeoutError):
        await next_event(events, MessageEvent, timeout=0.2)
    await backend.stop()


async def test_any_packet_refreshes_nodes():
    iface = FakeIface()
    backend = make_backend([iface])
    events = asyncio.Queue()
    await backend.start(events)
    await next_event(events, NodesEvent)  # initial snapshot

    backend._on_packet(
        {"decoded": {"portnum": "TELEMETRY_APP"}, "fromId": "!aaaa1111"},
        None,
    )
    nodes = await next_event(events, NodesEvent)
    assert nodes.nodes[0].long_name == "Node A"
    await backend.stop()


async def test_periodic_node_refresh():
    backend = make_backend([FakeIface()], refresh_interval=0.02)
    events = asyncio.Queue()
    await backend.start(events)
    await next_event(events, NodesEvent)  # initial snapshot

    # refresh task should keep emitting NodesEvents without any packets
    await next_event(events, NodesEvent)
    await next_event(events, NodesEvent)
    await backend.stop()


async def test_channels_event_enumerates_slots():
    from meshchat.events import ChannelsEvent

    iface = FakeIface()
    iface.localNode = SimpleNamespace(
        channels=[
            SimpleNamespace(role=1, settings=SimpleNamespace(name="")),
            SimpleNamespace(role=2, settings=SimpleNamespace(name="altnet")),
            SimpleNamespace(role=0, settings=SimpleNamespace(name="")),
            SimpleNamespace(role=2, settings=SimpleNamespace(name="")),
        ]
    )
    backend = make_backend([iface])
    events = asyncio.Queue()
    await backend.start(events)

    ev = await next_event(events, ChannelsEvent)
    assert [(c.index, c.name, c.primary) for c in ev.channels] == [
        (0, "ch0", True),
        (1, "altnet", False),
        (3, "ch3", False),
    ]  # slot 2 (DISABLED) skipped
    await backend.stop()


async def test_send_passes_channel_index():
    iface = FakeIface()
    backend = make_backend([iface])
    events = asyncio.Queue()
    await backend.start(events)
    await next_status(events)

    await backend.send("alt msg", channel=1)
    await asyncio.sleep(0.05)
    assert iface.sent[0][1]["channelIndex"] == 1
    await backend.stop()


async def test_secondary_channel_packet_not_dropped():
    iface = FakeIface()
    backend = make_backend([iface])
    events = asyncio.Queue()
    await backend.start(events)
    await next_status(events)

    backend._on_packet(
        {
            "id": 9,
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": "alt hi"},
            "fromId": "!a1b2c3d4",
            "channel": 1,
        },
        None,
    )
    msg = await next_event(events, MessageEvent)
    assert msg.text == "alt hi" and msg.channel == 1
    await backend.stop()
