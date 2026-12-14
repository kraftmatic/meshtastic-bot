"""LLM responder for the bot: Groq or any OpenAI-compatible endpoint.

Configured via the [bot.llm] section of config.toml. The API key comes
from api_key there, falling back to the GROQ_API_KEY env var.
"""

from __future__ import annotations

import asyncio
import os
import random
from collections import deque
from datetime import date
from typing import TYPE_CHECKING

from openai import AsyncOpenAI

if TYPE_CHECKING:
    from .bot import ChatContext

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_MODEL = "qwen/qwen3.8-27b"  # non-reasoning; gpt-oss needs effort low|medium|high
DEFAULT_SYSTEM_PROMPT = (
    "You are a terse bot on a Meshtastic LoRa mesh radio channel. "
    "Reply in under 20 words. Plain text only: no emoji, no markdown, "
    "no newlines. Messages have a hard ~220 byte limit."
)
# {date} is replaced with today's date ("March 14") before each send
DEFAULT_SPARK_PROMPT = [
    "Today is {date}. In one line, share an interesting historical event that happened on this date.",
    "Today is {date}. In one line, mention a holiday or observance celebrated on this date.",
    "Today is {date}. In one line, name a famous song or album released on this date in the past.",
    "Today is {date}. In one line, name a notable scientist, artist, or leader born on this date.",
    "Today is {date}. In one line, share a science, space, or technology milestone from this date.",
    "Today is {date}. In one line, share a sports moment or record set on this date.",
    "Today is {date}. In one line, name a movie or TV show that premiered on this date.",
    "Today is {date}. In one line, share a quirky or little-known fact tied to this date.",
    "Share a word of the day: an interesting English word, its meaning, and where it comes from — one line.",
    "Tell a clean one-liner joke — puns and groaners welcome, bonus points for radio or tech flavor.",
]


class LLMClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        system_prompt: str,
        spark_prompt: str,
        *,
        timeout: float = 10.0,
        max_chars: int = 200,
        max_tokens: int = 512,
        reasoning_effort: str = "low",
    ) -> None:
        self._client = AsyncOpenAI(
            base_url=base_url, api_key=api_key, timeout=timeout
        )
        self.model = model
        self.system_prompt = system_prompt
        self.spark_prompt = spark_prompt
        self.max_chars = max_chars
        self.max_tokens = max_tokens
        self.reasoning_effort = reasoning_effort
        self.last_error: str | None = None
        # recent outputs, fed back into spark prompts so a stateless model
        # stops re-drawing the same facts
        self._recent: deque[str] = deque(maxlen=12)

    @classmethod
    def from_config(cls, cfg: dict) -> "LLMClient | None":
        api_key = cfg.get("api_key") or os.environ.get("GROQ_API_KEY")
        if not api_key or not cfg.get("provider"):
            return None
        return cls(
            base_url=cfg.get("base_url", DEFAULT_BASE_URL),
            api_key=api_key,
            model=cfg.get("model", DEFAULT_MODEL),
            system_prompt=cfg.get("system_prompt", DEFAULT_SYSTEM_PROMPT),
            spark_prompt=cfg.get("spark_prompt", list(DEFAULT_SPARK_PROMPT)),
            timeout=float(cfg.get("timeout", 10.0)),
            max_chars=int(cfg.get("max_chars", 200)),
            max_tokens=int(cfg.get("max_tokens", 512)),
            reasoning_effort=str(cfg.get("reasoning_effort", "low")),
        )

    async def reply(self, ctx: "ChatContext") -> str | None:
        return await self._complete(
            f'{ctx.sender_name} said on the mesh: "{ctx.text}"\nReply to them.'
        )

    async def spark(self) -> str | None:
        prompt = self.spark_prompt
        if isinstance(prompt, list):
            prompt = random.choice(prompt)
        today = date.today()
        prompt = prompt.replace("{date}", f"{today:%B} {today.day}")
        if self._recent:
            prompt += "\nDo not repeat or closely echo these already shared: " + "; ".join(
                f'"{r}"' for r in self._recent
            )
        out = await self._complete(prompt)
        if out:
            self._recent.append(out)
        return out

    async def _complete(self, user: str) -> str | None:
        for attempt in range(2):
            try:
                resp = await self._client.chat.completions.create(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": self.system_prompt},
                        {"role": "user", "content": user},
                    ],
                    # gpt-oss spends tokens on reasoning first — output is
                    # still truncated to max_chars afterward
                    max_tokens=self.max_tokens,
                    temperature=0.9,
                    extra_body={"reasoning_effort": self.reasoning_effort},
                )
                text = (resp.choices[0].message.content or "").strip()
                if not text:
                    u = resp.usage
                    rt = getattr(
                        getattr(u, "completion_tokens_details", None),
                        "reasoning_tokens",
                        None,
                    )
                    self.last_error = (
                        f"empty response (finish_reason="
                        f"{resp.choices[0].finish_reason}, "
                        f"completion_tokens={getattr(u, 'completion_tokens', None)},"
                        f" reasoning_tokens={rt})"
                    )
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                text = ""
            if text:
                self.last_error = None
                return self._truncate(text)
            if attempt == 0:
                await asyncio.sleep(1)  # transient empties usually pass on retry
        if self.last_error is None:
            self.last_error = "empty response from model"
        return None

    def _truncate(self, text: str) -> str:
        text = " ".join(text.split())  # collapse newlines/whitespace
        if len(text) <= self.max_chars:
            return text
        return text[: self.max_chars].rsplit(" ", 1)[0]
