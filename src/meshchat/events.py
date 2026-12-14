"""Events passed from a backend to the chat UI via an asyncio.Queue."""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class ReadyEvent:
    """Backend is connected; tells the UI who we are."""

    my_id: str
    my_name: str


@dataclass
class NodeSnapshot:
    node_id: str
    long_name: str
    short_name: str
    last_heard: float = field(default_factory=time.time)


@dataclass
class NodesEvent:
    """Full refresh of the known-node list."""

    nodes: list[NodeSnapshot]


@dataclass
class MessageEvent:
    """A text message received on the channel."""

    sender_id: str
    text: str
    timestamp: float = field(default_factory=time.time)


@dataclass
class StatusEvent:
    """Free-form backend status (connected, ack, nak, ...)."""

    text: str


Event = ReadyEvent | NodesEvent | MessageEvent | StatusEvent
