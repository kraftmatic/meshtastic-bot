import base64
import time
from types import SimpleNamespace

import pytest
from meshtastic.protobuf import localonly_pb2

from meshadmin import admin, cli


PUBKEY = base64.b64encode(b"k" * 32).decode()


class FakeAck:
    def __init__(self, ack=False, nak=False, impl=False):
        self.receivedAck = ack
        self.receivedNak = nak
        self.receivedImplAck = impl

    def reset(self):
        self.receivedAck = self.receivedNak = self.receivedImplAck = False


class FakeIface:
    def __init__(self, pubkey=PUBKEY):
        self.myInfo = SimpleNamespace(my_node_num=0x1234ABCD)
        self.localNode = SimpleNamespace(_getAdminChannelIndex=lambda: 0)
        self._acknowledgment = FakeAck()
        self.closed = False
        self._pubkey = pubkey
        self.nodes = {
            "!aaaa1111": {
                "user": {"id": "!aaaa1111", "longName": "Node A", "shortName": "NA"},
                "lastHeard": time.time(),
                "hopsAway": 0,
            },
            "!bbbb2222": {
                "user": {"id": "!bbbb2222", "longName": "Node B", "shortName": "NB"},
                "lastHeard": time.time() - 60,
                "hopsAway": 2,
            },
        }

    def getMyNodeInfo(self):
        return {"user": {"publicKey": b"k" * 32}} if self._pubkey else {}

    def close(self):
        self.closed = True


class FakeNode:
    def __init__(self, with_security=True):
        self.localConfig = localonly_pb2.LocalConfig()
        if with_security:
            self.localConfig.security.admin_key.append(b"k" * 32)
        self.channels = []
        self.partialChannels = []
        self.calls = []

    def requestConfig(self, field):
        self.calls.append(("requestConfig", field.name))

    def requestChannels(self):
        self.calls.append(("requestChannels",))

    def waitForConfig(self):
        return True

    def showChannels(self):
        print("channels here")

    def setOwner(self, **kwargs):
        self.calls.append(("setOwner", kwargs))

    def setFixedPosition(self, *a):
        self.calls.append(("setFixedPosition", a))

    def reboot(self, secs):
        self.calls.append(("reboot", secs))


@pytest.fixture
def fake_iface(monkeypatch):
    iface = FakeIface()
    monkeypatch.setattr(admin, "connect", lambda *a, **k: iface)
    monkeypatch.setattr(cli.admin, "connect", lambda *a, **k: iface)
    return iface


@pytest.fixture
def fake_node(monkeypatch):
    node = FakeNode()
    monkeypatch.setattr(admin, "remote_node", lambda *a, **k: node)
    monkeypatch.setattr(cli.admin, "remote_node", lambda *a, **k: node)
    return node


def test_missing_host_exits_2(monkeypatch, capsys):
    monkeypatch.setattr(cli.config, "load_file", lambda: {})
    assert cli.main(["whoami"]) == 2
    assert "no radio host" in capsys.readouterr().err


def test_whoami(monkeypatch, fake_iface, capsys):
    monkeypatch.setattr(cli.config, "load_file", lambda: {"host": "10.0.0.1"})
    assert cli.main(["whoami"]) == 0
    out = capsys.readouterr().out
    assert "!1234abcd" in out
    assert PUBKEY in out


def test_whoami_compares_configured_pubkey(monkeypatch, fake_iface, capsys):
    cfg = {"host": "10.0.0.1", "admin": {"pubkey": PUBKEY}}
    monkeypatch.setattr(cli.config, "load_file", lambda: cfg)
    assert cli.main(["whoami"]) == 0
    assert "matches the admin pubkey" in capsys.readouterr().out

    cfg["admin"]["pubkey"] = base64.b64encode(b"z" * 32).decode()
    assert cli.main(["whoami"]) == 0
    assert "does NOT match" in capsys.readouterr().out


def test_nodes_lists_heard(monkeypatch, fake_iface, capsys):
    monkeypatch.setattr(cli.config, "load_file", lambda: {"host": "10.0.0.1"})
    assert cli.main(["nodes"]) == 0
    out = capsys.readouterr().out
    assert "Node A" in out and "direct" in out
    assert "Node B" in out and "2h" in out


def test_info_prints_admin_keys(monkeypatch, fake_iface, fake_node, capsys):
    monkeypatch.setattr(cli.config, "load_file", lambda: {"host": "10.0.0.1"})
    assert cli.main(["info", "!a1b2c3d4"]) == 0
    out = capsys.readouterr().out
    assert PUBKEY in out
    assert "<- this radio" in out


def test_info_unauthorized_node(monkeypatch, fake_iface, capsys):
    node = FakeNode(with_security=False)
    monkeypatch.setattr(admin, "remote_node", lambda *a, **k: node)
    monkeypatch.setattr(cli.admin, "remote_node", lambda *a, **k: node)
    monkeypatch.setattr(cli.config, "load_file", lambda: {"host": "10.0.0.1"})
    assert cli.main(["info", "!a1b2c3d4"]) == 1
    assert "security config" in capsys.readouterr().err


def test_owner_sets_and_acks(monkeypatch, fake_iface, fake_node, capsys):
    monkeypatch.setattr(cli.config, "load_file", lambda: {"host": "10.0.0.1"})
    fake_iface._acknowledgment = FakeAck(ack=True)
    assert cli.main(["owner", "!a1b2c3d4", "--long", "Base Station"]) == 0
    assert ("setOwner", {"long_name": "Base Station", "short_name": None}) in fake_node.calls
    assert "owner updated" in capsys.readouterr().out


def test_owner_nothing_to_set(monkeypatch, fake_iface, fake_node, capsys):
    monkeypatch.setattr(cli.config, "load_file", lambda: {"host": "10.0.0.1"})
    assert cli.main(["owner", "!a1b2c3d4"]) == 2
    assert "nothing to set" in capsys.readouterr().err


def test_reboot_nak_exits_1(monkeypatch, fake_iface, fake_node, capsys):
    monkeypatch.setattr(cli.config, "load_file", lambda: {"host": "10.0.0.1"})
    fake_iface._acknowledgment = FakeAck(nak=True)
    assert cli.main(["reboot", "!a1b2c3d4"]) == 1
    assert ("reboot", 10) in fake_node.calls
    assert "nak" in capsys.readouterr().err


def test_position_ack(monkeypatch, fake_iface, fake_node):
    monkeypatch.setattr(cli.config, "load_file", lambda: {"host": "10.0.0.1"})
    fake_iface._acknowledgment = FakeAck(ack=True)
    assert (
        cli.main(["position", "!a1b2c3d4", "--lat", "17.7", "--lon", "-64.8"])
        == 0
    )
    assert ("setFixedPosition", (17.7, -64.8, 0)) in fake_node.calls


def test_wait_ack_timeout(fake_iface):
    with pytest.raises(admin.AdminError, match="timed out"):
        admin.wait_ack(fake_iface, timeout=0.05)


def test_local_identity_bytes():
    iface = FakeIface()
    node_id, pubkey = admin.local_identity(iface)
    assert node_id == "!1234abcd"
    assert pubkey == PUBKEY


def test_local_identity_missing_key():
    iface = FakeIface(pubkey=None)
    _, pubkey = admin.local_identity(iface)
    assert pubkey is None
