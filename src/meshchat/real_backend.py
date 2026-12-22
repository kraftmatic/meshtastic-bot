"""Real backend: persistent TCPInterface bridged to the UI's event queue.

A supervisor task keeps the connection alive: the library auto-reconnects
once on a clean drop, but if that retry fails the reader thread dies — the
supervisor detects that and rebuilds the interface with backoff.

NOTE: intentionally untested against a live radio until live-test approval —
UI development happens against MockBackend.
"""

from __future__ import annotations

import asyncio
import functools
import time
from collections.abc import Callable

import meshtastic.tcp_interface
from meshtastic.mesh_interface import BROADCAST_ADDR
from meshtastic.protobuf import channel_pb2
from pubsub import pub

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

DEFAULT_PORT = meshtastic.tcp_interface.DEFAULT_TCP_PORT
MAX_RETRY_DELAY = 30.0


class RealBackend:
    def __init__(
        self,
        host: str,
        port: int = DEFAULT_PORT,
        channel: int = 0,
        *,
        check_interval: float = 5.0,
        retry_delay: float = 1.0,
        refresh_interval: float = 30.0,
        iface_factory: Callable[[], object] | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._channel = channel
        self._check_interval = check_interval
        self._retry_delay = retry_delay
        self._refresh_interval = refresh_interval
        self._iface_factory = iface_factory or functools.partial(
            meshtastic.tcp_interface.TCPInterface, host, portNumber=port
        )
        self._iface = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._events: asyncio.Queue[Event] | None = None
        self._pending_ack_id: int | None = None
        self._connected = False
        self._stopped = False
        self._supervisor: asyncio.Task | None = None
        self._refresh_task: asyncio.Task | None = None

    async def start(self, events: asyncio.Queue[Event]) -> None:
        self._events = events
        self._loop = asyncio.get_running_loop()
        self._stopped = False
        self._supervisor = asyncio.create_task(self._supervise())

    async def send(
        self,
        text: str,
        dest: str | None = None,
        reply_to: int | None = None,
        channel: int | None = None,
    ) -> int | None:
        if (
            self._loop is None
            or self._iface is None
            or self._reader_dead(self._iface)
        ):
            self._emit(StatusEvent("not connected — message not sent"))
            return None
        try:
            sent = await self._loop.run_in_executor(
                None,
                functools.partial(
                    self._iface.sendText,
                    text,
                    destinationId=dest if dest else BROADCAST_ADDR,
                    channelIndex=channel if channel is not None else self._channel,
                    wantAck=True,
                    replyId=reply_to,
                ),
            )
        except Exception as exc:
            self._emit(StatusEvent(f"send failed: {exc}"))
            return None
        self._pending_ack_id = sent.id
        return sent.id

    async def stop(self) -> None:
        self._stopped = True
        if self._supervisor is not None:
            self._supervisor.cancel()
            try:
                await self._supervisor
            except asyncio.CancelledError:
                pass
            self._supervisor = None

    async def _supervise(self) -> None:
        backoff = self._retry_delay
        while not self._stopped:
            try:
                iface = await self._loop.run_in_executor(None, self._iface_factory)
                self._attach(iface)
                backoff = self._retry_delay
                await self._monitor(iface)
            except Exception as exc:
                if self._stopped:
                    break
                self._emit(StatusEvent(f"disconnected: {exc}"))
            finally:
                self._detach()
            if not self._stopped:
                self._emit(StatusEvent(f"reconnecting in {backoff:.0f}s"))
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, MAX_RETRY_DELAY)

    def _attach(self, iface) -> None:
        self._iface = iface
        self._connected = True
        pub.subscribe(self._on_packet, "meshtastic.receive")
        my_num = iface.myInfo.my_node_num
        self._emit(ReadyEvent(f"!{my_num:08x}", "me"))
        self._push_channels(iface)
        self._push_nodes()
        self._emit(StatusEvent(f"connected to {self._host}:{self._port}"))
        self._refresh_task = asyncio.create_task(self._refresh_loop())

    def _detach(self) -> None:
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            self._refresh_task = None
        pub.unsubscribe(self._on_packet, "meshtastic.receive")
        self._connected = False
        iface, self._iface = self._iface, None
        if iface is not None:
            try:
                iface.close()
            except Exception:
                pass

    async def _refresh_loop(self) -> None:
        while True:
            await asyncio.sleep(self._refresh_interval)
            if self._iface is not None:
                self._push_nodes()

    async def _monitor(self, iface) -> None:
        while not self._stopped and not self._reader_dead(iface):
            await asyncio.sleep(self._check_interval)
        if not self._stopped:
            raise ConnectionError("radio connection dropped")

    @staticmethod
    def _reader_dead(iface) -> bool:
        rx = getattr(iface, "_rxThread", None)
        return rx is None or not rx.is_alive()

    def _emit(self, event: Event) -> None:
        """Thread-safe event push (may be called from the reader thread)."""
        assert self._loop is not None and self._events is not None
        self._loop.call_soon_threadsafe(self._events.put_nowait, event)

    def _on_packet(self, packet: dict, interface) -> None:
        # Any heard packet bumps lastHeard in the node DB — keep the
        # sidebar fresh on all traffic, not just NODEINFO.
        if self._iface is not None:
            self._push_nodes()
        decoded = packet.get("decoded", {})
        portnum = decoded.get("portnum")
        if portnum == "TEXT_MESSAGE_APP":
            sender = packet.get("fromId") or f"!{packet.get('from', 0):08x}"
            text = decoded.get("text", "")
            to_id = packet.get("toId")
            if text:
                self._emit(
                    MessageEvent(
                        sender_id=sender,
                        text=text,
                        timestamp=time.time(),
                        packet_id=packet.get("id"),
                        reply_id=decoded.get("replyId"),
                        dest=to_id if to_id and to_id != BROADCAST_ADDR else None,
                        channel=packet.get("channel", self._channel),
                    )
                )
        elif portnum == "NODEINFO_APP":
            self._push_nodes()
        elif portnum == "ROUTING_APP":
            if decoded.get("requestId") != self._pending_ack_id:
                return
            self._pending_ack_id = None
            reason = decoded.get("routing", {}).get("errorReason", "NONE")
            self._emit(
                StatusEvent("ack" if reason in (None, "NONE") else f"nak: {reason}")
            )

    def _push_channels(self, iface) -> None:
        """Enumerate the radio's channel slots once at attach."""
        local_node = getattr(iface, "localNode", None)
        channels = getattr(local_node, "channels", None) or []
        infos = []
        for i, ch in enumerate(channels):
            role = channel_pb2.Channel.Role.Name(getattr(ch, "role", 0))
            if role == "DISABLED":
                continue
            name = getattr(ch.settings, "name", "") or f"ch{i}"
            infos.append(
                ChannelInfo(index=i, name=name, primary=role == "PRIMARY")
            )
        if infos:
            self._emit(ChannelsEvent(infos))

    def _push_nodes(self) -> None:
        assert self._iface is not None
        nodes = []
        for node_id, node in (self._iface.nodes or {}).items():
            user = node.get("user", {})
            nodes.append(
                NodeSnapshot(
                    node_id=user.get("id", node_id),
                    long_name=user.get("longName", node_id),
                    short_name=user.get("shortName", "?"),
                    last_heard=node.get("lastHeard", 0),
                    hops_away=node.get("hopsAway"),
                    via_mqtt=bool(node.get("viaMqtt", False)),
                    public_key=user.get("publicKey") or None,
                )
            )
        self._emit(NodesEvent(nodes))
