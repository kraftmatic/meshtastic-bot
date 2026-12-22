"""Backend protocol: the chat UI talks to any backend through this interface."""

from __future__ import annotations

import asyncio
from typing import Protocol

from .events import Event


class Backend(Protocol):
    async def start(self, events: asyncio.Queue[Event]) -> None:
        """Connect and begin pushing events onto the queue."""
        ...

    async def send(
        self,
        text: str,
        dest: str | None = None,
        reply_to: int | None = None,
        channel: int | None = None,
    ) -> int | None:
        """Send a text message. dest=None broadcasts to the channel;
        a node id sends a direct message. reply_to marks this as a reply
        to the given mesh packet id. channel overrides the channel slot
        (None = the backend's primary). Returns the sent packet's id."""
        ...

    async def stop(self) -> None:
        """Disconnect and release resources."""
        ...
