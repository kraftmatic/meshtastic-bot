# meshtastic-bot

**meshChat** — an IRC-style terminal chat client for
[Meshtastic](https://meshtastic.org) mesh networks. It talks to a radio
over its TCP interface and gives you channel chat, direct messages in
tabs, a live node sidebar, threaded replies, persistent history, and a
slash-command chatbot that can answer for you on the mesh.

Requires Python 3.11+ and a Meshtastic device reachable over the network
(WiFi-enabled firmware exposes a TCP API on port 4403 by default).

## Install

```bash
pip install .
# or, for development:
pip install -e ".[dev]"
```

## meshChat

```bash
meshChat --host 192.168.1.50   # connect to your radio
meshChat --mock                # simulated mesh — try it with no radio
meshChat --no-bot              # run without the bot (it's on by default)
```

Flags: `--host`, `--port` (default 4403), `-c/--channel` (default 0 =
primary), `--mock`, `--no-bot`.

### The UI

```
┌ tabs: #longfast · BaseStation · Rover ─────────────────┐
│ 12:34 <BaseStation> anyone copy?                      │ ┌ nodes ──────────┐
│ 12:35 <you> loud and clear                            │ │ BaseStation     │
│       ↳ BaseStation: anyone copy?                     │ │ Hilltop Relay ·1h│
│ 12:36 <you> west ridge, 3 bars                        │ │ PocketNode ·2h  │
│                                                       │ │ Rover ·mqtt     │
└───────────────────────────────────────────────────────┘ └─────────────────┘
  message #longfast                     bot:on   receiving...
```

- **Tabs** — one per conversation: the primary channel (`#longfast`),
  each secondary channel configured on your radio, and each DM. Tabs
  with unseen messages show a `•` badge.
- **Sidebar** — known nodes sorted by last heard, each tagged with how
  it was heard: `·direct` (0 hops), `·Nh` (N-hop relay), or `·mqtt`.
  Nodes with no public key get a `·nokey` tag — encrypted DMs can't
  reach them (see `/nodeinfo`).
- **Compose** — text goes to the active tab: channel, or the DM peer
  when a DM tab is selected. The `bot:on`/`bot:off` indicator next to
  the status field shows whether the bot is answering commands (green
  `bot:on`, red `bot:off`).
- **Delivery status** — every message you send gets a dim `·…`/`·✓`/`·✗`
  suffix: pending, acked, or failed. The marker lives on the message
  itself, so each tab shows the status of its own last send.

### Mouse interactions

- **Right-click a message** → arms a reply. The line highlights, the
  status bar shows the target, and your next message is sent as a
  threaded reply (real mesh `replyId` — other clients see the thread
  too). `Esc` cancels; right-clicking it again toggles off.
- **Right-click a sender's name** in the chat pane → opens (or switches
  to) their DM tab — same as right-clicking them in the sidebar.
- **Right-click a sidebar node** → opens (or switches to) that node's
  DM tab. While it's active everything you send goes to that node, the
  placeholder reads `dm → Name`, and the node stays highlighted. `Esc`
  returns to the channel; right-clicking the same node toggles back.

If your terminal doesn't pass right-click through, `/reply` and `/msg`
cover the same ground by keyboard.

### Direct messages

DMs get their own tab — open one by right-clicking a node or with
`/msg <node> <text>`. Incoming DMs open their tab automatically without
stealing focus and render as `Name→you`. `Esc` returns to the channel
tab (history is kept), `Ctrl+T` closes the DM tab.

### Secondary channels

Every channel slot configured on your radio (secondary channels added
via the Meshtastic app or CLI) gets its own `#name` tab, discovered
automatically at connect. Messages arriving on a secondary channel land
in its tab; while that tab is active, what you type is sent on that
channel (`channelIndex`), and the bot answers commands it hears there
on the same channel. `Ctrl+T` closes a channel tab; `Esc` returns to
the primary.

### In-app commands

| Command | Action |
|---|---|
| `/msg <node> <text>` | send a DM; `<node>` is an id, long name, or short name |
| `/reply <n\|user> <text>` | threaded reply — `n` counts back from the latest message, or `user` replies to their most recent |
| `/nodeinfo <node>` | inspect a node: id, route (`direct`/`Nh`/`mqtt`), last-heard age, and public key — keyless nodes can't receive encrypted DMs |
| `/bot [on\|off]` | toggle or query the bot |
| `/help` | open a modal listing all bot and app commands (`Esc`/`q` closes) |
| `/quit` | exit |

Keybindings: `Ctrl+Q` quit · `Ctrl+B` toggle bot · `Ctrl+T` close the
current DM/channel tab · `Esc` cancel reply / return to the primary
tab. The `bot:on`/`bot:off` pill next to the status field shows
whether the bot is answering commands (green/red).

### History

Every message (yours, channel, DMs, bot replies, system notes) is
appended to `~/.local/state/meshchat/history.log` (honors
`XDG_STATE_HOME`), and the last N lines are replayed on startup —
configure under `[chat]` in the config file. DM lines replay into their
own tabs (recreated automatically once the peer's node id is known;
until then they park in the channel view), and right-clicking a name on
a replayed line opens a DM with them — the id is resolved lazily, so it
works even before the node list loads.

## The bot

meshChat's bot is a slash-command chatbot: it never posts on its own, it
only answers `/command` messages — from channel users, from DMs, and
from you. It's enabled by default; `--no-bot` or `enabled = false`
opts out, and `/bot on|off` toggles at runtime.

| Command | Reply |
|---|---|
| `/ping`, `/test` | canned connectivity checks |
| `/time` | the bot's local time |
| `/uptime` | how long the bot has been running |
| `/who`, `/nodes` | node count and most recently heard names |
| `/lastseen` | the last 10 message senders and when they spoke |
| `/lastseen <user>` | how long since that user last messaged |
| `/hug <user>` | sends a virtual hug; per-user counts are kept |
| `/hugs` | hug leaderboard |
| `/roll [NdM]` | dice roll (`/roll 2d6`, `/roll d20`; default d6) |
| `/8ball <question>` | magic 8-ball |
| `/ask <question>` | LLM-generated reply (needs `[bot.llm]`) |
| `/fact` | LLM-generated "on this day" fact or joke (needs `[bot.llm]`) |
| `/help` | command list, sent to the asker by DM |

- Answers are sent as threaded replies to the invoking command; commands
  that arrive by DM get answered by DM.
- `<user>` args resolve a node id, long name, or short name
  case-insensitively.
- Seen times, resolved names, and hug counts persist across restarts in
  `bot_state.json` next to the history log — so `/lastseen` and `/hugs`
  survive restarts.
- Typing a bot command in meshChat sends it like a normal message —
  broadcast on the channel tab (your own bot answers you there too), or
  to the peer on a DM tab for their bot to answer.

### Custom commands

`[[bot.triggers]]` entries add your own commands and can override
built-ins; `reply` may be a string or a list (random pick). `match =
"weather"` answers `/weather`.

### AI replies

`/ask` and `/fact` go through Groq or any OpenAI-compatible endpoint.
AI replies are always on once `[bot.llm]` is configured (set
`enabled = false` there to opt out). The API key comes from `api_key`
or the `GROQ_API_KEY` environment variable. If the LLM call fails, the
bot sends a canned fallback line.

## Configuration

Everything reads `~/.config/sendtomesh/config.toml` (see
[`config.example.toml`](config.example.toml)). Settings resolve in this
order, first wins: CLI flag → environment variable
(`MESHTASTIC_HOST`, `MESHTASTIC_PORT`, `MESHTASTIC_CHANNEL`) → config
file.

```toml
host = "192.168.1.50"
port = 4403
channel = 0

[chat]
file = "~/.local/state/meshchat/history.log"
lines = 200                   # lines replayed on startup

[bot]
enabled = true                # default; false or --no-bot opts out
tag = "[bot]"
cooldown_seconds = 5          # per-sender command cooldown
global_gap_seconds = 2        # minimum gap between any two bot sends

[[bot.triggers]]
match = "weather"
reply = ["sunny", "cloudy with a chance of packets"]

[bot.llm]
provider = "groq"
api_key = "gsk_..."           # or set GROQ_API_KEY
# base_url = "https://api.groq.com/openai/v1"
# model = "qwen/qwen3.8-27b"
# max_chars = 200             # replies are truncated to fit the mesh
```

## Other tools

The package also ships two small companion CLIs:

- **`sendToMesh`** — a fire-and-forget sender, mainly a test/debug tool:
  `sendToMesh --host 192.168.1.50 -m "hello mesh"` sends one message and
  optionally waits for a delivery ack (`--no-ack` to skip, exit code
  reports the outcome).
- **`meshAdmin`** — remote node administration over the mesh (`whoami`,
  `info`, `owner`, `position`, `reboot`) through the connected radio's
  admin identity.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Layout:

```
src/meshchat/      meshChat TUI
    app.py           Textual app, tabs, commands, message rendering
    bot.py           BotEngine: slash-command dispatch, seen/hug tracking
    backend.py       Backend protocol (start/send/stop)
    real_backend.py  Persistent TCPInterface with reconnect supervisor
    mock_backend.py  Scripted fake mesh for development and tests
    llm.py           OpenAI-compatible chat client
    history.py       Append-only persistent chat log
    events.py        Backend → UI event dataclasses
src/sendtomesh/    sendToMesh CLI, TCP radio wrapper, config resolution
src/meshadmin/     meshAdmin CLI, remote node administration
tests/             pytest suite (runs against MockBackend; no radio needed)
```

`RealBackend` is deliberately exercised only by tests with a fake
interface — run `meshChat --mock` for a live demo without hardware.
