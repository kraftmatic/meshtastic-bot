"""BotEngine: a slash-command chatbot for the mesh channel.

Runs inside meshChat only. The bot never speaks on its own — it only
answers /command messages from channel users. Behavior defaults come from
the [bot] section of ~/.config/sendtomesh/config.toml; toggled at runtime
with /bot on|off.

Built-in commands:

    /ping  /test            canned replies
    /time                   bot's local time
    /uptime                 how long the bot has been running
    /who  /nodes            node count and recently heard names
    /lastseen [user]        last 10 message senders, or when <user> last spoke
    /hug <user>             virtual hug; per-user counts persist
    /hugs                   hug leaderboard
    /roll [NdM]             dice roll (e.g. /roll 2d6, default d6)
    /8ball <question>       magic 8-ball
    /ask <question>         LLM reply (needs [bot.llm] config)
    /fact                   LLM-generated fact of the moment (needs [bot.llm])
    /help                   command list, sent by DM

Custom [[bot.triggers]] entries work the same way: match = "foo" answers
/foo, and reply may be a string, a list of strings (random pick), or a
callable taking a ChatContext.

Example config:

    [bot]
    enabled = false
    tag = "[bot]"
    cooldown_seconds = 5        # per-sender command cooldown
    global_gap_seconds = 2      # minimum gap between any two bot sends

    [[bot.triggers]]
    match = "test"
    reply = ["loud and clear", "reading you fine"]
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import random
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .events import NodeSnapshot

SEEN_LIMIT = 10
HUG_BOARD_LIMIT = 5
LIST_REPLY_MAX = 200  # mesh messages cap out around ~230 bytes

DEFAULT_COMMANDS: dict[str, "Reply"] = {
    "ping": "pong",
    "test": "loud and clear",
    "meshbot": "yep, still here",
}

EIGHT_BALL = [
    "it is certain",
    "without a doubt",
    "most likely",
    "signs point to yes",
    "yes",
    "absolutely",
    "reply hazy, try again",
    "ask again later",
    "cannot predict now",
    "don't count on it",
    "no",
    "outlook not so good",
    "very doubtful",
]

_DICE_RE = re.compile(r"^(\d{1,3})?d(\d{1,5})$", re.IGNORECASE)
MAX_DICE = 20
MAX_SIDES = 1000

# sentinels a command responder can return to route the ctx through the LLM
_LLM = object()    # ctx.args -> llm.reply(ctx)
_SPARK = object()  # -> llm.spark()


def _norm(text: str) -> str:
    """Lowercase and collapse non-word chars to single spaces for matching."""
    return re.sub(r"[^\w]+", " ", text.lower()).strip()


def _ago(ts: float) -> str:
    delta = max(0, int(time.time() - ts))
    if delta < 60:
        return f"{delta}s ago"
    if delta < 3600:
        return f"{delta // 60}m ago"
    if delta < 86400:
        return f"{delta // 3600}h ago"
    return f"{delta // 86400}d ago"


def _ago_short(ts: float) -> str:
    delta = max(0, int(time.time() - ts))
    if delta < 60:
        return f"{delta}s"
    if delta < 3600:
        return f"{delta // 60}m"
    if delta < 86400:
        return f"{delta // 3600}h"
    return f"{delta // 86400}d"


def _span(seconds: float) -> str:
    delta = max(0, int(seconds))
    if delta < 60:
        return f"{delta}s"
    if delta < 3600:
        return f"{delta // 60}m"
    hours, mins = divmod(delta, 3600)
    return f"{hours // 24}d {hours % 24}h" if hours >= 24 else f"{hours}h {mins // 60}m"


@dataclass
class ChatContext:
    """Everything a command responder can see about an incoming message."""

    sender_id: str
    text: str
    args: str = ""
    nodes: list[NodeSnapshot] = field(default_factory=list)
    packet_id: int | None = None
    channel: int | None = None  # channel slot the command arrived on
    now: datetime = field(default_factory=datetime.now)

    @property
    def sender_name(self) -> str:
        for node in self.nodes:
            if node.node_id == self.sender_id:
                return node.long_name
        return self.sender_id


@dataclass
class ChatReply:
    """A command reply; dm=True sends it only to the invoking user."""

    text: str
    dm: bool = False


# A command's reply may be: a string, a list of strings (random pick), or a
# callable that builds the response from the incoming message context.
Reply = str | list[str] | Callable[[ChatContext], Any]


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
        self.enabled = bool(cfg.get("enabled", True))
        self.tag = cfg.get("tag", "[bot]")
        self.cooldown = float(cfg.get("cooldown_seconds", 5))
        self.global_gap = float(cfg.get("global_gap_seconds", 2))
        self.commands: dict[str, Reply] = {
            _norm(k): v for k, v in DEFAULT_COMMANDS.items()
        }
        self.commands.update(
            {
                "time": self._cmd_time,
                "uptime": self._cmd_uptime,
                "who": self._cmd_nodes,
                "nodes": self._cmd_nodes,
                "lastseen": self._cmd_lastseen,
                "seen": self._cmd_lastseen,
                "hug": self._cmd_hug,
                "hugs": self._cmd_hugs,
                "roll": self._cmd_roll,
                "dice": self._cmd_roll,
                "8ball": self._cmd_8ball,
                "fact": self._cmd_fact,
                "ask": self._cmd_ask,
                "help": self._cmd_help,
            }
        )
        for trigger in cfg.get("triggers", []):
            self.commands[_norm(str(trigger["match"]))] = trigger["reply"]

        self._reply_delay = reply_delay
        self._send: (
            Callable[[str, str | None, int | None], Awaitable[None]] | None
        ) = None
        self._notify: Callable[[str], None] | None = None

        from .llm import LLMClient

        llm_cfg = cfg.get("llm", {})
        self.llm = llm or LLMClient.from_config(llm_cfg)
        self.ai_enabled = bool(llm_cfg.get("enabled", True)) and self.llm is not None

        self.my_id: str | None = None
        self._last_send = 0.0
        self._last_reply: dict[str, float] = {}
        self._tasks: set[asyncio.Task] = set()
        self._started = time.time()
        self._state_path = state_path
        self._seen: dict[str, dict] = {}  # node_id -> {"ts": float, "name": str}
        self._names: dict[str, str] = {}  # node_id -> display name (resolved once)
        self._hugs: dict[str, int] = {}   # node_id -> hugs received
        self._load_state()

    def _load_state(self) -> None:
        if self._state_path is None:
            return
        try:
            data = json.loads(self._state_path.read_text())
        except Exception:
            return
        for nid, rec in data.get("seen", {}).items():
            self._seen[nid] = {
                "ts": float(rec.get("ts", 0)),
                "name": str(rec.get("name", nid)),
            }
        for nid, name in data.get("names", {}).items():
            self._names[nid] = str(name)
        for nid, count in data.get("hugs", {}).items():
            self._hugs[nid] = int(count)

    def _save_state(self) -> None:
        if self._state_path is None:
            return
        try:
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    {
                        "seen": self._seen,
                        "names": self._names,
                        "hugs": self._hugs,
                    }
                )
            )
            tmp.replace(self._state_path)
        except OSError:
            pass

    def wire(
        self,
        send: Callable[
            [str, str | None, int | None, int | None], Awaitable[None]
        ],
        notify: Callable[[str], None] | None = None,
    ) -> None:
        self._send = send
        self._notify = notify

    def _note(self, text: str) -> None:
        if self._notify is not None:
            self._notify(text)

    async def start(self) -> None:
        pass  # command-driven only — nothing to schedule

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()

    def set_enabled(self, on: bool) -> None:
        self.enabled = on

    def set_ai_enabled(self, on: bool) -> None:
        self.ai_enabled = on and self.llm is not None

    def handles(self, text: str) -> bool:
        """True if text is a slash command this bot would answer."""
        text = text.strip()
        if not text.startswith("/"):
            return False
        word = text[1:].split(" ", 1)[0]
        return _norm(word) in self.commands

    def observe(
        self,
        sender_id: str,
        text: str,
        nodes: list[NodeSnapshot] | None = None,
        packet_id: int | None = None,
        dm: bool = False,
        channel: int = 0,
    ) -> None:
        """Track the sender and answer if the message is a command."""
        if self._send is None or sender_id == self.my_id:
            return
        self._record_seen(sender_id, nodes)
        self._maybe_reply(sender_id, text, nodes or [], packet_id, dm, channel)

    def local_command(
        self,
        text: str,
        nodes: list[NodeSnapshot] | None = None,
        packet_id: int | None = None,
        channel: int | None = None,
    ) -> None:
        """Answer a slash command typed by the meshChat operator.

        Own sends never arrive back through observe(), so commands the
        operator sends to the channel are dispatched here directly.
        """
        if self._send is None:
            return
        self._maybe_reply(
            self.my_id or "me", text, nodes or [], packet_id, False, channel
        )

    def _record_seen(
        self, sender_id: str, nodes: list[NodeSnapshot] | None
    ) -> None:
        name = sender_id
        for node in nodes or []:
            if node.node_id == sender_id:
                name = node.long_name
                break
        self._seen[sender_id] = {"ts": time.time(), "name": name}
        self._names[sender_id] = name
        self._save_state()

    def _maybe_reply(
        self,
        sender_id: str,
        text: str,
        nodes: list[NodeSnapshot],
        packet_id: int | None = None,
        dm: bool = False,
        channel: int | None = None,
    ) -> None:
        if not self.enabled:
            return
        text = text.strip()
        if not text.startswith("/"):
            return
        word, _, args = text[1:].partition(" ")
        responder = self.commands.get(_norm(word))
        if responder is None:
            return
        now = time.monotonic()
        if now - self._last_send < self.global_gap:
            return
        if now - self._last_reply.get(sender_id, 0) < self.cooldown:
            return
        self._last_reply[sender_id] = now
        self._last_send = now
        ctx = ChatContext(
            sender_id=sender_id,
            text=text,
            args=args.strip(),
            nodes=nodes,
            packet_id=packet_id,
            channel=channel,
        )
        if callable(responder):
            reply = responder(ctx)
            if reply is _LLM:
                self._schedule_llm(dataclasses.replace(ctx, text=ctx.args))
                return
            if reply is _SPARK:
                self._schedule_llm(ctx, spark=True)
                return
        elif isinstance(responder, list):
            reply = random.choice(responder)
        else:
            reply = responder
        reply_dm = False
        if isinstance(reply, ChatReply):
            reply_dm = reply.dm
            reply = reply.text
        body = str(reply).replace("{name}", ctx.sender_name)
        # commands that arrived by DM get DM answers; so do dm-flagged replies
        dest = sender_id if (dm or reply_dm) else None
        self._schedule(body, dest=dest, reply_to=packet_id, channel=channel)

    # --- command responders ---

    def _cmd_time(self, ctx: ChatContext) -> str:
        return f"it's {ctx.now:%H:%M} here"

    def _cmd_uptime(self, ctx: ChatContext) -> str:
        return f"up {_span(time.time() - self._started)}"

    def _cmd_nodes(self, ctx: ChatContext) -> str:
        if not ctx.nodes:
            return "i don't see any nodes yet"
        top = sorted(ctx.nodes, key=lambda n: n.last_heard, reverse=True)[:5]
        names = ", ".join(n.long_name for n in top)
        return f"{len(ctx.nodes)} nodes heard: {names}"

    def _cmd_lastseen(self, ctx: ChatContext) -> str:
        if not ctx.args:
            if not self._seen:
                return "haven't seen anyone yet"
            recent = sorted(
                self._seen.items(), key=lambda kv: kv[1]["ts"], reverse=True
            )[:SEEN_LIMIT]
            reply = "last seen: " + ", ".join(
                f"{rec['name']} {_ago_short(rec['ts'])}" for _, rec in recent
            )
            if len(reply) > LIST_REPLY_MAX:
                reply = "last seen: " + ", ".join(
                    rec["name"] for _, rec in recent
                )
            return reply
        target = self._resolve(ctx.args, ctx)
        if target is None:
            return f"i don't know anyone named '{ctx.args}'"
        node_id, name = target
        rec = self._seen.get(node_id)
        if rec is not None:
            return f"{name} was last seen {_ago(rec['ts'])}"
        node = next((n for n in ctx.nodes if n.node_id == node_id), None)
        if node is not None and node.last_heard:
            return (
                f"no messages from {name} yet, "
                f"but their node was heard {_ago(node.last_heard)}"
            )
        return f"haven't seen a message from {name} yet"

    def _cmd_hug(self, ctx: ChatContext) -> str:
        if not ctx.args:
            return "who needs a hug? /hug <name>"
        target = self._resolve(ctx.args, ctx)
        if target is None:
            return f"i don't see '{ctx.args}' on the mesh"
        node_id, name = target
        self._names[node_id] = name
        self._hugs[node_id] = self._hugs.get(node_id, 0) + 1
        count = self._hugs[node_id]
        self._save_state()
        if node_id == ctx.sender_id:
            return (
                f"{ctx.sender_name} gives themselves a hug — "
                f"hug #{count}. everyone needs one sometimes"
            )
        return (
            f"{ctx.sender_name} sends {name} a big hug — "
            f"that's hug #{count} for {name}"
        )

    def _cmd_hugs(self, ctx: ChatContext) -> str:
        if not self._hugs:
            return "no hugs given yet — try /hug <name>"
        board = sorted(self._hugs.items(), key=lambda kv: kv[1], reverse=True)[
            :HUG_BOARD_LIMIT
        ]
        entries = ", ".join(f"{self._label(nid)} x{n}" for nid, n in board)
        return f"{sum(self._hugs.values())} hugs given — {entries}"

    def _cmd_roll(self, ctx: ChatContext) -> str:
        arg = ctx.args.lower()
        if not arg:
            count, sides = 1, 6
        else:
            m = _DICE_RE.match(arg)
            if not m:
                return "usage: /roll [NdM] — e.g. /roll 2d6 or /roll d20"
            count, sides = int(m.group(1) or 1), int(m.group(2))
            if not 1 <= count <= MAX_DICE or not 2 <= sides <= MAX_SIDES:
                return (
                    f"keep it sane: 1-{MAX_DICE} dice, "
                    f"2-{MAX_SIDES} sides"
                )
        rolls = [random.randint(1, sides) for _ in range(count)]
        if count == 1:
            return f"{ctx.sender_name} rolls a d{sides}: {rolls[0]}"
        pips = " + ".join(str(r) for r in rolls)
        return (
            f"{ctx.sender_name} rolls {count}d{sides}: {pips} = {sum(rolls)}"
        )

    def _cmd_8ball(self, ctx: ChatContext) -> str:
        if not ctx.args:
            return "ask it a question: /8ball <question>"
        return (
            f"{ctx.sender_name} shakes the 8-ball: "
            f"{random.choice(EIGHT_BALL)}"
        )

    def _cmd_fact(self, ctx: ChatContext) -> Any:
        if self.llm is None:
            return "i don't have an ai brain configured"
        if not self.ai_enabled:
            return "ai is switched off right now"
        return _SPARK

    def _cmd_ask(self, ctx: ChatContext) -> Any:
        if not ctx.args:
            return "ask me anything: /ask <question>"
        if self.llm is None:
            return "i don't have an ai brain configured"
        if not self.ai_enabled:
            return "ai is switched off right now"
        return _LLM

    def _cmd_help(self, ctx: ChatContext) -> ChatReply:
        cmds = ", ".join(f"/{c}" for c in sorted(self.commands))
        return ChatReply(f"commands i know: {cmds}", dm=True)

    # --- helpers ---

    def _resolve(
        self, arg: str, ctx: ChatContext
    ) -> tuple[str, str] | None:
        """Resolve a node id, long name, or short name to (id, name)."""
        low = arg.lower()
        for node in ctx.nodes:
            if low in (
                node.node_id.lower(),
                node.long_name.lower(),
                node.short_name.lower(),
            ):
                return node.node_id, node.long_name
        for nid, rec in self._seen.items():
            if low in (nid.lower(), rec["name"].lower()):
                return nid, rec["name"]
        for nid, name in self._names.items():
            if low in (nid.lower(), name.lower()):
                return nid, name
        return None

    def _label(self, node_id: str) -> str:
        if node_id in self._names:
            return self._names[node_id]
        rec = self._seen.get(node_id)
        return rec["name"] if rec else node_id

    def _schedule(
        self,
        reply: str,
        dest: str | None = None,
        reply_to: int | None = None,
        channel: int | None = None,
    ) -> None:
        assert self._send is not None
        task = asyncio.create_task(
            self._delayed_send(reply, dest, reply_to, channel)
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _schedule_llm(self, ctx: ChatContext, *, spark: bool = False) -> None:
        assert self._send is not None
        task = asyncio.create_task(self._llm_reply(ctx, spark))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _llm_reply(self, ctx: ChatContext, spark: bool) -> None:
        assert self._send is not None and self.llm is not None
        await asyncio.sleep(random.uniform(*self._reply_delay))
        text = await (self.llm.spark() if spark else self.llm.reply(ctx))
        if not text:
            self._note(f"llm failed ({self.llm.last_error}) — fallback sent")
            text = "sorry, my ai brain isn't responding"
        await self._send(
            self._format(text), None, ctx.packet_id, ctx.channel
        )

    async def _delayed_send(
        self,
        reply: str,
        dest: str | None = None,
        reply_to: int | None = None,
        channel: int | None = None,
    ) -> None:
        assert self._send is not None
        await asyncio.sleep(random.uniform(*self._reply_delay))
        await self._send(self._format(reply), dest, reply_to, channel)

    def _format(self, text: str) -> str:
        return f"{self.tag} {text}" if self.tag else text
