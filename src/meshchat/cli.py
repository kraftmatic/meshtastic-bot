"""meshChat command line entry point."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from sendtomesh import config

from .app import ChatApp
from .bot import BotEngine
from .history import DEFAULT_HISTORY_PATH
from .mock_backend import MockBackend
from .real_backend import DEFAULT_PORT, RealBackend


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="meshChat",
        description="IRC-style terminal chat over a Meshtastic channel.",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="use the mock backend instead of a live radio",
    )
    parser.add_argument(
        "--bot",
        action="store_true",
        help="accepted for compatibility; the bot is on by default",
    )
    parser.add_argument(
        "--no-bot",
        action="store_true",
        help="disable the slash-command bot entirely",
    )
    parser.add_argument("--host", help="radio hostname/IP")
    parser.add_argument("--port", type=int, help="radio TCP port")
    parser.add_argument(
        "-c", "--channel", type=int, help="channel index (default 0 = primary)"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = config.load_file()

    if args.mock:
        backend = MockBackend(replies=True)
        channel_name = "longfast (mock)"
    else:
        host = config.resolve("host", args.host, "MESHTASTIC_HOST", config=cfg)
        if not host:
            print(
                "meshChat: no radio host. Pass --host, set MESHTASTIC_HOST, "
                "add host to config.toml, or use --mock"
            )
            return 2
        port = int(
            config.resolve("port", args.port, "MESHTASTIC_PORT", DEFAULT_PORT, cfg)
        )
        channel = int(
            config.resolve("channel", args.channel, "MESHTASTIC_CHANNEL", 0, cfg)
        )
        backend = RealBackend(host, port, channel)
        channel_name = "longfast" if channel == 0 else f"ch{channel}"

    chat_cfg = cfg.get("chat", {})
    history_path = Path(
        chat_cfg.get("file", str(DEFAULT_HISTORY_PATH))
    ).expanduser()
    history_replay = int(chat_cfg.get("lines", 200))

    # seen times, names, and hug counts persist next to history.log;
    # the bot is on by default (bot.enabled=false or --no-bot opt out)
    bot = (
        None
        if args.no_bot
        else BotEngine(
            cfg.get("bot"), state_path=history_path.parent / "bot_state.json"
        )
    )

    app = ChatApp(
        backend,
        channel_name=channel_name,
        channel_index=channel,
        bot=bot,
        history_path=history_path,
        history_replay=history_replay,
    )
    try:
        app.run()
    finally:
        try:
            asyncio.run(backend.stop())
        except RuntimeError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
