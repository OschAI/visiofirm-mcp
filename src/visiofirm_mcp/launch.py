"""How a client starts this server: the copy installed here, uvx, or the address of a shared one."""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Launch:
    """How a client starts this server, and what it passes."""

    command: str
    args: list[str]
    env: dict[str, str]
    url: str | None = None  # set for remote (HTTP) installs
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def argv(self) -> list[str]:
        return [self.command, *self.args]


PACKAGE = "visiofirm-mcp"
LAUNCHERS = ("local", "uvx")


def source() -> str:
    """Where uvx gets the server. A plain package name means PyPI."""
    return os.environ.get("VISIOFIRM_MCP_SOURCE") or PACKAGE


def uvx_command(origin: str | None = None) -> list[str]:
    """Run the server through uvx, which fetches and caches it on first use.

    A PyPI name (``visiofirm-mcp``, ``visiofirm-mcp==0.2.0``) is run directly;
    anything else (a git URL, a path, a wheel) through ``--from``.
    """
    origin = origin or source()
    name = origin.split("==")[0].split(">=")[0].split("@")[0].strip()
    if name == PACKAGE:
        return ["uvx", origin]
    return ["uvx", "--from", origin, PACKAGE]


def server_command() -> list[str]:
    """The best way to start the copy installed on this machine."""
    found = shutil.which("visiofirm-mcp")
    if found:
        return [found]
    script = Path(sys.executable).with_name("visiofirm-mcp")
    if script.exists():
        return [str(script)]
    return [sys.executable, "-m", "visiofirm_mcp"]


def launch_for(
    url: str,
    api_key: str,
    *,
    project: str | None = None,
    remote_url: str | None = None,
    launcher: str = "local",
    origin: str | None = None,
) -> Launch:
    """How a client should start the server.

    ``local`` runs the copy installed here: right for registering agents on
    this machine. ``uvx`` fetches it on first use: right for a snippet that
    will be pasted on another machine, where nothing is installed yet.
    """
    if remote_url:
        return Launch("", [], {}, url=remote_url, headers={"Authorization": f"Bearer {api_key}"})
    if launcher not in LAUNCHERS:
        raise ValueError(f"launcher must be one of {', '.join(LAUNCHERS)}")
    argv = uvx_command(origin) if launcher == "uvx" else server_command()
    env = {"VISIOFIRM_URL": url, "VISIOFIRM_API_KEY": api_key}
    if project:
        env["VISIOFIRM_PROJECT"] = project
    return Launch(argv[0], argv[1:], env)
