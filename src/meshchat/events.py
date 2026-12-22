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
    hops_away: int | None = None
    via_mqtt: bool = False
    public_key: str | None = None  # base64 PKI key; None = no encrypted DMs


@dataclass
class NodesEvent:
    """Full refresh of the known-node list."""

    nodes: list[NodeSnapshot]


@dataclass
class ChannelInfo:
    """One configured channel slot on the radio."""

    index: int
    name: str
    primary: bool = False


@dataclass
class ChannelsEvent:
    """Configured channel slots discovered on the radio."""

    channels: list[ChannelInfo]


@dataclass
class MessageEvent:
    """A text message received on the channel."""

    sender_id: str
    text: str
    timestamp: float = field(default_factory=time.time)
    packet_id: int | None = None   # mesh packet id, for reply-to references
    reply_id: int | None = None    # packet id this message replies to, if any
    dest: str | None = None        # DM addressee; None means channel broadcast
    channel: int = 0               # channel slot the packet arrived on


@dataclass
class StatusEvent:
    """Free-form backend status (connected, ack, nak, ...)."""

    text: str


Event = ReadyEvent | NodesEvent | ChannelsEvent | MessageEvent | StatusEvent
