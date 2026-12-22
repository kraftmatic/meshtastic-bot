# meshtastic-bot

Python tools for talking to a [Meshtastic](https://meshtastic.org) mesh over a
radio's TCP interface. Three entry points ship in one package:

- **`sendToMesh`** — fire-and-forget CLI that sends one text message to a
  channel and optionally waits for a delivery ack.
- **`meshChat`** — IRC-style terminal chat (Textual TUI) over a Meshtastic
  channel, with a node sidebar, persistent history, direct messages, and an
  optional automation/AI bot.
- **`meshAdmin`** — remote node administration over the mesh (read config,
  set owner/position, reboot) through the connected radio's admin identity.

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
meshChat --mock --no-bot               # without the bot (it's on by default)
```

The UI shows channel traffic on the left, the known-node list (sorted by last
heard) on the right, and a compose box at the bottom. Each node entry shows how
it was heard: `·direct` for 0-hop neighbors, `·Nh` for N-hop relayed nodes, or
`·mqtt` for nodes learned over MQTT.

In-app commands:

- `/msg <node> <text>` — direct message; `<node>` can be a node id, long name,
  or short name
- `/reply <n|user> <text>` — reply to a specific message (uses the mesh's
  replyId, so other clients show it threaded too). `<n>` counts back from
  the most recent message (`1` = latest); `<user>` picks that node's most
  recent message
- `/bot [on|off]` — toggle or query bot automation
- `/help` — open a DM-style window listing all bot and app commands
  (`Esc` or `q` to close)
- `/quit` — exit

**Right-click a message** to arm a reply to it — the line highlights, the
status bar shows the reply target, and the next message you send is
threaded to it. `Esc` cancels; right-click the same message again toggles
it off.

**Direct messages live in tabs.** The main channel sits in the
`#channel` tab; each DM conversation gets its own tab. **Right-click a
node in the sidebar** to open (or switch to) that node's DM tab — while
it's active, everything you send goes directly to that node, the
placeholder shows `dm → Name`, and the node stays highlighted. Click a
tab or use `Esc` to return to the channel; `Ctrl+T` closes the current
DM tab; right-clicking the same node toggles back to the channel.
Incoming DMs open their tab automatically (without stealing focus) and
tabs with unseen messages show a `•` badge. `/msg` one-shots still work
and land in the right tab. Incoming DMs render as `Name→you`.

Incoming replies are rendered with a dim `↳ sender: snippet` context line
above the message.

Keybindings: `Ctrl+Q` quit, `Ctrl+B` toggle bot, `Ctrl+G` toggle AI
replies, `Ctrl+T` close DM tab.

Chat history is appended to `~/.local/state/meshchat/history.log` (honors
`XDG_STATE_HOME`) and the last N lines are replayed on startup.

## meshAdmin

Remotely administer a node through the TCP-connected radio:

```bash
meshAdmin whoami                     # this radio's node id + public key
meshAdmin info !a1b2c3d4             # target's security config + channels
meshAdmin owner !a1b2c3d4 --long "Base Station" --short BASE
meshAdmin position !a1b2c3d4 --lat 17.7 --lon -64.8 --alt 30
meshAdmin reboot !a1b2c3d4 --secs 30
```

No key material is stored or handled — the connected radio *is* the admin
identity, and its private key never leaves the device. The target node
authorizes requests via its `security.admin_key` list of up to 3 public keys.
`meshAdmin whoami` prints this radio's public key so you can add it to a node's
whitelist (and compares it to `admin.pubkey` in config.toml when configured).
If `info` gets no response, the node is either unreachable or this radio isn't
whitelisted.

```toml
[admin]
pubkey = "..."      # expected admin public key (non-secret; whoami verifies it)
timeout = 60        # seconds to wait for mesh responses
```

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

`meshChat`'s bot is a slash-command chatbot: it never posts on its own — it
only answers `/command` messages from channel users, like a regular chatbot.
It's on by default — disable it with `--no-bot` or `enabled = false` in
config, and toggle at runtime with `/bot on|off`.

Built-in commands:

| Command | Reply |
|---|---|
| `/ping`, `/test` | canned replies |
| `/time` | the bot's local time |
| `/uptime` | how long the bot has been running |
| `/who`, `/nodes` | node count and the most recently heard names |
| `/lastseen` | the last 10 message senders and when they spoke |
| `/lastseen <user>` | how long since that user last sent a message |
| `/hug <user>` | sends a virtual hug; per-user counts are kept |
| `/hugs` | hug leaderboard |
| `/roll [NdM]` | dice roll (`/roll 2d6`, `/roll d20`; default d6) |
| `/8ball <question>` | magic 8-ball |
| `/ask <question>` | LLM-generated reply (needs `[bot.llm]`) |
| `/fact` | LLM-generated "on this day" fact or joke (needs `[bot.llm]`) |
| `/help` | command list, sent to the asker by DM |

Replies are sent as threaded replies (mesh `replyId`) to the command
message that invoked them.

`<user>` args resolve a node id, long name, or short name
(case-insensitive). Seen times, names, and hug counts persist across
restarts in `bot_state.json` next to the history log.

Typing a bot command in meshChat sends it to the channel like a normal
message; the bot answers it on-mesh for the operator too.

```toml
[bot]
enabled = true                 # default; set false or pass --no-bot to opt out
tag = "[bot]"
cooldown_seconds = 5           # per-sender command cooldown
global_gap_seconds = 2         # minimum gap between any two bot sends

[[bot.triggers]]
match = "weather"
reply = ["sunny", "cloudy with a chance of packets"]
```

Custom `[[bot.triggers]]` entries are invoked the same way — `match = "foo"`
responds to `/foo` and may override a built-in — and `reply` may be a
string, a list of strings (random pick), or a callable `Reply` in code.

### LLM replies

`/ask <question>` generates a reply through Groq or any OpenAI-compatible
API. The API key comes from `api_key` below or the `GROQ_API_KEY`
environment variable. AI replies are enabled by default once `[bot.llm]`
is configured.

```toml
[bot.llm]
provider = "groq"
# api_key = "gsk_..."          # or set GROQ_API_KEY
# base_url = "https://api.groq.com/openai/v1"
# model = "qwen/qwen3.8-27b"
enabled = true
```

Toggle AI replies at runtime with `Ctrl+G`. If the LLM call fails, the bot
sends a canned fallback line.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Layout:

```
src/sendtomesh/    sendToMesh CLI, TCP radio wrapper, config resolution
src/meshadmin/     meshAdmin CLI, remote node administration
src/meshchat/      meshChat TUI
    app.py           Textual app, commands, message rendering
    backend.py       Backend protocol (start/send/stop)
    real_backend.py  Persistent TCPInterface with reconnect supervisor
    mock_backend.py  Scripted fake mesh for development and tests
    bot.py           BotEngine: slash-command dispatch, seen/hug tracking
    llm.py           OpenAI-compatible chat client
    history.py       Append-only persistent chat log
    events.py        Backend → UI event dataclasses
tests/             pytest suite (runs against MockBackend; no radio needed)
```

`RealBackend` is deliberately exercised only by tests with a fake interface —
run `meshChat --mock` for a live demo without hardware.
