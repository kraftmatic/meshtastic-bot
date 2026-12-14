"""sendToMesh command line entry point."""

from __future__ import annotations

import argparse
import sys

from . import config, radio


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sendToMesh",
        description="Send a text message to a Meshtastic mesh via a radio's TCP interface.",
    )
    parser.add_argument("-m", "--message", required=True, help="message text to send")
    parser.add_argument(
        "--host", help="radio hostname/IP (or set MESHTASTIC_HOST / config.toml)"
    )
    parser.add_argument(
        "--port", type=int, help=f"radio TCP port (default {radio.DEFAULT_PORT})"
    )
    parser.add_argument(
        "-c",
        "--channel",
        type=int,
        help="channel index (default 0 = primary channel, normally LongFast)",
    )
    parser.add_argument(
        "-d",
        "--dest",
        help="destination node (default: broadcast to channel)",
    )
    parser.add_argument(
        "--no-ack",
        action="store_true",
        help="don't request or wait for a delivery ack",
    )
    parser.add_argument(
        "--ack-timeout",
        type=float,
        help="seconds to wait for an ack (default 20)",
    )
    parser.add_argument(
        "--connect-timeout",
        type=float,
        help="seconds to wait for the TCP connection (default 10)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = config.load_file()

    host = config.resolve(
        "host", args.host, "MESHTASTIC_HOST", config=cfg
    )
    if not host:
        print(
            "sendToMesh: no radio host specified. Pass --host, set "
            "MESHTASTIC_HOST, or add host to ~/.config/sendtomesh/config.toml",
            file=sys.stderr,
        )
        return 2

    port = int(
        config.resolve(
            "port", args.port, "MESHTASTIC_PORT", radio.DEFAULT_PORT, cfg
        )
    )
    channel = int(
        config.resolve(
            "channel", args.channel, "MESHTASTIC_CHANNEL", 0, cfg
        )
    )
    ack_timeout = args.ack_timeout or float(cfg.get("ack_timeout", 20.0))
    connect_timeout = args.connect_timeout or float(cfg.get("connect_timeout", 10.0))
    want_ack = not args.no_ack

    if args.dest:
        print("sendToMesh: --dest is not supported yet", file=sys.stderr)
        return 2

    try:
        outcome = radio.send_message(
            host,
            args.message,
            port=port,
            channel_index=channel,
            want_ack=want_ack,
            ack_timeout=ack_timeout,
            connect_timeout=connect_timeout,
        )
    except radio.RadioError as exc:
        print(f"sendToMesh: {exc}", file=sys.stderr)
        return 1

    match outcome.result:
        case radio.Result.SENT:
            print(f"sent (no ack requested) [packet {outcome.packet_id}]")
            return 0
        case radio.Result.ACKED:
            print(f"delivered [packet {outcome.packet_id}]")
            return 0
        case radio.Result.NAKED:
            print(
                f"sendToMesh: nak received: {outcome.reason} "
                f"[packet {outcome.packet_id}]",
                file=sys.stderr,
            )
            return 1
        case radio.Result.TIMEOUT:
            print(
                f"sendToMesh: sent but no ack within {ack_timeout}s "
                f"[packet {outcome.packet_id}]",
                file=sys.stderr,
            )
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
