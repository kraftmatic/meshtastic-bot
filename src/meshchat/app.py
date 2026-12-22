"""meshChat: IRC-style terminal chat over a Meshtastic channel."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from rich.markup import escape
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.content import Content
from textual.events import Click
from textual.screen import ModalScreen
from textual.widgets import Footer, Header, Input, Static, TabbedContent, TabPane

from .backend import Backend
from .bot import BotEngine
from .events import (
    Event,
    MessageEvent,
    NodesEvent,
    NodeSnapshot,
    ReadyEvent,
    StatusEvent,
)
from .history import HistoryLogger, load_history


def _ago(ts: float) -> str:
    delta = max(0, int(time.time() - ts))
    if delta < 60:
        return f"{delta}s ago"
    if delta < 3600:
        return f"{delta // 60}m ago"
    return f"{delta // 3600}h ago"


def _route(node: NodeSnapshot) -> str:
    if node.via_mqtt:
        return "mqtt"
    if node.hops_away is None:
        return ""
    return "direct" if node.hops_away == 0 else f"{node.hops_away}h"


MAX_CHAT_LINES = 500


class ChatLine(Static):
    """One line in the chat pane. Message lines carry the packet id and
    sender so a right-click can arm a threaded reply."""

    def __init__(
        self,
        line: str,
        *,
        markup: bool = True,
        packet_id: int | None = None,
        sender_id: str | None = None,
        text: str = "",
        classes: str | None = None,
    ) -> None:
        super().__init__(
            Content.from_markup(line) if markup else Content(line),
            classes=classes,
        )
        self.packet_id = packet_id
        self.sender_id = sender_id
        self.text = text

    def on_click(self, event: Click) -> None:
        if event.button == 3 and self.sender_id is not None:
            event.stop()
            self.app._start_reply(self)


BOT_COMMAND_HELP = [
    ("/ping", "check the bot is alive"),
    ("/test", "radio check"),
    ("/time", "the bot's local time"),
    ("/uptime", "how long the bot has been up"),
    ("/who, /nodes", "nodes heard on the mesh"),
    ("/lastseen [user]", "last 10 senders, or when a user last spoke"),
    ("/hug <user>", "send a virtual hug"),
    ("/hugs", "hug leaderboard"),
    ("/roll [NdM]", "dice roll, e.g. /roll 2d6"),
    ("/8ball <question>", "magic 8-ball"),
    ("/fact", "an on-this-day fact or joke (ai)"),
    ("/ask <question>", "ask the ai"),
    ("/help", "this window"),
]

APP_COMMAND_HELP = [
    ("/msg <node> <text>", "direct message"),
    ("/reply <n|user> <text>", "threaded reply to a message"),
    ("/bot [on|off]", "toggle or query the bot"),
    ("/quit", "exit"),
]

# names that don't need their own help entry (aliases of listed commands)
_COMMAND_ALIASES = {"seen", "dice", "meshbot", "help"}


class HelpScreen(ModalScreen):
    """Popup styled like a DM from the bot, listing available commands."""

    BINDINGS = [
        Binding("escape", "dismiss", show=False),
        Binding("q", "dismiss", show=False),
    ]

    CSS = """
    HelpScreen {
        align: center middle;
    }
    #helpwin {
        width: 64;
        max-width: 90%;
        height: auto;
        max-height: 85%;
        border: solid $secondary;
        background: $surface;
        padding: 0 2;
    }
    #helpwin .help-title {
        text-style: bold;
        padding: 1 0 0 0;
    }
    #helpwin .help-section {
        color: $text-muted;
        text-style: italic;
        padding-top: 1;
    }
    #helpwin .help-hint {
        color: $text-muted;
        padding: 1 0;
    }
    """

    def __init__(self, bot: BotEngine | None = None) -> None:
        super().__init__()
        self._bot = bot

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="helpwin"):
            yield Static("✉ bot — direct message", classes="help-title")
            yield Static("bot commands — send on the channel:", classes="help-section")
            for cmd, desc in self._bot_entries():
                yield ChatLine(
                    f"[dim]<bot>[/] [bold cyan]{escape(cmd)}[/] {escape(desc)}",
                    classes="dim",
                )
            yield Static("app commands — local to meshChat:", classes="help-section")
            for cmd, desc in APP_COMMAND_HELP:
                yield ChatLine(
                    f"[dim]<you>[/] [bold cyan]{escape(cmd)}[/] {escape(desc)}",
                    classes="dim",
                )
            yield Static(
                "right-click a message to reply · right-click a node to dm",
                classes="help-hint",
            )

    def _bot_entries(self) -> list[tuple[str, str]]:
        entries = list(BOT_COMMAND_HELP)
        if self._bot is not None:
            known = {
                c.split()[0].lstrip("/").rstrip(",").lower() for c, _ in entries
            }
            known |= _COMMAND_ALIASES
            for name in sorted(self._bot.commands):
                if name not in known:
                    entries.append((f"/{name}", "custom command"))
        return entries


class NodeLine(Static):
    """One node entry in the sidebar; right-click starts a DM."""

    def __init__(self, node: NodeSnapshot, line: str) -> None:
        super().__init__(Content.from_markup(line))
        self.node_id = node.node_id

    def on_click(self, event: Click) -> None:
        if event.button == 3:
            event.stop()
            self.app._start_dm(self.node_id)


class NodePanel(VerticalScroll):
    """Right sidebar listing known nodes."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(Static("no nodes yet"), *args, **kwargs)
        self.lines: list[str] = []

    def set_nodes(self, nodes: list[NodeSnapshot]) -> None:
        lines = [f"[bold]{len(nodes)} nodes[/]"]
        widgets: list[Static] = [
            Static(Content.from_markup(lines[0]))
        ]
        for node in sorted(nodes, key=lambda n: n.last_heard, reverse=True):
            route = _route(node)
            markup = (
                f"[bold cyan]{node.short_name}[/] {escape(node.long_name)}"
                f" [dim]{_ago(node.last_heard)}{f' ·{route}' if route else ''}[/]"
            )
            lines.append(markup)
            widgets.append(NodeLine(node, markup))
        self.lines = lines
        self.remove_children()
        self.mount(*widgets)
        target = getattr(self.app, "_dm_target", None)
        if target is not None:
            self._mark_dm(target)

    def _mark_dm(self, node_id: str | None) -> None:
        for line in self.query(NodeLine):
            line.set_class(line.node_id == node_id, "dm-target")


class ChatApp(App):
    TITLE = "meshChat"
    BINDINGS = [
        ("ctrl+q", "quit", "quit"),
        ("ctrl+b", "toggle_bot", "/bot on|off"),
        ("ctrl+t", "close_dm", "close dm"),
        Binding("escape", "cancel_pending", show=False),
    ]

    CSS = """
    #body {
        height: 1fr;
    }
    #tabs {
        width: 3fr;
        border: solid $primary;
    }
    TabPane {
        padding: 0;
    }
    #chat {
        height: 1fr;
    }
    ChatLine:hover {
        background: $boost;
    }
    ChatLine.reply-target {
        background: $primary 40%;
    }
    ChatLine.sys, ChatLine.quote {
        color: $text-muted;
        text-style: italic;
    }
    ChatLine.dim {
        color: $text-muted;
    }
    NodeLine:hover {
        background: $boost;
    }
    NodeLine.dm-target {
        background: $secondary 40%;
    }
    #sidebar {
        width: 1fr;
        min-width: 28;
        border: solid $secondary;
        padding: 0 1;
    }
    #compose {
        height: 3;
    }
    #input {
        width: 1fr;
    }
    #botstate {
        width: 8;
        content-align: right middle;
    }
    #botstate.on {
        color: $success;
    }
    #botstate.off {
        color: $error;
    }
    #status {
        width: 32;
        content-align: right middle;
        padding-right: 1;
    }
    """

    def __init__(
        self,
        backend: Backend,
        channel_name: str = "longfast",
        bot: BotEngine | None = None,
        history_path: Path | None = None,
        history_replay: int = 200,
    ) -> None:
        super().__init__()
        self.backend = backend
        self.bot = bot
        self.channel_name = channel_name
        self.sub_title = f"#{channel_name}"
        self.events: asyncio.Queue[Event] = asyncio.Queue()
        self.nodes: dict[str, NodeSnapshot] = {}
        self.my_id = "me"
        self.my_name = "me"
        self.history: list[str] = []  # plain-text transcript (used by tests)
        # recent channel messages: (packet_id, sender_id, text) — for /reply
        self._recent: deque[tuple[int | None, str, str]] = deque(maxlen=50)
        self._reply_target: ChatLine | None = None
        self._dm_target: str | None = None  # node id of the active DM tab
        self._dm_peers: dict[str, str] = {}  # pane id -> node id
        self._scrolls: dict[str, VerticalScroll] = {}  # pane id -> chat scroll
        self._tab_labels: dict[str, str] = {}
        self._unread: set[str] = set()  # pane ids with unseen messages
        self._pending: dict[VerticalScroll, list[ChatLine]] = {}
        self._pane_awaits: dict[str, object] = {}  # pane id -> add_pane await
        self._history_path = history_path
        self._history_replay = history_replay
        self._history_logger: HistoryLogger | None = None
        self._consumer_task: asyncio.Task | None = None

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="body"):
            with TabbedContent(id="tabs"):
                yield TabPane(
                    f"#{self.channel_name}",
                    VerticalScroll(id="chat"),
                    id="tab-main",
                )
            yield NodePanel(id="sidebar")
        with Horizontal(id="compose"):
            yield Input(placeholder=f"message #{self.channel_name}", id="input")
            yield Static("", id="botstate")
            yield Static("starting...", id="status")
        yield Footer()

    async def on_mount(self) -> None:
        self.query_one("#input", Input).focus()
        self._scrolls["tab-main"] = self.query_one("#chat", VerticalScroll)
        self._tab_labels["tab-main"] = f"#{self.channel_name}"
        self._update_botstate()
        self._replay_history()
        self._consumer_task = asyncio.create_task(self._consume())
        try:
            await self.backend.start(self.events)
        except Exception as exc:
            self._set_status(f"connect failed: {exc}")
        if self.bot is not None:
            self.bot.wire(self._bot_send, notify=self._write_system)
            await self.bot.start()

    def _replay_history(self) -> None:
        if self._history_path is None:
            return
        for line in load_history(self._history_path, self._history_replay):
            self.history.append(line)
            self._add_line(
                self._scrolls["tab-main"],
                ChatLine(f"[dim]{escape(line)}[/]", classes="dim"),
            )
        self._history_logger = HistoryLogger(self._history_path)
        self._history_logger.write(f"--- session {datetime.now():%Y-%m-%d %H:%M} ---")

    async def _consume(self) -> None:
        while True:
            event = await self.events.get()
            match event:
                case ReadyEvent(my_id=my_id, my_name=my_name):
                    self.my_id, self.my_name = my_id, my_name
                    if self.bot is not None:
                        self.bot.my_id = my_id
                case NodesEvent(nodes=nodes):
                    self.nodes = {n.node_id: n for n in nodes}
                    self.query_one("#sidebar", NodePanel).set_nodes(nodes)
                case MessageEvent(
                    sender_id=sender,
                    text=text,
                    timestamp=ts,
                    packet_id=pid,
                    reply_id=rid,
                    dest=dest,
                ):
                    quote = self._quote_for(rid)
                    self._recent.append((pid, sender, text))
                    self._write_message(
                        sender,
                        text,
                        ts=ts,
                        quote=quote,
                        packet_id=pid,
                        dm=bool(dest),
                    )
                    if self.bot is not None:
                        self.bot.observe(
                            sender,
                            text,
                            nodes=list(self.nodes.values()),
                            packet_id=pid,
                            dm=bool(dest),
                        )
                case StatusEvent(text=text):
                    self._set_status(text)

    @on(Input.Submitted)
    async def _on_send(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text:
            return
        event.input.value = ""
        if text.startswith("/"):
            await self._handle_command(text)
            return
        target = self._consume_reply()
        quote = reply_to = None
        if target is not None:
            quote = (self._sender_name(target.sender_id), target.text)
            reply_to = target.packet_id
        line = self._write_message(
            self.my_id, text, own=True, dest=self._dm_target, quote=quote
        )
        self._set_status("sending...")
        pid = await self.backend.send(
            text, dest=self._dm_target, reply_to=reply_to
        )
        line.packet_id = pid
        self._recent.append((pid, self.my_id, text))

    async def _handle_command(self, text: str) -> None:
        parts = text.split()
        cmd = parts[0].lower()
        if cmd == "/bot":
            if self.bot is None:
                self._write_system("no bot configured")
                return
            sub = parts[1].lower() if len(parts) > 1 else "status"
            if sub == "on":
                self.bot.set_enabled(True)
                self._write_system("bot enabled")
            elif sub == "off":
                self.bot.set_enabled(False)
                self._write_system("bot disabled")
            else:
                state = "on" if self.bot.enabled else "off"
                ai = "on" if self.bot.ai_enabled else "off"
                self._write_system(f"bot is {state}, ai is {ai}")
            self._update_botstate()
        elif cmd == "/msg":
            if len(parts) < 3:
                self._write_system("usage: /msg <node> <text>")
                return
            dest = self._resolve_node(parts[1])
            if dest is None:
                self._write_system(f"unknown node: {parts[1]}")
                return
            dm_text = " ".join(parts[2:])
            self._write_message(self.my_id, dm_text, own=True, dest=dest)
            self._set_status(f"dm → {self._sender_name(dest)}")
            await self.backend.send(dm_text, dest=dest)
        elif cmd == "/reply":
            if len(parts) < 3:
                self._write_system("usage: /reply <n|user> <text>")
                return
            rec = self._find_reply_target(parts[1])
            if rec is None:
                self._write_system(f"nothing to reply to for '{parts[1]}'")
                return
            pid, sender, orig = rec
            reply_text = " ".join(parts[2:])
            quote = (self._sender_name(sender), orig)
            line = self._write_message(
                self.my_id, reply_text, own=True, quote=quote
            )
            self._set_status("sending...")
            new_pid = await self.backend.send(reply_text, reply_to=pid)
            line.packet_id = new_pid
            self._recent.append((new_pid, self.my_id, reply_text))
        elif cmd == "/help":
            self.push_screen(HelpScreen(self.bot))
        elif cmd == "/quit":
            await self.action_quit()
        elif self.bot is not None and self.bot.handles(text):
            # bot commands go to the channel (or the peer, on a DM tab)
            # like a normal message; a bot answers them on-mesh. Own
            # sends never come back through observe(), so broadcast
            # commands are dispatched to our own bot locally too.
            self._write_message(self.my_id, text, own=True, dest=self._dm_target)
            self._set_status("sending...")
            pid = await self.backend.send(text, dest=self._dm_target)
            self._recent.append((pid, self.my_id, text))
            if self._dm_target is None:
                self.bot.local_command(
                    text, nodes=list(self.nodes.values()), packet_id=pid
                )
        else:
            self._write_system(f"unknown command: {cmd}")

    async def action_quit(self) -> None:
        if self.bot is not None:
            await self.bot.stop()
        await self.backend.stop()
        if self._history_logger is not None:
            self._history_logger.close()
        self.exit()

    async def action_toggle_bot(self) -> None:
        if self.bot is None:
            self._write_system("no bot configured")
            return
        self.bot.set_enabled(not self.bot.enabled)
        state = "enabled" if self.bot.enabled else "disabled"
        self._write_system(f"bot {state}")
        self._update_botstate()

    def _sender_name(self, node_id: str) -> str:
        node = self.nodes.get(node_id)
        return node.long_name if node else node_id

    def _resolve_node(self, name: str) -> str | None:
        """Resolve a node id, long name, or short name to a node id."""
        low = name.lower()
        for node in self.nodes.values():
            if low in (
                node.node_id.lower(),
                node.long_name.lower(),
                node.short_name.lower(),
            ):
                return node.node_id
        return name if name.startswith("!") else None

    def _find_reply_target(
        self, arg: str
    ) -> tuple[int | None, str, str] | None:
        """Pick the message a /reply refers to: an index counting back from
        the latest message (1 = most recent) or a user's most recent."""
        if arg.isdigit():
            n = int(arg)
            if 1 <= n <= len(self._recent):
                return self._recent[-n]
            return None
        node_id = self._resolve_node(arg)
        for rec in reversed(self._recent):
            if rec[1] == node_id:
                return rec
        return None

    def _quote_for(self, reply_id: int | None) -> tuple[str, str] | None:
        """Resolve a reply-to packet id to (sender name, text)."""
        if reply_id is None:
            return None
        for pid, sender, text in self._recent:
            if pid is not None and pid == reply_id:
                return self._sender_name(sender), text
        return None

    def _add_line(self, scroll: VerticalScroll, line: ChatLine) -> None:
        if not scroll.is_running:
            # a freshly-created DM pane mounts asynchronously; queue its
            # lines until the scroll is attached
            pending = self._pending.setdefault(scroll, [])
            pending.append(line)
            if len(pending) == 1:
                self.call_after_refresh(self._flush_lines, scroll)
            return
        while len(scroll.children) >= MAX_CHAT_LINES:
            scroll.children[0].remove()
        scroll.mount(line)
        # settle at the bottom once the new line is laid out
        scroll.scroll_end(animate=False)
        self.call_after_refresh(scroll.scroll_end, animate=False)

    def _flush_lines(self, scroll: VerticalScroll) -> None:
        if scroll.is_running:
            for line in self._pending.pop(scroll, []):
                self._add_line(scroll, line)
        else:
            self.call_after_refresh(self._flush_lines, scroll)

    @staticmethod
    def _dm_pane_id(node_id: str) -> str:
        return "dm-" + node_id.lstrip("!")

    def _active_pane_id(self) -> str:
        pane = self.query_one(TabbedContent).active_pane
        return pane.id if pane is not None else "tab-main"

    def _ensure_dm_pane(self, node_id: str) -> str:
        """Create a DM tab for node_id if needed; return its pane id."""
        pane_id = self._dm_pane_id(node_id)
        if pane_id not in self._dm_peers:
            self._dm_peers[pane_id] = node_id
            self._tab_labels[pane_id] = self._sender_name(node_id)
            scroll = VerticalScroll()
            self._scrolls[pane_id] = scroll
            self._pane_awaits[pane_id] = self.query_one(TabbedContent).add_pane(
                TabPane(self._tab_labels[pane_id], scroll, id=pane_id)
            )
        return pane_id

    def _mark_unread(self, pane_id: str) -> None:
        if pane_id in self._unread:
            return
        self._unread.add(pane_id)
        self._refresh_tab_label(pane_id)

    def _refresh_tab_label(self, pane_id: str) -> None:
        base = self._tab_labels.get(pane_id)
        if base is None:
            return
        prefix = "• " if pane_id in self._unread else ""
        self.query_one(TabbedContent).get_tab(pane_id).label = prefix + base

    def _sync_input_placeholder(self) -> None:
        input_ = self.query_one("#input", Input)
        input_.placeholder = (
            f"dm → {self._sender_name(self._dm_target)} (esc exits)"
            if self._dm_target
            else f"message #{self.channel_name}"
        )

    def _start_reply(self, line: ChatLine) -> None:
        if self._reply_target is line:
            self._cancel_reply()
            return
        self._cancel_reply()
        self._reply_target = line
        line.add_class("reply-target")
        name = self._sender_name(line.sender_id)
        self._set_status(f"↳ {name}: {line.text[:40]} (esc cancels)")
        self.query_one("#input", Input).focus()

    def _cancel_reply(self) -> None:
        if self._reply_target is not None:
            self._reply_target.remove_class("reply-target")
            self._reply_target = None
            self._set_status("")

    def _consume_reply(self) -> ChatLine | None:
        line = self._reply_target
        if line is not None:
            self._reply_target = None
            line.remove_class("reply-target")
        return line

    def _start_dm(self, node_id: str) -> None:
        if node_id == self.my_id:
            return
        if self._dm_target == node_id:
            self.query_one(TabbedContent).active = "tab-main"  # toggle off
            return
        asyncio.create_task(self._open_dm(node_id))

    async def _open_dm(self, node_id: str) -> None:
        pane_id = self._ensure_dm_pane(node_id)
        awaitable = self._pane_awaits.pop(pane_id, None)
        if awaitable is not None:
            await awaitable
        self.query_one(TabbedContent).active = pane_id
        self.query_one("#input", Input).focus()

    async def action_close_dm(self) -> None:
        if self._dm_target is None:
            return
        tabbed = self.query_one(TabbedContent)
        pane_id = self._dm_pane_id(self._dm_target)
        tabbed.active = "tab-main"
        self._dm_peers.pop(pane_id, None)
        self._scrolls.pop(pane_id, None)
        self._tab_labels.pop(pane_id, None)
        self._pane_awaits.pop(pane_id, None)
        self._unread.discard(pane_id)
        await tabbed.remove_pane(pane_id)

    @on(TabbedContent.TabActivated)
    def _on_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        pane_id = self._active_pane_id()
        self._dm_target = self._dm_peers.get(pane_id)
        self._unread.discard(pane_id)
        self._refresh_tab_label(pane_id)
        self.query_one("#sidebar", NodePanel)._mark_dm(self._dm_target)
        self._sync_input_placeholder()
        if self._dm_target is not None:
            self._set_status(f"dm → {self._sender_name(self._dm_target)}")
        self.query_one("#input", Input).focus()

    async def action_cancel_pending(self) -> None:
        self._cancel_reply()
        if self._dm_target is not None:
            self.query_one(TabbedContent).active = "tab-main"

    def _write_message(
        self,
        sender_id: str,
        text: str,
        *,
        own: bool = False,
        ts: float | None = None,
        dest: str | None = None,
        quote: tuple[str, str] | None = None,
        packet_id: int | None = None,
        dm: bool = False,
    ) -> ChatLine:
        name = (
            f"you→{self._sender_name(dest)}"
            if dest
            else f"{self._sender_name(sender_id)}→you" if dm
            else "you" if own else self._sender_name(sender_id)
        )
        if own and dest:
            pane_id = self._ensure_dm_pane(dest)
        elif dm and not own and sender_id:
            pane_id = self._ensure_dm_pane(sender_id)
        else:
            pane_id = "tab-main"
        scroll = self._scrolls[pane_id]
        when = datetime.fromtimestamp(ts or time.time())
        stamp = when.strftime("%H:%M")
        if quote is not None:
            qname, qtext = quote
            qline = f"↳ {qname}: {qtext[:60]}"
            self.history.append(f"{stamp} {qline}")
            if self._history_logger is not None:
                self._history_logger.write(f"{when:%Y-%m-%d %H:%M} {qline}")
            self._add_line(
                scroll,
                ChatLine(f"{stamp} {qline}", markup=False, classes="quote"),
            )
        self.history.append(f"{stamp} <{name}> {text}")
        if self._history_logger is not None:
            self._history_logger.write(f"{when:%Y-%m-%d %H:%M} <{name}> {text}")
        line = ChatLine(
            f"[dim]{stamp}[/] [bold cyan]{escape(name)}[/] {escape(text)}",
            packet_id=packet_id,
            sender_id=sender_id,
            text=text,
        )
        self._add_line(scroll, line)
        if pane_id != self._active_pane_id() and not own:
            self._mark_unread(pane_id)
        return line

    async def _bot_send(
        self,
        text: str,
        dest: str | None = None,
        reply_to: int | None = None,
    ) -> None:
        quote = self._quote_for(reply_to)
        line = self._write_message(
            self.my_id, text, own=True, dest=dest, quote=quote
        )
        status = f"bot dm → {self._sender_name(dest)}" if dest else "bot sent"
        self._set_status(status)
        pid = await self.backend.send(text, dest=dest, reply_to=reply_to)
        line.packet_id = pid
        self._recent.append((pid, self.my_id, text))

    def _write_system(self, text: str) -> None:
        when = datetime.now()
        stamp = when.strftime("%H:%M")
        self.history.append(f"{stamp} -- {text}")
        if self._history_logger is not None:
            self._history_logger.write(f"{when:%Y-%m-%d %H:%M} -- {text}")
        self._add_line(
            self._scrolls[self._active_pane_id()],
            ChatLine(f"{stamp} -- {text}", markup=False, classes="sys"),
        )

    def _set_status(self, text: str) -> None:
        self.query_one("#status", Static).update(text)

    def _update_botstate(self) -> None:
        on = self.bot is not None and self.bot.enabled
        w = self.query_one("#botstate", Static)
        w.update("bot:on" if on else "bot:off")
        w.set_class(on, "on")
        w.set_class(not on, "off")
