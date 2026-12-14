"""meshChat: IRC-style terminal chat over a Meshtastic channel."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from pathlib import Path

from rich.markup import escape
from textual import on
from textual.app import App, ComposeResult
from textual.containers import Horizontal
from textual.widgets import Footer, Header, Input, RichLog, Static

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


class NodePanel(Static):
    """Right sidebar listing known nodes."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__("no nodes yet", *args, **kwargs)
        self.lines: list[str] = []

    def set_nodes(self, nodes: list[NodeSnapshot]) -> None:
        lines = [f"[bold]{len(nodes)} nodes[/]"]
        for node in sorted(nodes, key=lambda n: n.last_heard, reverse=True):
            lines.append(
                f"[bold cyan]{node.short_name}[/] {escape(node.long_name)}"
                f" [dim]{_ago(node.last_heard)}[/]"
            )
        self.lines = lines
        self.update("\n".join(lines))


class ChatApp(App):
    TITLE = "meshChat"
    BINDINGS = [
        ("ctrl+q", "quit", "quit"),
        ("ctrl+b", "toggle_bot", "/bot on|off"),
        ("ctrl+g", "toggle_ai", "ai on|off"),
    ]

    CSS = """
    #body {
        height: 1fr;
    }
    #chat {
        width: 3fr;
        border: solid $primary;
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
        self._history_path = history_path
        self._history_replay = history_replay
        self._history_logger: HistoryLogger | None = None
        self._consumer_task: asyncio.Task | None = None

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="body"):
            yield RichLog(id="chat", markup=True, wrap=True, auto_scroll=True)
            yield NodePanel(id="sidebar")
        with Horizontal(id="compose"):
            yield Input(placeholder=f"message #{self.channel_name}", id="input")
            yield Static("starting...", id="status")
        yield Footer()

    async def on_mount(self) -> None:
        self.query_one("#input", Input).focus()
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
        log = self.query_one("#chat", RichLog)
        for line in load_history(self._history_path, self._history_replay):
            self.history.append(line)
            log.write(f"[dim]{escape(line)}[/]")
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
                case MessageEvent(sender_id=sender, text=text, timestamp=ts):
                    self._write_message(sender, text, ts=ts)
                    if self.bot is not None:
                        self.bot.observe(
                            sender, text, nodes=list(self.nodes.values())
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
        self._write_message(self.my_id, text, own=True)
        self._set_status("sending...")
        await self.backend.send(text)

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
        elif cmd == "/quit":
            await self.action_quit()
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

    async def action_toggle_ai(self) -> None:
        if self.bot is None or self.bot.llm is None:
            self._write_system("no ai configured")
            return
        self.bot.set_ai_enabled(not self.bot.ai_enabled)
        state = "enabled" if self.bot.ai_enabled else "disabled"
        self._write_system(f"ai {state}")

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

    def _write_message(
        self,
        sender_id: str,
        text: str,
        *,
        own: bool = False,
        ts: float | None = None,
        dest: str | None = None,
    ) -> None:
        name = (
            f"you→{self._sender_name(dest)}"
            if dest
            else "you" if own else self._sender_name(sender_id)
        )
        when = datetime.fromtimestamp(ts or time.time())
        stamp = when.strftime("%H:%M")
        self.history.append(f"{stamp} <{name}> {text}")
        if self._history_logger is not None:
            self._history_logger.write(f"{when:%Y-%m-%d %H:%M} <{name}> {text}")
        self.query_one("#chat", RichLog).write(
            f"[dim]{stamp}[/] [bold cyan]{escape(name)}[/] {escape(text)}"
        )

    async def _bot_send(self, text: str, dest: str | None = None) -> None:
        self._write_message(self.my_id, text, own=True, dest=dest)
        status = f"bot dm → {self._sender_name(dest)}" if dest else "bot sent"
        self._set_status(status)
        await self.backend.send(text, dest=dest)

    def _write_system(self, text: str) -> None:
        when = datetime.now()
        stamp = when.strftime("%H:%M")
        self.history.append(f"{stamp} -- {text}")
        if self._history_logger is not None:
            self._history_logger.write(f"{when:%Y-%m-%d %H:%M} -- {text}")
        self.query_one("#chat", RichLog).write(
            f"[dim]{stamp}[/] [italic dim]-- {escape(text)}[/]"
        )

    def _set_status(self, text: str) -> None:
        self.query_one("#status", Static).update(text)
