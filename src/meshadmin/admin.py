"""Remote admin operations driven through a TCP-connected radio.

No private key material is handled here: the connected radio IS the admin
identity — the managed node authorizes it via its security.admin_key
public-key whitelist (or the legacy shared 'admin' secondary channel).
"""

from __future__ import annotations

import base64
import socket
import time

import meshtastic.tcp_interface
from meshtastic.node import Node
from meshtastic.protobuf import localonly_pb2
from meshtastic.util import to_node_num

DEFAULT_PORT = meshtastic.tcp_interface.DEFAULT_TCP_PORT


class AdminError(Exception):
    pass


def connect(host: str, port: int = DEFAULT_PORT, connect_timeout: float = 10.0):
    prev = socket.getdefaulttimeout()
    socket.setdefaulttimeout(connect_timeout)
    try:
        iface = meshtastic.tcp_interface.TCPInterface(host, portNumber=port)
    finally:
        socket.setdefaulttimeout(prev)
    if iface.socket is not None:
        iface.socket.settimeout(None)
    return iface


def local_identity(iface) -> tuple[str, str | None]:
    """(node id, base64 public key) of the connected radio.

    The public key is what goes into a managed node's security.admin_key
    list to authorize this radio for remote admin.
    """
    node_id = f"!{iface.myInfo.my_node_num:08x}"
    raw = (iface.getMyNodeInfo() or {}).get("user", {}).get("publicKey")
    if isinstance(raw, bytes):
        return node_id, base64.b64encode(raw).decode()
    if isinstance(raw, str) and raw:
        return node_id, raw
    return node_id, None


def remote_node(iface, node_id: str, timeout: float = 60.0) -> Node:
    return Node(iface, to_node_num(node_id), timeout=int(timeout))


def fetch_info(node: Node) -> dict:
    """Fetch the remote node's security config and channel table.

    Doubles as an authorization probe: an unauthorized admin request gets
    no response, so a missing security config means this radio isn't in the
    node's admin_key list (or the node is unreachable).
    """
    try:
        node.requestConfig(
            localonly_pb2.LocalConfig.DESCRIPTOR.fields_by_name["security"]
        )
    except Exception as exc:
        raise AdminError(f"no response from node: {exc}") from exc
    if not node.localConfig.HasField("security"):
        raise AdminError(
            "node returned no security config — this radio's public key "
            "probably isn't in its admin_key list"
        )
    node.requestChannels()
    node.waitForConfig()
    return {
        "security": node.localConfig.security,
        "channels": node.channels or node.partialChannels,
    }


def wait_ack(iface, timeout: float = 60.0) -> bool:
    """Wait for the remote node's ack/nak after a mutating admin op.

    Returns True on ack (explicit or implicit), False on nak.
    """
    deadline = time.time() + timeout
    ack = iface._acknowledgment
    while time.time() < deadline:
        if ack.receivedNak:
            ack.reset()
            return False
        if ack.receivedAck or ack.receivedImplAck:
            ack.reset()
            return True
        time.sleep(0.1)
    raise AdminError(
        "timed out waiting for the remote node — unreachable, or this radio "
        "isn't an authorized admin"
    )
