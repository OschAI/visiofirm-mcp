"""Registering this server with MCP clients.

Each client is described once: how to detect it, how to install the server
into it (its own ``mcp add`` command when it has one, otherwise an edit of its
config file, backed up first), how to remove it, and the snippet to show a
person who would rather paste it themselves. VisioFirm's web UI calls the same
descriptions through ``visiofirm-mcp install`` and ``visiofirm-mcp clients``.

Config locations and formats, as each project documents them:

* Claude Code      ``claude mcp add -s user`` (writes ``~/.claude.json``)
* Codex            ``codex mcp add`` (``~/.codex/config.toml``)
* Grok Build       ``grok mcp add -s user`` (``~/.grok/config.toml``)
* Qwen Code        ``~/.qwen/settings.json`` ``mcpServers``
* Gemini CLI       ``~/.gemini/settings.json`` ``mcpServers``
* opencode         ``~/.config/opencode/opencode.json[c]`` ``mcp`` (type local)
* Hermes Agent     ``~/.hermes/config.yaml`` ``mcp_servers``
* Claude Desktop   ``claude_desktop_config.json`` ``mcpServers`` (or the .mcpb bundle)
* Cursor           ``~/.cursor/mcp.json``      * Windsurf ``~/.codeium/windsurf/mcp_config.json``
* LM Studio        ``~/.lmstudio/mcp.json``    * VS Code  ``code --add-mcp``
* Goose            ``~/.config/goose/config.yaml`` ``extensions``
"""

from __future__ import annotations

import json
import os
import platform
import shlex
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from visiofirm_mcp.config_files import JSON, NAME, YAML, ConfigFile
from visiofirm_mcp.json_object import JsonObject
from visiofirm_mcp.launch import Launch


class Setup(Protocol):
    """How the server gets into a client, and out again."""

    def install(self, launch: Launch) -> str: ...
    def uninstall(self) -> str: ...
    def snippet(self, launch: Launch) -> str: ...


# ----------------------------------------------------------------- config entries
def _std_entry(launch: Launch) -> JsonObject:
    if launch.url:
        return {"url": launch.url, "headers": launch.headers}
    return {"command": launch.command, "args": launch.args, "env": launch.env}


def _qwen_entry(launch: Launch) -> JsonObject:
    if launch.url:
        return {"httpUrl": launch.url, "headers": launch.headers}
    return _std_entry(launch)


def _opencode_entry(launch: Launch) -> JsonObject:
    if launch.url:
        return {"type": "remote", "url": launch.url, "headers": launch.headers, "enabled": True}
    return {"type": "local", "command": launch.argv, "environment": launch.env, "enabled": True}


def _goose_entry(launch: Launch) -> JsonObject:
    common: JsonObject = {"enabled": True, "name": NAME, "timeout": 600}
    if launch.url:
        return {"type": "streamable_http", "uri": launch.url, "headers": launch.headers, **common}
    return {"type": "stdio", "cmd": launch.command, "args": launch.args, "envs": launch.env, **common}


# ----------------------------------------------------------------- where files are
def _home() -> Path:
    return Path(os.environ.get("VISIOFIRM_MCP_HOME") or Path.home())


def _opencode_path() -> Path:
    base = _home() / ".config" / "opencode"
    for name in ("opencode.json", "opencode.jsonc"):
        if (base / name).exists():
            return base / name
    return base / "opencode.json"


def _claude_desktop_path() -> Path:
    system = platform.system()
    if system == "Darwin":
        return _home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    if system == "Windows":
        return (
            Path(os.environ.get("APPDATA", _home() / "AppData" / "Roaming")) / "Claude" / "claude_desktop_config.json"
        )
    return _home() / ".config" / "Claude" / "claude_desktop_config.json"


# -------------------------------------------------------------------- CLI clients
def _run(argv: list[str]) -> str:
    done = subprocess.run(argv, check=False, capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        raise RuntimeError((done.stderr or done.stdout or f"{argv[0]} failed").strip()[:500])
    return (done.stdout or "ok").strip()[:500]


@dataclass(frozen=True)
class CommandLine:
    """A client with an ``mcp add`` command of its own."""

    binary: str
    add: Callable[[Launch], list[str]]
    remove: list[str] | None

    def install(self, launch: Launch) -> str:
        if self.remove:
            # Re-adding an existing name fails on most CLIs; replace it.
            subprocess.run([self.binary, *self.remove], check=False, capture_output=True, timeout=60)
        return _run([self.binary, *self.add(launch)])

    def uninstall(self) -> str:
        if self.remove is None:
            return f"{self.binary} has no command for it: remove {NAME} from its MCP view"
        return _run([self.binary, *self.remove])

    def snippet(self, launch: Launch) -> str:
        return shlex.join([self.binary, *self.add(launch)])


def _repeated(flag: str, values: list[str]) -> list[str]:
    return [part for value in values for part in (flag, value)]


def _envs(flag: str, launch: Launch) -> list[str]:
    return _repeated(flag, [f"{key}={value}" for key, value in launch.env.items()])


def _add_remote(url: str, headers: dict[str, str]) -> list[str]:
    sent = _repeated("-H", [f"{key}: {value}" for key, value in headers.items()])
    return ["mcp", "add", "-s", "user", "--transport", "http", NAME, url, *sent]


def _claude_add(launch: Launch) -> list[str]:
    if launch.url:
        return _add_remote(launch.url, launch.headers)
    # -e is variadic in Claude Code: the name has to come before it.
    return ["mcp", "add", "-s", "user", NAME, *_envs("-e", launch), "--", *launch.argv]


def _codex_add(launch: Launch) -> list[str]:
    if launch.url:
        return ["mcp", "add", NAME, "--url", launch.url]
    return ["mcp", "add", NAME, *_envs("--env", launch), "--", *launch.argv]


def _grok_add(launch: Launch) -> list[str]:
    if launch.url:
        return _add_remote(launch.url, launch.headers)
    return ["mcp", "add", "-s", "user", *_envs("-e", launch), NAME, "--", *launch.argv]


def _vscode_add(launch: Launch) -> list[str]:
    entry: JsonObject = {"name": NAME, "type": "http" if launch.url else "stdio", **_std_entry(launch)}
    return ["--add-mcp", json.dumps(entry)]


# ----------------------------------------------------------------------- registry
@dataclass(frozen=True)
class Client:
    id: str
    name: str
    kind: str  # terminal | desktop | editor
    detect: Callable[[], bool]
    setup: Setup
    remote_ok: bool = True
    note: str = ""


def _has(binary: str, folder: str = "") -> Callable[[], bool]:
    """The program is on the path, or its folder is in the home directory."""
    return lambda: bool(shutil.which(binary)) or (bool(folder) and (_home() / folder).exists())


def _json(path: str, entry_of: Callable[[Launch], JsonObject] = _std_entry) -> ConfigFile:
    return ConfigFile(lambda: _home() / path, "mcpServers", entry_of, JSON)


def _yaml(path: str, section: str, entry_of: Callable[[Launch], JsonObject]) -> ConfigFile:
    return ConfigFile(lambda: _home() / path, section, entry_of, YAML)


CLIENTS = (
    Client(
        "claude-code",
        "Claude Code",
        "terminal",
        _has("claude"),
        CommandLine("claude", _claude_add, ["mcp", "remove", "-s", "user", NAME]),
    ),
    Client(
        "codex",
        "Codex (CLI and app)",
        "terminal",
        _has("codex", ".codex"),
        CommandLine("codex", _codex_add, ["mcp", "remove", NAME]),
        note="Remote installs read the token from the environment: set bearer_token_env_var in config.toml.",
    ),
    Client(
        "grok",
        "Grok Build",
        "terminal",
        _has("grok", ".grok"),
        CommandLine("grok", _grok_add, ["mcp", "remove", "-s", "user", NAME]),
    ),
    Client("qwen-code", "Qwen Code", "terminal", _has("qwen", ".qwen"), _json(".qwen/settings.json", _qwen_entry)),
    Client(
        "gemini-cli",
        "Gemini CLI",
        "terminal",
        _has("gemini", ".gemini"),
        _json(".gemini/settings.json", _qwen_entry),
        note="Comments in settings.json are not preserved; a backup is written first.",
    ),
    Client(
        "opencode",
        "opencode",
        "terminal",
        _has("opencode", ".config/opencode"),
        ConfigFile(_opencode_path, "mcp", _opencode_entry, JSON),
        note="Comments in opencode.jsonc are not preserved; a backup is written first.",
    ),
    Client(
        "hermes",
        "Hermes Agent",
        "terminal",
        _has("hermes", ".hermes"),
        _yaml(".hermes/config.yaml", "mcp_servers", _std_entry),
        note="Run /reload-mcp in an open Hermes chat afterwards. "
        "Comments in config.yaml are not preserved; a backup is written first.",
    ),
    Client(
        "goose",
        "Goose",
        "desktop",
        _has("goose", ".config/goose"),
        _yaml(".config/goose/config.yaml", "extensions", _goose_entry),
        note="Comments in config.yaml are not preserved; a backup is written first.",
    ),
    Client(
        "claude-desktop",
        "Claude Desktop",
        "desktop",
        lambda: _claude_desktop_path().parent.exists(),
        ConfigFile(_claude_desktop_path, "mcpServers", _std_entry, JSON),
        remote_ok=False,
        note="Restart Claude Desktop afterwards. A one-click .mcpb bundle is also available.",
    ),
    Client("cursor", "Cursor", "editor", _has("cursor", ".cursor"), _json(".cursor/mcp.json")),
    Client(
        "windsurf",
        "Windsurf",
        "editor",
        _has("windsurf", ".codeium/windsurf"),
        _json(".codeium/windsurf/mcp_config.json"),
    ),
    Client("lm-studio", "LM Studio", "desktop", _has("lms", ".lmstudio"), _json(".lmstudio/mcp.json")),
    Client(
        "vscode",
        "VS Code",
        "editor",
        _has("code"),
        CommandLine("code", _vscode_add, None),
        note="Remove it from VS Code's MCP view; there is no CLI remove.",
    ),
)


def find(client_id: str) -> Client:
    for client in CLIENTS:
        if client.id == client_id:
            return client
    raise ValueError(f"Unknown client {client_id!r}; known: {', '.join(client.id for client in CLIENTS)}")


def describe(launch: Launch) -> list[JsonObject]:
    return [
        {
            "id": client.id,
            "name": client.name,
            "kind": client.kind,
            "detected": client.detect(),
            "note": client.note,
            "remote_ok": client.remote_ok,
            "snippet": client.setup.snippet(launch) if (client.remote_ok or not launch.url) else None,
        }
        for client in CLIENTS
    ]
