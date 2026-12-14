"""Thin wrapper around the meshtastic library's TCPInterface."""

from __future__ import annotations

import enum
import socket
import threading
import time
from dataclasses import dataclass, field

import meshtastic.tcp_interface
from pubsub import pub

DEFAULT_PORT = meshtastic.tcp_interface.DEFAULT_TCP_PORT  # 4403


class Result(enum.Enum):
    SENT = "sent"  # handed to the radio; no ack requested
    ACKED = "acked"
    NAKED = "naked"
    TIMEOUT = "timeout"  # no routing response heard in time


@dataclass
class Outcome:
    result: Result
    packet_id: int | None = None
    reason: str = ""


class RadioError(Exception):
    pass


def _connect(host: str, port: int, connect_timeout: float):
    prev = socket.getdefaulttimeout()
    socket.setdefaulttimeout(connect_timeout)
    try:
        interface = meshtastic.tcp_interface.TCPInterface(
            host, portNumber=port, noNodes=True
        )
    finally:
        socket.setdefaulttimeout(prev)
    if interface.socket is not None:
        interface.socket.settimeout(None)
    return interface


def send_message(
    host: str,
    text: str,
    *,
    port: int = DEFAULT_PORT,
    channel_index: int = 0,
    want_ack: bool = True,
    ack_timeout: float = 20.0,
    connect_timeout: float = 10.0,
) -> Outcome:
    try:
        interface = _connect(host, port, connect_timeout)
    except (OSError, meshtastic.tcp_interface.socket.gaierror) as exc:
        raise RadioError(f"cannot connect to {host}:{port}: {exc}") from exc

    done = threading.Event()
    outcome = Outcome(result=Result.SENT)

    def on_receive(packet, interface):
        decoded = packet.get("decoded", {})
        if decoded.get("portnum") != "ROUTING_APP":
            return
        if decoded.get("requestId") != outcome.packet_id:
            return
        reason = decoded.get("routing", {}).get("errorReason", "NONE")
        outcome.result = Result.ACKED if reason in (None, "NONE") else Result.NAKED
        outcome.reason = "" if reason in (None, "NONE") else str(reason)
        done.set()

    try:
        pub.subscribe(on_receive, "meshtastic.receive")
        sent = interface.sendText(text, channelIndex=channel_index, wantAck=want_ack)
        outcome.packet_id = sent.id
        if not want_ack:
            time.sleep(0.3)  # let the socket flush before closing
        elif not done.wait(ack_timeout):
            outcome.result = Result.TIMEOUT
    except Exception as exc:
        raise RadioError(f"send failed: {exc}") from exc
    finally:
        pub.unsubscribe(on_receive, "meshtastic.receive")
        interface.close()
    return outcome
