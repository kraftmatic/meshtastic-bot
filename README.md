# meshtastic-bot

Python tools for talking to a [Meshtastic](https://meshtastic.org) mesh over a
radio's TCP interface. Two entry points ship in one package:

- **`sendToMesh`** — fire-and-forget CLI that sends one text message to a
  channel and optionally waits for a delivery ack.
- **`meshChat`** — IRC-style terminal chat (Textual TUI) over a Meshtastic
  channel, with a node sidebar, persistent history, direct messages, and an
  optional automation/AI bot.

Requires Python 3.11+ and a Meshtastic device reachable over the network
(WiFi-enabled firmware exposes a TCP API on port 4403 by default).

## Install

```bash
pip install .
# or, for development:
pip install -e ".[dev]"
```

## sendToMesh

Send a single message to a channel:

```bash
sendToMesh --host 192.168.1.50 -m "hello mesh"
```

Options:

| Flag | Description |
|---|---|
| `-m, --message` | Message text (required) |
| `--host` | Radio hostname or IP |
| `--port` | Radio TCP port (default 4403) |
| `-c, --channel` | Channel index (default 0 = primary, normally LongFast) |
| `-d, --dest` | Destination node (not supported yet) |
| `--no-ack` | Don't request or wait for a delivery ack |
| `--ack-timeout` | Seconds to wait for an ack (default 20) |
| `--connect-timeout` | Seconds to wait for TCP connect (default 10) |

Exit codes: `0` sent/acked, `1` send failure/nak/ack timeout, `2` usage error.

## meshChat

```bash
meshChat --host 192.168.1.50          # live radio
meshChat --mock                        # simulated mesh, no radio needed
meshChat --mock --bot                  # with bot automation enabled
```

The UI shows channel traffic on the left, the known-node list (sorted by last
heard) on the right, and a compose box at the bottom.

In-app commands:

- `/msg <node> <text>` — direct message; `<node>` can be a node id, long name,
  or short name
- `/bot [on|off]` — toggle or query bot automation
- `/quit` — exit

Keybindings: `Ctrl+Q` quit, `Ctrl+B` toggle bot, `Ctrl+G` toggle AI replies.

Chat history is appended to `~/.local/state/meshchat/history.log` (honors
`XDG_STATE_HOME`) and the last N lines are replayed on startup.

## Configuration

Both tools read `~/.config/sendtomesh/config.toml` (see
[`config.example.toml`](config.example.toml)). Settings resolve in this order,
first wins:

1. CLI flag
2. Environment variable (`MESHTASTIC_HOST`, `MESHTASTIC_PORT`, `MESHTASTIC_CHANNEL`)
3. Config file value

```toml
host = "192.168.1.50"
port = 4403
channel = 0

[chat]
file = "~/.local/state/meshchat/history.log"
lines = 200          # lines replayed on startup
```

### Bot

`meshChat`'s bot can check in on quiet channels, reply to trigger words, answer
directed messages, and (optionally) generate replies with an LLM. Toggle at
runtime with `/bot on|off` or start it with `--bot`.

```toml
[bot]
enabled = false
tag = "[bot]"
interval_seconds = 1800        # quiet-channel check-in cadence
jitter_seconds = 300
reply_chance = 0.25            # chance of an ambient reply to undirected chatter
cooldown_seconds = 60          # per-sender reply cooldown
directed_cooldown_seconds = 20 # cooldown when the bot is addressed by name
global_gap_seconds = 10        # minimum gap between any two bot sends
ai_idle_seconds = 300          # AI mode auto-disables after this much idle time
address_names = ["bot", "meshbot"]
messages = ["mesh check-in — anyone around?"]

[[bot.triggers]]
match = "ping"
reply = "pong"

[[bot.triggers]]
match = "test"
reply = ["loud and clear", "reading you fine"]
```

Built-in triggers include `ping`, `test`, `time`, `who`/`nodes`, `last heard`,
and `help`. Custom `[[bot.triggers]]` replies may be a string, a list of
strings (random pick), or a callable `Reply` in code.

### LLM replies

The bot can generate replies through Groq or any OpenAI-compatible API. The
API key comes from `api_key` below or the `GROQ_API_KEY` environment variable.

```toml
[bot.llm]
provider = "groq"
# api_key = "gsk_..."          # or set GROQ_API_KEY
# base_url = "https://api.groq.com/openai/v1"
# model = "qwen/qwen3.8-27b"
enabled = true
```

When someone addresses the bot by name (`bot`, `meshbot` by default), AI mode
enables itself automatically; it idles out after `ai_idle_seconds`. If the LLM
call fails, the bot falls back to a canned ambient reply.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Layout:

```
src/sendtomesh/    sendToMesh CLI, TCP radio wrapper, config resolution
src/meshchat/      meshChat TUI
    app.py           Textual app, commands, message rendering
    backend.py       Backend protocol (start/send/stop)
    real_backend.py  Persistent TCPInterface with reconnect supervisor
    mock_backend.py  Scripted fake mesh for development and tests
    bot.py           BotEngine: triggers, quiet check-ins, LLM routing
    llm.py           OpenAI-compatible chat client
    history.py       Append-only persistent chat log
    events.py        Backend → UI event dataclasses
tests/             pytest suite (runs against MockBackend; no radio needed)
```

`RealBackend` is deliberately exercised only by tests with a fake interface —
run `meshChat --mock` for a live demo without hardware.
