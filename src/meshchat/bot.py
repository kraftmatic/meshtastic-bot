"""BotEngine: optional automation that keeps the channel lively.

Runs inside meshChat only. Behavior defaults come from the [bot] section
of ~/.config/sendtomesh/config.toml; toggled at runtime with /bot on|off.

Example config:

    [bot]
    enabled = false
    tag = "[bot]"
    interval_seconds = 1800
    jitter_seconds = 300
    reply_chance = 0.25
    cooldown_seconds = 60
    global_gap_seconds = 10
    messages = ["mesh check-in — anyone around?", "listening on longfast"]

    [[bot.triggers]]
    match = "ping"
    reply = "pong"

    [[bot.triggers]]
    match = "test"
    reply = ["loud and clear", "reading you fine"]
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime

from .events import NodeSnapshot

QUIET_MSG = "channel quiet for {span} — say 'bot' to start the chatbot"
AI_IDLE_MSG = "ai chatbot idled out — address me with 'bot' to re-enable"

DEFAULT_TRIGGERS: dict[str, "Reply"] = {
    "ping": "pong",
    "test": "loud and clear",
    "meshbot": "yep, still here",
}

AMBIENT_REPLIES = [
    "copy that, {name}",
    "heard, {name}",
    "interesting",
    "same here, {name}",
    "roger",
]


def _norm(text: str) -> str:
    """Lowercase and collapse non-word chars to single spaces for matching."""
    return re.sub(r"[^\w]+", " ", text.lower()).strip()


def _ago(ts: float) -> str:
    delta = max(0, int(time.time() - ts))
    if delta < 60:
        return f"{delta}s ago"
    if delta < 3600:
        return f"{delta // 60}m ago"
    return f"{delta // 3600}h ago"


@dataclass
class ChatContext:
    """Everything a dynamic responder can see about an incoming message."""

    sender_id: str
    text: str
    nodes: list[NodeSnapshot]
    now: datetime = field(default_factory=datetime.now)

    @property
    def sender_name(self) -> str:
        for node in self.nodes:
            if node.node_id == self.sender_id:
                return node.long_name
        return self.sender_id


# A trigger reply may be: a string, a list of strings (random pick), or a
# callable that builds the response from the incoming message context.
Reply = str | list[str] | Callable[[ChatContext], str]


def _resp_time(ctx: ChatContext) -> str:
    return f"it's {ctx.now:%H:%M} here"


def _resp_nodes(ctx: ChatContext) -> str:
    if not ctx.nodes:
        return "I don't see any nodes yet"
    top = sorted(ctx.nodes, key=lambda n: n.last_heard, reverse=True)[:5]
    names = ", ".join(n.long_name for n in top)
    return f"{len(ctx.nodes)} nodes heard: {names}"


def _resp_last_heard(ctx: ChatContext) -> str:
    if not ctx.nodes:
        return "no nodes heard yet"
    newest = max(ctx.nodes, key=lambda n: n.last_heard)
    return f"last heard: {newest.long_name} {_ago(newest.last_heard)}"


def _resp_help(ctx: ChatContext) -> str:
    return "try: ping, test, weather, time, who, nodes, last heard, help"


DYNAMIC_TRIGGERS: dict[str, Callable[[ChatContext], str]] = {
    "time": _resp_time,
    "who": _resp_nodes,
    "nodes": _resp_nodes,
    "who is online": _resp_nodes,
    "last heard": _resp_last_heard,
    "help": _resp_help,
}


class BotEngine:
    def __init__(
        self,
        cfg: dict | None = None,
        *,
        reply_delay: tuple[float, float] = (1.0, 4.0),
        llm=None,
        state_path=None,
    ) -> None:
        cfg = cfg or {}
        self.enabled = bool(cfg.get("enabled", False))
        self.tag = cfg.get("tag", "[bot]")
        self.interval = float(cfg.get("interval_seconds", 1800))
        self.jitter = float(cfg.get("jitter_seconds", 300))
        self.reply_chance = float(cfg.get("reply_chance", 0.25))
        self.cooldown = float(cfg.get("cooldown_seconds", 60))
        self.directed_cooldown = float(cfg.get("directed_cooldown_seconds", 20))
        self.address_names = {
            _norm(n) for n in cfg.get("address_names", ["bot", "meshbot"])
        }
        self.global_gap = float(cfg.get("global_gap_seconds", 10))
        self.ai_idle = float(cfg.get("ai_idle_seconds", 300))
        self.triggers: dict[str, Reply] = {
            _norm(k): v for k, v in DEFAULT_TRIGGERS.items()
        }
        self.triggers.update({_norm(k): v for k, v in DYNAMIC_TRIGGERS.items()})
        for trigger in cfg.get("triggers", []):
            self.triggers[_norm(str(trigger["match"]))] = trigger["reply"]

        self._reply_delay = reply_delay
        self._send: Callable[[str, str | None], Awaitable[None]] | None = None

        from .llm import LLMClient

        llm_cfg = cfg.get("llm", {})
        self.llm = llm or LLMClient.from_config(llm_cfg)
        self.ai_enabled = bool(llm_cfg.get("enabled", False)) and self.llm is not None
        self._notify: Callable[[str], None] | None = None
        self.my_id: str | None = None
        self._last_send = 0.0
        self._last_reply: dict[str, float] = {}
        self._tasks: set[asyncio.Task] = set()
        self._periodic_task: asyncio.Task | None = None
        self._state_path = state_path
        self._last_traffic = self._load_traffic()  # epoch seconds; persists
        self._last_ai_use = time.monotonic()

    def _load_traffic(self) -> float:
        if self._state_path is not None:
            try:
                data = json.loads(self._state_path.read_text())
                return float(data["last_traffic"])
            except Exception:
                pass
        return time.time()

    def _save_traffic(self) -> None:
        if self._state_path is None:
            return
        try:
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"last_traffic": self._last_traffic}))
            tmp.replace(self._state_path)
        except OSError:
            pass

    def wire(
        self,
        send: Callable[[str, str | None], Awaitable[None]],
        notify: Callable[[str], None] | None = None,
    ) -> None:
        self._send = send
        self._notify = notify

    def _note(self, text: str) -> None:
        if self._notify is not None:
            self._notify(text)

    async def start(self) -> None:
        if self.enabled:
            self._start_periodic()

    async def stop(self) -> None:
        if self._periodic_task is not None:
            self._periodic_task.cancel()
            self._periodic_task = None
        for task in self._tasks:
            task.cancel()

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
        if on:
            self._start_periodic()
        elif self._periodic_task is not None:
            self._periodic_task.cancel()
            self._periodic_task = None

    def set_ai_enabled(self, on: bool) -> None:
        self.ai_enabled = on and self.llm is not None
        self._last_ai_use = time.monotonic()

    def observe(
        self,
        sender_id: str,
        text: str,
        nodes: list[NodeSnapshot] | None = None,
    ) -> None:
        """Inspect an incoming channel message and maybe reply."""
        if self._send is None or sender_id == self.my_id:
            return
        now = time.monotonic()
        self._last_traffic = time.time()
        self._save_traffic()
        if not self.enabled:
            return
        if now - self._last_send < self.global_gap:
            return
        directed = bool(self.address_names & set(_norm(text).split()))
        cooldown = self.directed_cooldown if directed else self.cooldown
        if now - self._last_reply.get(sender_id, 0) < cooldown:
            return
        ctx = ChatContext(sender_id=sender_id, text=text, nodes=nodes or [])
        if directed and not self.ai_enabled and self.llm is not None:
            self.set_ai_enabled(True)
            self._note("ai enabled — 'bot' addressed")
        if text.strip().lower() in ("/help", "help"):
            self._last_reply[sender_id] = now
            self._last_send = now
            self._schedule(self._help_text(), dest=sender_id)
            return
        reply = self._match(ctx)
        if reply is None:
            if not directed and random.random() >= self.reply_chance:
                return
            if self.ai_enabled and self.llm is not None:
                self._last_reply[sender_id] = now
                self._last_send = now
                self._schedule_llm(ctx)
                return
            reply = random.choice(AMBIENT_REPLIES)
        self._last_reply[sender_id] = now
        self._last_send = now
        self._schedule(reply.replace("{name}", ctx.sender_name))

    def _match(self, ctx: ChatContext) -> str | None:
        haystack = f" {_norm(ctx.text)} "
        for key, reply in self.triggers.items():
            if f" {key} " in haystack:
                if callable(reply):
                    return reply(ctx)
                if isinstance(reply, list):
                    return random.choice(reply)
                return reply
        return None

    def _help_text(self) -> str:
        cmds = ", ".join(sorted(self.triggers))
        return f"commands I respond to: {cmds} — or address me with 'bot' to ask anything"

    def _schedule(self, reply: str, dest: str | None = None) -> None:
        assert self._send is not None
        task = asyncio.create_task(self._delayed_send(reply, dest))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _schedule_llm(self, ctx: ChatContext) -> None:
        assert self._send is not None
        task = asyncio.create_task(self._llm_reply(ctx))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _llm_reply(self, ctx: ChatContext) -> None:
        assert self._send is not None and self.llm is not None
        await asyncio.sleep(random.uniform(*self._reply_delay))
        text = await self.llm.reply(ctx)
        self._last_ai_use = time.monotonic()
        if not text:
            self._note(f"llm failed ({self.llm.last_error}) — canned reply sent")
            text = random.choice(AMBIENT_REPLIES).replace("{name}", ctx.sender_name)
        await self._send(self._format(text), None)

    async def _delayed_send(self, reply: str, dest: str | None = None) -> None:
        assert self._send is not None
        await asyncio.sleep(random.uniform(*self._reply_delay))
        await self._send(self._format(reply), dest)

    def _quiet_text(self) -> str:
        elapsed = max(0, int(time.time() - self._last_traffic)) // 60
        days, rem = divmod(elapsed, 1440)
        hours, mins = divmod(rem, 60)
        p = lambda n, w: f"{n} {w}{'' if n == 1 else 's'}"
        span = f"{p(days, 'day')}, {p(hours, 'hour')}, and {p(mins, 'minute')}"
        return QUIET_MSG.format(span=span)

    async def _periodic(self) -> None:
        assert self._send is not None
        # ticks faster than the send interval so ai-idle checks stay timely;
        # first quiet message fires immediately
        tick = min(30.0, max(self.interval, 0.05))
        quiet_due = time.monotonic()
        while True:
            now = time.monotonic()
            if self.ai_enabled:
                if now - self._last_ai_use >= self.ai_idle:
                    self.ai_enabled = False
                    self._last_send = now
                    await self._send(self._format(AI_IDLE_MSG))
                    quiet_due = now + self.interval
            elif now >= quiet_due:
                self._last_send = now
                await self._send(self._format(self._quiet_text()))
                quiet_due = now + self.interval + random.uniform(0, self.jitter)
            await asyncio.sleep(tick)

    def _start_periodic(self) -> None:
        if self._send is not None and self._periodic_task is None:
            self._periodic_task = asyncio.create_task(self._periodic())

    def _format(self, text: str) -> str:
        return f"{self.tag} {text}" if self.tag else text
