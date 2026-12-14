"""Mock backend: simulates a mesh so the UI can be developed and tested
without a live radio."""

from __future__ import annotations

import asyncio
import dataclasses
import random
import time

from .events import (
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
    NodeSnapshot("!a1b2c3d4", "BaseStation", "BASE"),
    NodeSnapshot("!5e6f7a8b", "Hilltop Relay", "HILL"),
    NodeSnapshot("!9c0d1e2f", "PocketNode", "POCK"),
    NodeSnapshot("!33445566", "Rover", "ROVR"),
]

DEFAULT_SCRIPT: list[tuple[float, str, str]] = [
    (1.5, "!a1b2c3d4", "anyone copy?"),
    (3.0, "!5e6f7a8b", "loud and clear from the ridge"),
    (4.5, "!9c0d1e2f", "battery at 78%, solar keeping up"),
    (7.0, "!33445566", "moving to checkpoint 3"),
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
        self.sent: list[str] = []
        self.dests: list[str | None] = []

    async def start(self, events: asyncio.Queue[Event]) -> None:
        self._events = events
        await events.put(ReadyEvent(MY_ID, MY_NAME))
        await events.put(NodesEvent(list(self._nodes)))
        await events.put(StatusEvent("connected (mock)"))
        self._tasks.append(asyncio.create_task(self._run_script()))
        self._tasks.append(asyncio.create_task(self._refresh_loop()))

    async def send(self, text: str, dest: str | None = None) -> None:
        assert self._events is not None
        self.sent.append(text)
        self.dests.append(dest)
        kind = f"dm {dest}" if dest else "ack"
        await self._events.put(StatusEvent(f"{kind} [{len(text)} chars]"))
        if self._replies and random.random() < 0.6:
            self._tasks.append(asyncio.create_task(self._reply()))

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()

    def inject_message(self, sender_id: str, text: str) -> None:
        """Push an incoming message; safe to call from tests."""
        assert self._events is not None
        self._heard(sender_id)
        self._events.put_nowait(
            MessageEvent(sender_id=sender_id, text=text, timestamp=time.time())
        )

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
