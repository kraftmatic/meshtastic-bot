"""meshAdmin command line entry point."""

from __future__ import annotations

import argparse
import base64
import sys
import time

from sendtomesh import config

from . import admin


def _ago(ts: float) -> str:
    delta = max(0, int(time.time() - ts))
    if delta < 60:
        return f"{delta}s ago"
    if delta < 3600:
        return f"{delta // 60}m ago"
    return f"{delta // 3600}h ago"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="meshAdmin",
        description="Remotely administer a Meshtastic node through a "
        "TCP-connected radio whose public key is whitelisted on the target.",
    )
    parser.add_argument(
        "--host", help="radio hostname/IP (or set MESHTASTIC_HOST / config.toml)"
    )
    parser.add_argument(
        "--port", type=int, help=f"radio TCP port (default {admin.DEFAULT_PORT})"
    )
    parser.add_argument(
        "--connect-timeout",
        type=float,
        help="seconds to wait for the TCP connection (default 10)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        help="seconds to wait for mesh responses (default 60)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser(
        "whoami",
        help="show this radio's node id and public key (the value to "
        "whitelist in a managed node's security.admin_key)",
    )

    sub.add_parser("nodes", help="list the nodes this radio has heard")

    p = sub.add_parser("info", help="fetch a node's security config and channels")
    p.add_argument("node", help="target node id (e.g. !a1b2c3d4)")

    p = sub.add_parser("owner", help="set a node's owner name")
    p.add_argument("node")
    p.add_argument("--long", dest="long_name", help="long name")
    p.add_argument("--short", dest="short_name", help="short name (max 4 chars)")

    p = sub.add_parser("position", help="set a node's fixed position")
    p.add_argument("node")
    p.add_argument("--lat", type=float, required=True, help="latitude in degrees")
    p.add_argument("--lon", type=float, required=True, help="longitude in degrees")
    p.add_argument("--alt", type=int, default=0, help="altitude in meters")

    p = sub.add_parser("reboot", help="reboot a node")
    p.add_argument("node")
    p.add_argument("--secs", type=int, default=10, help="reboot delay (default 10)")

    return parser


def _print_security(
    security, our_pubkey: str | None, configured_pubkey: str | None
) -> None:
    print("Security config:")
    print(security)
    keys = [base64.b64encode(k).decode() for k in security.admin_key]
    if keys:
        print("admin_key entries:")
        for key in keys:
            if key == our_pubkey:
                marker = "  <- this radio"
            elif key == configured_pubkey:
                marker = "  <- configured admin key"
            else:
                marker = ""
            print(f"  {key}{marker}")
        if configured_pubkey and configured_pubkey not in keys:
            print(
                "warning: the admin key in config.toml is NOT in this "
                "device's admin_key list"
            )
    else:
        print("admin_key is empty — remote admin via key whitelist is not "
              "configured (a shared 'admin' channel may still work)")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = config.load_file()

    host = config.resolve("host", args.host, "MESHTASTIC_HOST", config=cfg)
    if not host:
        print(
            "meshAdmin: no radio host specified. Pass --host, set "
            "MESHTASTIC_HOST, or add host to ~/.config/sendtomesh/config.toml",
            file=sys.stderr,
        )
        return 2

    port = int(config.resolve("port", args.port, "MESHTASTIC_PORT", admin.DEFAULT_PORT, cfg))
    connect_timeout = args.connect_timeout or float(cfg.get("connect_timeout", 10.0))
    timeout = args.timeout or float(cfg.get("admin", {}).get("timeout", 60.0))

    try:
        iface = admin.connect(host, port, connect_timeout)
    except OSError as exc:
        print(f"meshAdmin: cannot connect to {host}:{port}: {exc}", file=sys.stderr)
        return 1

    iface._timeout.expireTimeout = timeout  # bound the lib's ack/nak waits

    try:
        configured_pubkey = cfg.get("admin", {}).get("pubkey")

        if args.command == "whoami":
            node_id, pubkey = admin.local_identity(iface)
            print(f"node id:    {node_id}")
            print(f"public key: {pubkey or 'unavailable (older firmware?)'}")
            if configured_pubkey:
                if pubkey == configured_pubkey:
                    print("matches the admin pubkey in config.toml")
                else:
                    print(
                        "does NOT match the admin pubkey in config.toml — "
                        "that key belongs to a different node"
                    )
            if pubkey:
                print(
                    "\nTo authorize this radio on a managed node, add the public "
                    "key to the node's security.admin_key list (up to 3 keys)."
                )
            admin_idx = iface.localNode._getAdminChannelIndex()
            if admin_idx:
                print(f"\nlocal 'admin' channel found at index {admin_idx}")
            return 0

        if args.command == "nodes":
            nodes = iface.nodes or {}
            for node_id, node in sorted(
                nodes.items(),
                key=lambda kv: kv[1].get("lastHeard", 0) or 0,
                reverse=True,
            ):
                user = node.get("user", {})
                hops = node.get("hopsAway")
                route = (
                    "mqtt"
                    if node.get("viaMqtt")
                    else "direct" if hops == 0 else f"{hops}h" if hops is not None else "?"
                )
                print(
                    f"{user.get('id', node_id):>10}  "
                    f"{user.get('shortName', '?'):>4}  "
                    f"{user.get('longName', node_id):<24}  "
                    f"{route:>6}  last heard {_ago(node.get('lastHeard', 0))}"
                )
            return 0

        node = admin.remote_node(iface, args.node, timeout)
        if args.command == "info":
            _, our_pubkey = admin.local_identity(iface)
            info = admin.fetch_info(node)
            _print_security(info["security"], our_pubkey, configured_pubkey)
            print()
            node.showChannels()
            return 0
        if args.command == "owner":
            if args.long_name is None and args.short_name is None:
                print("meshAdmin: nothing to set — pass --long and/or --short",
                      file=sys.stderr)
                return 2
            node.setOwner(long_name=args.long_name, short_name=args.short_name)
            verb = "owner updated"
        elif args.command == "position":
            node.setFixedPosition(args.lat, args.lon, args.alt)
            verb = "position updated"
        elif args.command == "reboot":
            node.reboot(args.secs)
            verb = "reboot requested"
        if admin.wait_ack(iface, timeout):
            print(verb)
            return 0
        print("meshAdmin: nak received", file=sys.stderr)
        return 1
    except admin.AdminError as exc:
        print(f"meshAdmin: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"meshAdmin: {exc}", file=sys.stderr)
        return 1
    finally:
        iface.close()


if __name__ == "__main__":
    sys.exit(main())
