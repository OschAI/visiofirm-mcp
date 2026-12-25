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
import contextlib
import ipaddress
import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

from visiofirm_mcp import __version__, bundle, clients
from visiofirm_mcp.bridge import BridgeError, VisioFirm
from visiofirm_mcp.json_object import JsonObject
from visiofirm_mcp.launch import LAUNCHERS, Launch, launch_for
from visiofirm_mcp.protocol import Session
from visiofirm_mcp.transports import HttpServer, serve_stdio
from visiofirm_mcp.versions import mismatch

# What installing into an agent, or building the bundle, fails with.
FAILURES = (OSError, RuntimeError, ValueError, subprocess.SubprocessError)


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
        choices=LAUNCHERS,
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

    listing = sub.add_parser("clients", help="List MCP clients and whether they are installed here.")
    _common(listing)
    listing.add_argument("--json", action="store_true")
    listing.add_argument("--remote-url", help="Show snippets for a remote HTTP server instead of stdio.")
    _launcher(listing, default="uvx")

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

    desktop = sub.add_parser("bundle", help="Build a Claude Desktop extension (.mcpb).")
    desktop.add_argument("--out", default="visiofirm.mcpb")
    desktop.add_argument("--default-url", default=os.environ.get("VISIOFIRM_URL", "http://localhost:8000"))

    doctor = sub.add_parser("doctor", help="Check the connection to VisioFirm.")
    _common(doctor)
    return parser


def _fail(message: str, code: int) -> int:
    print(message, file=sys.stderr)
    return code


def _serve(args: argparse.Namespace) -> int:
    logging.basicConfig(level=os.environ.get("VISIOFIRM_MCP_LOG", "WARNING"), stream=sys.stderr)
    if args.http:
        return _serve_http(args)
    if not args.api_key:
        return _fail("visiofirm-mcp: set VISIOFIRM_API_KEY (or --api-key)", 2)
    visiofirm = VisioFirm(args.url, args.api_key)
    serve_stdio(Session(visiofirm, default_project=args.project, track_session=not args.no_session))
    return 0


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _serve_http(args: argparse.Namespace) -> int:
    server = HttpServer(
        args.url,
        host=args.host,
        port=args.port,
        api_key=args.api_key,
        default_project=args.project,
        public_url=args.public_url,
        track_session=not args.no_session,
    )
    print(f"visiofirm-mcp: http://{args.host}:{server.server_port}/mcp -> {args.url}", file=sys.stderr)
    if args.api_key and not _is_loopback(args.host):
        print(
            f"visiofirm-mcp: warning: anyone who can reach {args.host} acts as the owner of the API key this server "
            "was given, with no token of their own. To ask each person for theirs, start it without --api-key and "
            "VISIOFIRM_API_KEY.",
            file=sys.stderr,
        )
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()
    return 0


# In place of the key wherever a setup is only shown: that is copied into tickets and recordings.
KEY_NOT_SHOWN = "<API_KEY>"


def _launch(args: argparse.Namespace, api_key: str) -> Launch:
    return launch_for(
        args.url,
        api_key,
        project=args.project,
        remote_url=args.remote_url,
        launcher=args.launcher,
        origin=args.source,
    )


def _install(args: argparse.Namespace) -> int:
    if not args.client and not args.all:
        return _fail("Name a client or pass --all", 2)
    if not args.remote_url and not args.api_key:
        return _fail(
            "Set VISIOFIRM_API_KEY (or --api-key) first; make an access token under Settings > Security in VisioFirm.",
            2,
        )
    if args.launcher == "uvx" and not args.remote_url and not args.dry_run and not shutil.which("uvx"):
        return _fail("uvx is not installed here: install uv (https://docs.astral.sh/uv/) or use --launcher local.", 2)
    targets = [client for client in clients.CLIENTS if client.detect()] if args.all else [clients.find(args.client)]
    if not targets:
        return _fail("No supported MCP client detected on this machine.", 1)
    launch = _launch(args, KEY_NOT_SHOWN if args.api_key and args.dry_run else args.api_key or "")
    results = [_install_one(client, launch, dry_run=args.dry_run) for client in targets]
    if args.json:
        print(json.dumps([found for _, found in results]))
    else:
        for _, found in results:
            note = f"\n  {found['note']}" if found.get("note") else ""
            print(f"{'✓' if found['ok'] else '✗'} {found['client']}: {found['message']}{note}")
    return 1 if any(failed for failed, _ in results) else 0


def _install_one(client: clients.Client, launch: Launch, *, dry_run: bool) -> tuple[bool, JsonObject]:
    """Whether it failed, and what to report."""
    if launch.url and not client.remote_ok:
        return False, {"client": client.id, "ok": False, "message": "needs a local (stdio) install"}
    if dry_run:
        return False, {"client": client.id, "ok": True, "message": client.setup.snippet(launch), "dry_run": True}
    try:
        done = client.setup.install(launch)
    except FAILURES as exc:  # the other agents are still done
        return True, {"client": client.id, "ok": False, "message": str(exc)}
    return False, {"client": client.id, "ok": True, "message": done, "note": client.note}


def _uninstall(args: argparse.Namespace) -> int:
    print(clients.find(args.client).setup.uninstall())
    return 0


def _clients(args: argparse.Namespace) -> int:
    found = clients.describe(_launch(args, KEY_NOT_SHOWN))
    if args.json:
        print(json.dumps(found))
    else:
        for client in found:
            print(f"{'●' if client['detected'] else '○'} {client['id']:<15} {client['name']}")
    return 0


def _bundle(args: argparse.Namespace) -> int:
    print(bundle.build(Path(args.out), default_url=args.default_url))
    return 0


def _doctor(args: argparse.Namespace) -> int:
    visiofirm = VisioFirm(args.url, args.api_key)
    try:
        version = visiofirm.version()
        print(f"✓ VisioFirm {version} at {args.url}")
        warning = mismatch(__version__, version)
        if warning:
            print(f"! {warning}")
        print(f"✓ signed in as {visiofirm.username()}")
        tools = visiofirm.tools()
        print(f"✓ {len(tools)} tools: {', '.join(tool.name for tool in tools)}")
    except BridgeError as exc:
        print(f"✗ {exc}")
        return 1
    return 0


COMMANDS = {
    "serve": _serve,
    "clients": _clients,
    "install": _install,
    "uninstall": _uninstall,
    "bundle": _bundle,
    "doctor": _doctor,
}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("--") and argv[0] not in ("--help", "--version"):
        argv = ["serve", *argv]
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except FAILURES as exc:
        return _fail(f"visiofirm-mcp: {exc}", 1)
