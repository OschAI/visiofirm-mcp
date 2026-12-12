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
import re
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

NAME = "visiofirm"


@dataclass(frozen=True)
class Launch:
    """How a client starts this server, and what it passes."""

    command: str
    args: list[str]
    env: dict[str, str]
    url: str | None = None  # set for remote (HTTP) installs
    headers: dict[str, str] | None = None

    @property
    def argv(self) -> list[str]:
        return [self.command, *self.args]

    @property
    def remote(self) -> bool:
        return self.url is not None


# Where uvx (and pip) get the server from. A plain package name means PyPI.
# Until visiofirm-mcp is published there, the default is its git repository;
# after the first PyPI release this becomes PACKAGE.
PACKAGE = "visiofirm-mcp"
REPOSITORY = "git+https://github.com/OschAI/visiofirm-mcp.git"
DEFAULT_SOURCE = REPOSITORY
SOURCE_ENV = "VISIOFIRM_MCP_SOURCE"
LAUNCHERS = ("local", "uvx")


def source() -> str:
    return os.environ.get(SOURCE_ENV) or DEFAULT_SOURCE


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


# ------------------------------------------------------------------- config files
def _home() -> Path:
    return Path(os.environ.get("VISIOFIRM_MCP_HOME") or Path.home())


def _strip_jsonc(text: str) -> str:
    """Remove // and /* */ comments and trailing commas, outside strings."""
    out, i, in_string = [], 0, False
    while i < len(text):
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 1
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
            out.append(ch)
        elif text.startswith("//", i):
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
            continue
        else:
            out.append(ch)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists() or not path.read_text().strip():
        return {}
    return json.loads(_strip_jsonc(path.read_text()))


def _backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    backup = path.with_name(f"{path.name}.bak-{time.strftime('%Y%m%d%H%M%S')}")
    shutil.copy2(path, backup)
    return backup


def _write_json(path: Path, data: dict[str, Any]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup(path)
    path.write_text(json.dumps(data, indent=2) + "\n")
    return f"wrote {path}" + (f" (backup: {backup.name})" if backup else "")


def _json_edit(path_of: Callable[[], Path], section: str, entry_of: Callable[[Launch], dict[str, Any]]):
    def install(launch: Launch) -> str:
        path = path_of()
        data = _read_json(path)
        data.setdefault(section, {})[NAME] = entry_of(launch)
        return _write_json(path, data)

    def uninstall() -> str:
        path = path_of()
        data = _read_json(path)
        if NAME not in data.get(section, {}):
            return f"not in {path}"
        del data[section][NAME]
        return _write_json(path, data)

    def snippet(launch: Launch) -> str:
        return f"# {path_of()}\n" + json.dumps({section: {NAME: entry_of(launch)}}, indent=2)

    return install, uninstall, snippet


def _std_entry(launch: Launch) -> dict[str, Any]:
    if launch.remote:
        return {"url": launch.url, "headers": launch.headers}
    return {"command": launch.command, "args": launch.args, "env": launch.env}


def _qwen_entry(launch: Launch) -> dict[str, Any]:
    if launch.remote:
        return {"httpUrl": launch.url, "headers": launch.headers}
    return _std_entry(launch)


def _opencode_entry(launch: Launch) -> dict[str, Any]:
    if launch.remote:
        return {"type": "remote", "url": launch.url, "headers": launch.headers, "enabled": True}
    return {"type": "local", "command": launch.argv, "environment": launch.env, "enabled": True}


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


def _yaml_edit(path_of: Callable[[], Path], section: str, entry_of: Callable[[Launch], dict[str, Any]]):
    def load(path: Path) -> dict[str, Any]:
        import yaml

        return (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}

    def save(path: Path, data: dict[str, Any]) -> str:
        import yaml

        path.parent.mkdir(parents=True, exist_ok=True)
        backup = _backup(path)
        path.write_text(yaml.safe_dump(data, sort_keys=False))
        return f"wrote {path}" + (f" (backup: {backup.name})" if backup else "")

    def install(launch: Launch) -> str:
        path = path_of()
        data = load(path)
        data.setdefault(section, {})[NAME] = entry_of(launch)
        return save(path, data)

    def uninstall() -> str:
        path = path_of()
        data = load(path)
        if NAME not in (data.get(section) or {}):
            return f"not in {path}"
        del data[section][NAME]
        return save(path, data)

    def snippet(launch: Launch) -> str:
        import json as _json

        body = _json.dumps({section: {NAME: entry_of(launch)}}, indent=2)
        try:
            import yaml

            body = yaml.safe_dump({section: {NAME: entry_of(launch)}}, sort_keys=False)
        except ImportError:
            pass
        return f"# {path_of()}\n{body}"

    return install, uninstall, snippet


def _goose_entry(launch: Launch) -> dict[str, Any]:
    if launch.remote:
        return {
            "type": "streamable_http",
            "uri": launch.url,
            "headers": launch.headers,
            "enabled": True,
            "name": NAME,
            "timeout": 600,
        }
    return {
        "type": "stdio",
        "cmd": launch.command,
        "args": launch.args,
        "envs": launch.env,
        "enabled": True,
        "name": NAME,
        "timeout": 600,
    }


# -------------------------------------------------------------------- CLI clients
def _run(argv: list[str]) -> str:
    done = subprocess.run(argv, check=False, capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        raise RuntimeError((done.stderr or done.stdout or f"{argv[0]} failed").strip()[:500])
    return (done.stdout or "ok").strip()[:500]


def _cli(binary: str, add: Callable[[Launch], list[str]], remove: list[str]):
    def install(launch: Launch) -> str:
        # Re-adding an existing name fails on most CLIs; replace it.
        subprocess.run([binary, *remove], check=False, capture_output=True, text=True, timeout=60)
        return _run([binary, *add(launch)])

    def uninstall() -> str:
        return _run([binary, *remove])

    def snippet(launch: Launch) -> str:
        return shlex.join([binary, *add(launch)])

    return install, uninstall, snippet


def _envs(flag: str, env: dict[str, str]) -> list[str]:
    out: list[str] = []
    for key, value in env.items():
        out += [flag, f"{key}={value}"]
    return out


def _claude_add(launch: Launch) -> list[str]:
    if launch.remote:
        return [
            "mcp",
            "add",
            "-s",
            "user",
            "--transport",
            "http",
            NAME,
            launch.url,
            *[x for k, v in (launch.headers or {}).items() for x in ("-H", f"{k}: {v}")],
        ]
    # -e is variadic in Claude Code: the name has to come before it.
    return ["mcp", "add", "-s", "user", NAME, *_envs("-e", launch.env), "--", *launch.argv]


def _codex_add(launch: Launch) -> list[str]:
    if launch.remote:
        return ["mcp", "add", NAME, "--url", launch.url]
    return ["mcp", "add", NAME, *_envs("--env", launch.env), "--", *launch.argv]


def _grok_add(launch: Launch) -> list[str]:
    if launch.remote:
        return [
            "mcp",
            "add",
            "-s",
            "user",
            "--transport",
            "http",
            NAME,
            launch.url,
            *[x for k, v in (launch.headers or {}).items() for x in ("-H", f"{k}: {v}")],
        ]
    return ["mcp", "add", "-s", "user", *_envs("-e", launch.env), NAME, "--", *launch.argv]


def _vscode_add(launch: Launch) -> list[str]:
    spec: dict[str, Any] = {"name": NAME}
    if launch.remote:
        spec |= {"type": "http", "url": launch.url, "headers": launch.headers}
    else:
        spec |= {"type": "stdio", "command": launch.command, "args": launch.args, "env": launch.env}
    return ["--add-mcp", json.dumps(spec)]


@dataclass(frozen=True)
class Client:
    id: str
    name: str
    kind: str  # terminal | desktop | editor
    detect: Callable[[], bool]
    install: Callable[[Launch], str]
    uninstall: Callable[[], str]
    snippet: Callable[[Launch], str]
    remote_ok: bool = True
    note: str = ""


def _has(binary: str, *paths: Callable[[], Path]) -> Callable[[], bool]:
    return lambda: bool(shutil.which(binary)) or any(p().exists() for p in paths)


def clients() -> list[Client]:
    home = _home
    out: list[Client] = []

    def add(id_: str, name: str, kind: str, detect, triple, **extra: Any) -> None:
        out.append(Client(id_, name, kind, detect, *triple, **extra))

    add(
        "claude-code",
        "Claude Code",
        "terminal",
        _has("claude"),
        _cli("claude", _claude_add, ["mcp", "remove", "-s", "user", NAME]),
    )
    add(
        "codex",
        "Codex (CLI and app)",
        "terminal",
        _has("codex", lambda: home() / ".codex"),
        _cli("codex", _codex_add, ["mcp", "remove", NAME]),
        note="Remote installs read the token from the environment: set bearer_token_env_var in config.toml.",
    )
    add(
        "grok",
        "Grok Build",
        "terminal",
        _has("grok", lambda: home() / ".grok"),
        _cli("grok", _grok_add, ["mcp", "remove", "-s", "user", NAME]),
    )
    add(
        "qwen-code",
        "Qwen Code",
        "terminal",
        _has("qwen", lambda: home() / ".qwen"),
        _json_edit(lambda: home() / ".qwen" / "settings.json", "mcpServers", _qwen_entry),
    )
    add(
        "gemini-cli",
        "Gemini CLI",
        "terminal",
        _has("gemini", lambda: home() / ".gemini"),
        _json_edit(lambda: home() / ".gemini" / "settings.json", "mcpServers", _qwen_entry),
    )
    add(
        "opencode",
        "opencode",
        "terminal",
        _has("opencode", lambda: home() / ".config" / "opencode"),
        _json_edit(_opencode_path, "mcp", _opencode_entry),
        note="Comments in opencode.jsonc are not preserved; a backup is written first.",
    )
    add(
        "hermes",
        "Hermes Agent",
        "terminal",
        _has("hermes", lambda: home() / ".hermes"),
        _yaml_edit(lambda: home() / ".hermes" / "config.yaml", "mcp_servers", _std_entry),
        note="Run /reload-mcp in an open Hermes chat afterwards.",
    )
    add(
        "goose",
        "Goose",
        "desktop",
        _has("goose", lambda: home() / ".config" / "goose"),
        _yaml_edit(lambda: home() / ".config" / "goose" / "config.yaml", "extensions", _goose_entry),
    )
    add(
        "claude-desktop",
        "Claude Desktop",
        "desktop",
        lambda: _claude_desktop_path().parent.exists(),
        _json_edit(_claude_desktop_path, "mcpServers", _std_entry),
        remote_ok=False,
        note="Restart Claude Desktop afterwards. A one-click .mcpb bundle is also available.",
    )
    add(
        "cursor",
        "Cursor",
        "editor",
        _has("cursor", lambda: home() / ".cursor"),
        _json_edit(lambda: home() / ".cursor" / "mcp.json", "mcpServers", _std_entry),
    )
    add(
        "windsurf",
        "Windsurf",
        "editor",
        _has("windsurf", lambda: home() / ".codeium" / "windsurf"),
        _json_edit(lambda: home() / ".codeium" / "windsurf" / "mcp_config.json", "mcpServers", _std_entry),
    )
    add(
        "lm-studio",
        "LM Studio",
        "desktop",
        _has("lms", lambda: home() / ".lmstudio"),
        _json_edit(lambda: home() / ".lmstudio" / "mcp.json", "mcpServers", _std_entry),
    )
    add(
        "vscode",
        "VS Code",
        "editor",
        _has("code"),
        _cli("code", _vscode_add, ["--version"]),
        note="Remove it from VS Code's MCP view; there is no CLI remove.",
    )
    return out


def find(client_id: str) -> Client:
    for client in clients():
        if client.id == client_id:
            return client
    raise KeyError(f"Unknown client {client_id!r}; known: {', '.join(c.id for c in clients())}")


def describe(launch: Launch) -> list[dict[str, Any]]:
    return [
        {
            "id": c.id,
            "name": c.name,
            "kind": c.kind,
            "detected": c.detect(),
            "note": c.note,
            "remote_ok": c.remote_ok,
            "snippet": c.snippet(launch) if (c.remote_ok or not launch.remote) else None,
        }
        for c in clients()
    ]
