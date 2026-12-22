"""Mock backend: simulates a mesh so the UI can be developed and tested
without a live radio."""

from __future__ import annotations

import asyncio
import dataclasses
import random
import time

from .events import (
    ChannelInfo,
    ChannelsEvent,
    Event,
    MessageEvent,
    NodesEvent,
    NodeSnapshot,
    ReadyEvent,
    StatusEvent,
)

MY_ID = "!deadc0de"
MY_NAME = "MockMe"

MOCK_NODES = [
    NodeSnapshot("!a1b2c3d4", "BaseStation", "BASE", hops_away=0,
                 public_key="bW9ja2tleTEyMzQ1"),
    NodeSnapshot("!5e6f7a8b", "Hilltop Relay", "HILL", hops_away=1,
                 public_key="bW9ja2tleTU2Nzg5"),
    NodeSnapshot("!9c0d1e2f", "PocketNode", "POCK", hops_away=2),
    NodeSnapshot("!33445566", "Rover", "ROVR", via_mqtt=True,
                 public_key="bW9ja2tleWJjZGVm"),
]

DEFAULT_SCRIPT: list[tuple[float, str, str]] = [
    (1.5, "!a1b2c3d4", "anyone copy?"),
    (3.0, "!5e6f7a8b", "loud and clear from the ridge"),
    (4.5, "!9c0d1e2f", "battery at 78%, solar keeping up"),
    (7.0, "!33445566", "moving to checkpoint 3"),
    (9.0, "!a1b2c3d4", "/ping"),
    (11.0, "!5e6f7a8b", "/lastseen"),
]

CANNED_REPLIES = [
    "roger that",
    "copy",
    "ack",
    "getting you 5 by 5",
    "relay heard you too",
]


class MockBackend:
    """Pushes a scripted set of events; replies to sends with an ack and,
    optionally, a canned response from a random node."""

    def __init__(
        self,
        script: list[tuple[float, str, str]] | None = None,
        *,
        replies: bool = False,
        refresh_interval: float = 30.0,
    ) -> None:
        self._script = DEFAULT_SCRIPT if script is None else script
        self._replies = replies
        self._refresh_interval = refresh_interval
        self._nodes = [dataclasses.replace(n) for n in MOCK_NODES]
        self._events: asyncio.Queue[Event] | None = None
        self._tasks: list[asyncio.Task] = []
        self._next_packet_id = 1
        self.sent: list[str] = []
        self.dests: list[str | None] = []
        self.reply_tos: list[int | None] = []
        self.channels_sent: list[int | None] = []

    async def start(self, events: asyncio.Queue[Event]) -> None:
        self._events = events
        await events.put(ReadyEvent(MY_ID, MY_NAME))
        await events.put(
            ChannelsEvent(
                [
                    ChannelInfo(0, "longfast", primary=True),
                    ChannelInfo(1, "altnet"),
                ]
            )
        )
        await events.put(NodesEvent(list(self._nodes)))
        await events.put(StatusEvent("connected (mock)"))
        self._tasks.append(asyncio.create_task(self._run_script()))
        self._tasks.append(asyncio.create_task(self._refresh_loop()))

    async def send(
        self,
        text: str,
        dest: str | None = None,
        reply_to: int | None = None,
        channel: int | None = None,
    ) -> int | None:
        assert self._events is not None
        self.sent.append(text)
        self.dests.append(dest)
        self.reply_tos.append(reply_to)
        self.channels_sent.append(channel)
        packet_id = self._alloc_id()
        kind = f"dm {dest}" if dest else "ack"
        await self._events.put(StatusEvent(f"{kind} [{len(text)} chars]"))
        if self._replies and random.random() < 0.6:
            self._tasks.append(asyncio.create_task(self._reply()))
        return packet_id

    def _alloc_id(self) -> int:
        packet_id = self._next_packet_id
        self._next_packet_id += 1
        return packet_id

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()

    def inject_message(
        self,
        sender_id: str,
        text: str,
        packet_id: int | None = None,
        reply_id: int | None = None,
        dest: str | None = None,
        channel: int = 0,
    ) -> int:
        """Push an incoming message; safe to call from tests.
        Returns the packet id assigned to the injected message."""
        assert self._events is not None
        self._heard(sender_id)
        if packet_id is None:
            packet_id = self._alloc_id()
        self._events.put_nowait(
            MessageEvent(
                sender_id=sender_id,
                text=text,
                timestamp=time.time(),
                packet_id=packet_id,
                reply_id=reply_id,
                dest=dest,
                channel=channel,
            )
        )
        return packet_id

    def _heard(self, node_id: str) -> None:
        """Mirror the radio: any heard packet bumps the node's lastHeard."""
        assert self._events is not None
        for node in self._nodes:
            if node.node_id == node_id:
                node.last_heard = time.time()
        self._events.put_nowait(NodesEvent(list(self._nodes)))

    async def _refresh_loop(self) -> None:
        """Periodic node-list refresh so ages and ordering stay honest."""
        assert self._events is not None
        while True:
            await asyncio.sleep(self._refresh_interval)
            self._events.put_nowait(NodesEvent(list(self._nodes)))

    async def _run_script(self) -> None:
        for delay, sender, text in self._script:
            await asyncio.sleep(delay)
            self.inject_message(sender, text)

    async def _reply(self) -> None:
        assert self._events is not None
        await asyncio.sleep(random.uniform(1.0, 3.0))
        self.inject_message(random.choice(MOCK_NODES).node_id, random.choice(CANNED_REPLIES))
