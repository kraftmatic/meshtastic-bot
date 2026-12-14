import pytest

from sendtomesh import cli, config, radio


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in ("MESHTASTIC_HOST", "MESHTASTIC_PORT", "MESHTASTIC_CHANNEL"):
        monkeypatch.delenv(var, raising=False)


def test_resolve_precedence():
    cfg = {"host": "from-config"}
    assert config.resolve("host", "from-cli", "MESHTASTIC_HOST", config=cfg) == "from-cli"
    assert config.resolve("host", None, "MESHTASTIC_HOST", config=cfg) == "from-config"
    assert config.resolve("host", None, "MESHTASTIC_HOST", "dflt", cfg) == "from-config"
    assert config.resolve("missing", config=cfg) is None


def test_resolve_env(monkeypatch):
    monkeypatch.setenv("MESHTASTIC_HOST", "from-env")
    assert config.resolve("host", None, "MESHTASTIC_HOST", config={"host": "cfg"}) == "from-env"
    assert config.resolve("host", "cli", "MESHTASTIC_HOST") == "cli"


def test_missing_host_exits_2(monkeypatch, capsys):
    monkeypatch.setattr(config, "load_file", lambda: {})
    assert cli.main(["-m", "hi"]) == 2
    assert "no radio host" in capsys.readouterr().err


def _fake_send(result, **kwargs):
    def fake(*a, **k):
        return radio.Outcome(result=result, packet_id=42, **kwargs)
    return fake


@pytest.mark.parametrize(
    "result, expected_code",
    [
        (radio.Result.SENT, 0),
        (radio.Result.ACKED, 0),
        (radio.Result.NAKED, 1),
        (radio.Result.TIMEOUT, 1),
    ],
)
def test_outcome_exit_codes(monkeypatch, result, expected_code):
    monkeypatch.setattr(config, "load_file", lambda: {"host": "10.0.0.1"})
    monkeypatch.setattr(radio, "send_message", _fake_send(result))
    assert cli.main(["-m", "testing"]) == expected_code


def test_cli_overrides_config(monkeypatch):
    seen = {}

    def fake(host, text, **kwargs):
        seen["host"] = host
        seen["port"] = kwargs["port"]
        seen["channel"] = kwargs["channel_index"]
        seen["want_ack"] = kwargs["want_ack"]
        return radio.Outcome(result=radio.Result.ACKED, packet_id=1)

    monkeypatch.setattr(
        config, "load_file", lambda: {"host": "cfg-host", "port": 1234, "channel": 2}
    )
    monkeypatch.setattr(radio, "send_message", fake)
    assert cli.main(["-m", "x", "--host", "cli-host", "--no-ack"]) == 0
    assert seen == {
        "host": "cli-host",
        "port": 1234,
        "channel": 2,
        "want_ack": False,
    }


def test_radio_error_exit_1(monkeypatch, capsys):
    monkeypatch.setattr(config, "load_file", lambda: {"host": "10.0.0.1"})

    def boom(*a, **k):
        raise radio.RadioError("cannot connect")

    monkeypatch.setattr(radio, "send_message", boom)
    assert cli.main(["-m", "x"]) == 1
    assert "cannot connect" in capsys.readouterr().err
