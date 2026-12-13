"""``visiofirm-mcp``: run the server, or register it with your agents.

    visiofirm-mcp                       stdio server (what clients launch)
    visiofirm-mcp serve --http          HTTP server for remote clients / a team
    visiofirm-mcp clients               which agents are installed here
    visiofirm-mcp install <client>      register with an agent (claude-code, codex, ...)
    visiofirm-mcp install --all         every agent detected on this machine
    visiofirm-mcp uninstall <client>
    visiofirm-mcp bundle                build visiofirm.mcpb for Claude Desktop
    visiofirm-mcp doctor                check the URL, the key and the tools

Settings come from flags or ``VISIOFIRM_URL``, ``VISIOFIRM_API_KEY`` and
``VISIOFIRM_PROJECT`` (a default project, so tools need not name it).

Snippets (``clients``) start the server with ``uvx``, which fetches it on
first use, since they are meant for machines where nothing is installed yet.
``install`` registers the copy installed here; ``--launcher uvx`` uses uvx
instead. ``--source`` (or ``VISIOFIRM_MCP_SOURCE``) says where uvx gets it.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from pathlib import Path

from visiofirm_mcp import __version__


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--url",
        default=os.environ.get("VISIOFIRM_URL", "http://localhost:8000"),
        help="VisioFirm base URL (env VISIOFIRM_URL).",
    )
    parser.add_argument(
        "--api-key", default=os.environ.get("VISIOFIRM_API_KEY"), help="VisioFirm API key (env VISIOFIRM_API_KEY)."
    )
    parser.add_argument(
        "--project",
        default=os.environ.get("VISIOFIRM_PROJECT") or None,
        help="Default project for tools (env VISIOFIRM_PROJECT).",
    )


def _launcher(parser: argparse.ArgumentParser, *, default: str) -> None:
    parser.add_argument(
        "--launcher",
        choices=("local", "uvx"),
        default=default,
        help=f"How the agent starts the server: the copy installed here, or uvx (default: {default}).",
    )
    parser.add_argument(
        "--source",
        default=None,
        help="Where uvx gets the server: a PyPI name, a git URL or a path "
        "(env VISIOFIRM_MCP_SOURCE; default: visiofirm-mcp from PyPI).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="visiofirm-mcp",
        description="MCP server for VisioFirm.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("-V", "--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="Run the server (stdio by default).")
    _common(serve)
    serve.add_argument("--http", action="store_true", help="Serve streamable HTTP instead of stdio.")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--public-url", help="This server's public /mcp URL (for OAuth metadata).")
    serve.add_argument("--no-session", action="store_true", help="Do not open a VisioFirm agent session.")

    clients = sub.add_parser("clients", help="List MCP clients and whether they are installed here.")
    _common(clients)
    clients.add_argument("--json", action="store_true")
    clients.add_argument("--remote-url", help="Show snippets for a remote HTTP server instead of stdio.")
    _launcher(clients, default="uvx")

    install = sub.add_parser("install", help="Register this server with an agent.")
    _common(install)
    install.add_argument("client", nargs="?", help="Client id (see `visiofirm-mcp clients`).")
    install.add_argument("--all", action="store_true", help="Every client detected on this machine.")
    install.add_argument("--remote-url", help="Point the client at a remote visiofirm-mcp HTTP server.")
    install.add_argument("--dry-run", action="store_true", help="Print what would be done.")
    install.add_argument("--json", action="store_true")
    _launcher(install, default="local")

    uninstall = sub.add_parser("uninstall", help="Remove this server from an agent.")
    uninstall.add_argument("client")

    bundle = sub.add_parser("bundle", help="Build a Claude Desktop extension (.mcpb).")
    bundle.add_argument("--out", default="visiofirm.mcpb")
    bundle.add_argument("--default-url", default=os.environ.get("VISIOFIRM_URL", "http://localhost:8000"))

    doctor = sub.add_parser("doctor", help="Check the connection to VisioFirm.")
    _common(doctor)
    return parser


def _serve(args: argparse.Namespace) -> int:
    from visiofirm_mcp.bridge import VisioFirm
    from visiofirm_mcp.protocol import Session
    from visiofirm_mcp.transports import serve_http, serve_stdio

    logging.basicConfig(level=os.environ.get("VISIOFIRM_MCP_LOG", "WARNING"), stream=sys.stderr)
    if args.http:
        server = serve_http(
            args.url,
            host=args.host,
            port=args.port,
            api_key=args.api_key,
            default_project=args.project,
            public_url=args.public_url,
        )
        print(f"visiofirm-mcp: http://{args.host}:{server.server_port}/mcp -> {args.url}", file=sys.stderr)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    if not args.api_key:
        print("visiofirm-mcp: set VISIOFIRM_API_KEY (or --api-key)", file=sys.stderr)
        return 2
    serve_stdio(
        Session(VisioFirm(args.url, args.api_key), default_project=args.project, track_session=not args.no_session)
    )
    return 0


def _install(args: argparse.Namespace) -> int:
    from visiofirm_mcp import clients as registry

    if not args.remote_url and not args.api_key:
        print(
            "Set VISIOFIRM_API_KEY (or --api-key) first; make an access token under Settings > Security in VisioFirm.",
            file=sys.stderr,
        )
        return 2
    if args.launcher == "uvx" and not args.remote_url and not args.dry_run and not shutil.which("uvx"):
        print(
            "uvx is not installed here: install uv (https://docs.astral.sh/uv/) or use --launcher local.",
            file=sys.stderr,
        )
        return 2
    launch = registry.launch_for(
        args.url,
        args.api_key or "",
        project=args.project,
        remote_url=args.remote_url,
        launcher=args.launcher,
        origin=args.source,
    )
    targets = [c for c in registry.clients() if c.detect()] if args.all else [registry.find(args.client)]
    if not targets:
        print("No supported MCP client detected on this machine.", file=sys.stderr)
        return 1
    results, failed = [], False
    for client in targets:
        if launch.remote and not client.remote_ok:
            results.append({"client": client.id, "ok": False, "message": "needs a local (stdio) install"})
            continue
        if args.dry_run:
            results.append({"client": client.id, "ok": True, "message": client.snippet(launch), "dry_run": True})
            continue
        try:
            results.append({"client": client.id, "ok": True, "message": client.install(launch), "note": client.note})
        except Exception as exc:  # noqa: BLE001 - report every client's outcome
            failed = True
            results.append({"client": client.id, "ok": False, "message": str(exc)})
    if args.json:
        print(json.dumps(results))
    else:
        for r in results:
            print(
                f"{'✓' if r['ok'] else '✗'} {r['client']}: {r['message']}"
                + (f"\n  {r['note']}" if r.get("note") else "")
            )
    return 1 if failed else 0


def _doctor(args: argparse.Namespace) -> int:
    from visiofirm_mcp.bridge import BridgeError, VisioFirm

    vf = VisioFirm(args.url, args.api_key)
    try:
        health = vf.health()
        print(f"✓ VisioFirm {health.get('version')} at {args.url}")
        me = vf.me()
        print(f"✓ signed in as {me.get('username')}")
        tools = vf.tools()
        print(f"✓ {len(tools)} tools: {', '.join(t['name'] for t in tools)}")
    except BridgeError as exc:
        print(f"✗ {exc}")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("--") and argv[0] not in ("--help", "--version"):
        argv = ["serve", *argv]
    args = build_parser().parse_args(argv)
    if args.command == "serve":
        return _serve(args)
    if args.command == "install":
        if not args.client and not args.all:
            print("Name a client or pass --all", file=sys.stderr)
            return 2
        return _install(args)
    if args.command == "uninstall":
        from visiofirm_mcp import clients as registry

        print(registry.find(args.client).uninstall())
        return 0
    if args.command == "clients":
        from visiofirm_mcp import clients as registry

        launch = registry.launch_for(
            args.url,
            args.api_key or "<API_KEY>",
            project=args.project,
            remote_url=args.remote_url,
            launcher=args.launcher,
            origin=args.source,
        )
        found = registry.describe(launch)
        if args.json:
            print(json.dumps(found))
        else:
            for c in found:
                print(f"{'●' if c['detected'] else '○'} {c['id']:<15} {c['name']}")
        return 0
    if args.command == "bundle":
        from visiofirm_mcp.bundle import build

        print(build(Path(args.out), default_url=args.default_url))
        return 0
    if args.command == "doctor":
        return _doctor(args)
    build_parser().print_help()
    return 0
