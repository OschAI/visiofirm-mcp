"""Registering with every client, in a throwaway HOME.

File-based clients are checked by reading what was written. CLI-based clients
(Claude Code, Codex, Grok Build) use the real binaries when they are installed,
with ``HOME`` redirected so the developer's own configuration is untouched.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest
import yaml

from visiofirm_mcp import __version__
from visiofirm_mcp import clients as registry
from visiofirm_mcp.bundle import build
from visiofirm_mcp.cli import main
from visiofirm_mcp.launch import launch_for, uvx_command

KEY = "vf_test_key"
URL = "http://127.0.0.1:9"
REPOSITORY = "git+https://github.com/OschAI/visiofirm-mcp.git"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("VISIOFIRM_MCP_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData" / "Roaming"))
    return tmp_path


def _launch(**kw):
    return launch_for(URL, KEY, **kw)


FILE_CLIENTS = {
    "qwen-code": (".qwen/settings.json", lambda d: d["mcpServers"]["visiofirm"]),
    "gemini-cli": (".gemini/settings.json", lambda d: d["mcpServers"]["visiofirm"]),
    "cursor": (".cursor/mcp.json", lambda d: d["mcpServers"]["visiofirm"]),
    "windsurf": (".codeium/windsurf/mcp_config.json", lambda d: d["mcpServers"]["visiofirm"]),
    "lm-studio": (".lmstudio/mcp.json", lambda d: d["mcpServers"]["visiofirm"]),
    "claude-desktop": (None, lambda d: d["mcpServers"]["visiofirm"]),
}


@pytest.mark.parametrize("client_id", sorted(FILE_CLIENTS))
def test_json_clients(home, client_id):
    path, pick = FILE_CLIENTS[client_id]
    # Claude Desktop's is elsewhere on each system.
    target = home / path if path else registry._claude_desktop_path()
    assert target.is_relative_to(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "x"}}}))
    client = registry.find(client_id)
    assert client.detect()
    client.setup.install(_launch(project="P"))
    data = json.loads(target.read_text())
    entry = pick(data)
    assert entry["env"] == {"VISIOFIRM_URL": URL, "VISIOFIRM_API_KEY": KEY, "VISIOFIRM_PROJECT": "P"}
    assert data["theme"] == "dark" and "other" in data["mcpServers"]  # nothing else touched
    assert list(target.parent.glob(target.name + ".bak-*"))  # backed up first
    # The command it wrote really starts this server.
    probe = subprocess.run(
        check=False, args=[entry["command"], *entry["args"], "--version"], capture_output=True, text=True
    )
    assert probe.returncode == 0 and probe.stdout.strip()
    client.setup.install(_launch())  # idempotent
    client.setup.uninstall()
    assert "visiofirm" not in json.loads(target.read_text())["mcpServers"]


def test_qwen_remote_uses_http_url(home):
    registry.find("qwen-code").setup.install(_launch(remote_url="https://mcp.example/mcp"))
    entry = json.loads((home / ".qwen/settings.json").read_text())["mcpServers"]["visiofirm"]
    assert entry == {"httpUrl": "https://mcp.example/mcp", "headers": {"Authorization": f"Bearer {KEY}"}}


def test_opencode_jsonc(home):
    config = home / ".config/opencode/opencode.jsonc"
    config.parent.mkdir(parents=True)
    config.write_text('{\n  // my settings\n  "model": "x", /* inline */\n  "mcp": {},\n}\n')
    registry.find("opencode").setup.install(_launch())
    data = json.loads(config.read_text())
    entry = data["mcp"]["visiofirm"]
    assert data["model"] == "x" and entry["type"] == "local" and entry["enabled"] is True
    assert entry["command"][-1] in ("visiofirm-mcp", "visiofirm_mcp") or entry["command"][0].endswith("visiofirm-mcp")
    assert entry["environment"]["VISIOFIRM_API_KEY"] == KEY


def test_opencode_real_binary_reads_it(home):
    binary = shutil.which("opencode")
    if not binary:
        pytest.skip("opencode not installed")
    registry.find("opencode").setup.install(_launch())
    listed = subprocess.run(
        check=False,
        args=[binary, "mcp", "list"],
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "HOME": str(home)},
    )
    assert "visiofirm" in listed.stdout + listed.stderr


@pytest.mark.parametrize(
    "client_id,path,section",
    [
        ("hermes", ".hermes/config.yaml", "mcp_servers"),
        ("goose", ".config/goose/config.yaml", "extensions"),
    ],
)
def test_yaml_clients(home, client_id, path, section):
    target = home / path
    target.parent.mkdir(parents=True)
    target.write_text(yaml.safe_dump({"model": {"default": "x"}, section: {"keep": {"url": "http://x"}}}))
    client = registry.find(client_id)
    client.setup.install(_launch())
    data = yaml.safe_load(target.read_text())
    entry = data[section]["visiofirm"]
    assert data["model"] == {"default": "x"} and "keep" in data[section]
    if client_id == "goose":
        assert entry["type"] == "stdio" and entry["envs"]["VISIOFIRM_API_KEY"] == KEY
    else:
        assert entry["env"]["VISIOFIRM_API_KEY"] == KEY
    client.setup.uninstall()
    assert "visiofirm" not in yaml.safe_load(target.read_text())[section]


def test_claude_code_real_binary(home):
    if not shutil.which("claude"):
        pytest.skip("claude not installed")
    client = registry.find("claude-code")
    client.setup.install(_launch(project="P"))
    stored = json.loads((home / ".claude.json").read_text())["mcpServers"]["visiofirm"]
    assert stored["env"]["VISIOFIRM_API_KEY"] == KEY and stored["env"]["VISIOFIRM_PROJECT"] == "P"
    client.setup.install(_launch())  # replacing an existing entry works
    client.setup.uninstall()
    assert "visiofirm" not in json.loads((home / ".claude.json").read_text()).get("mcpServers", {})


def test_codex_real_binary(home):
    if not shutil.which("codex"):
        pytest.skip("codex not installed")
    client = registry.find("codex")
    client.setup.install(_launch())
    config = tomllib.loads((home / ".codex/config.toml").read_text())
    assert config["mcp_servers"]["visiofirm"]["env"]["VISIOFIRM_API_KEY"] == KEY
    client.setup.uninstall()
    assert "visiofirm" not in tomllib.loads((home / ".codex/config.toml").read_text()).get("mcp_servers", {})


def test_grok_real_binary(home):
    binary = shutil.which("grok")
    if not binary:
        pytest.skip("grok not installed")
    client = registry.find("grok")
    client.setup.install(_launch())
    config = tomllib.loads((home / ".grok/config.toml").read_text())
    assert config["mcp_servers"]["visiofirm"]["env"]["VISIOFIRM_API_KEY"] == KEY
    client.setup.uninstall()


def test_cli_install_all_and_dry_run(home, capsys):
    (home / ".qwen").mkdir()
    (home / ".hermes").mkdir()
    assert main(["install", "qwen-code", "--url", URL, "--api-key", KEY, "--dry-run", "--json"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert KEY not in dry[0]["message"] and "<API_KEY>" in dry[0]["message"]
    assert dry[0]["dry_run"] and "mcpServers" in dry[0]["message"] and not (home / ".qwen/settings.json").exists()
    assert main(["install", "--all", "--url", URL, "--api-key", KEY, "--json"]) in (0, 1)
    done = {r["client"]: r for r in json.loads(capsys.readouterr().out)}
    assert done["qwen-code"]["ok"] and done["hermes"]["ok"]
    assert (home / ".qwen/settings.json").exists() and (home / ".hermes/config.yaml").exists()
    assert main(["install", "qwen-code", "--url", URL]) == 2  # no key


def test_claude_desktop_refuses_remote(home, capsys):
    assert main(["install", "claude-desktop", "--url", URL, "--remote-url", "https://x/mcp", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["ok"] is False


REFUSED = ["[1, 2]", "[]", "false", "null", "{", '{"mcpServers": []}', '{"mcpServers": false}', '{"mcpServers": ""}']


@pytest.mark.parametrize("text", REFUSED)
def test_a_file_that_is_not_understood_is_left_alone(home, capsys, text):
    target = home / ".qwen/settings.json"
    target.parent.mkdir()
    target.write_text(text)
    assert main(["install", "qwen-code", "--url", URL, "--api-key", KEY]) == 1
    assert "✗ qwen-code" in capsys.readouterr().out and target.read_text() == text
    assert main(["uninstall", "qwen-code"]) == 1 and target.read_text() == text


@pytest.mark.parametrize(
    "client_id,path,text",
    [
        ("qwen-code", ".qwen/settings.json", " \n"),
        ("qwen-code", ".qwen/settings.json", '{"mcpServers": null}'),
        ("hermes", ".hermes/config.yaml", "# only a comment\n"),
        ("hermes", ".hermes/config.yaml", "mcp_servers:\n"),
    ],
)
def test_what_is_empty_is_filled(home, client_id, path, text):
    target = home / path
    target.parent.mkdir()
    target.write_text(text)
    registry.find(client_id).setup.install(_launch())
    assert "visiofirm" in target.read_text()


def test_a_list_in_yaml_is_refused(home):
    target = home / ".hermes/config.yaml"
    target.parent.mkdir()
    for text in ("[]\n", "mcp_servers: []\n", "mcp_servers: false\n"):
        target.write_text(text)
        with pytest.raises(ValueError, match="is not a JSON object"):
            registry.find("hermes").setup.install(_launch())
        assert target.read_text() == text


def test_only_commas_outside_strings_are_dropped(home):
    target = home / ".qwen/settings.json"
    target.parent.mkdir()
    target.write_text(r"""{
      "glob": "**/*.{js,}", "list": "[a, ]", "quote": "\",}", "url": "http://x/*y*/", // note, }
      "rows": [1, 2, /* last */ ],
    }""")
    registry.find("qwen-code").setup.install(_launch())
    found = json.loads(target.read_text())
    assert (found["glob"], found["list"], found["quote"]) == ("**/*.{js,}", "[a, ]", '",}')
    assert found["url"] == "http://x/*y*/" and found["rows"] == [1, 2]


def test_who_loses_comments_is_told():
    for client_id in ("opencode", "gemini-cli", "hermes", "goose"):
        assert "omments" in registry.find(client_id).note, client_id


def test_a_file_keeps_its_accents(home):
    target = home / ".hermes/config.yaml"
    target.parent.mkdir()
    target.write_text("name: Zoé\n", encoding="utf-8")
    registry.find("hermes").setup.install(_launch())
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["name"] == "Zoé"


def test_an_unknown_client_is_named_without_a_traceback(home, capsys):
    assert main(["uninstall", "nope"]) == 1
    assert "Unknown client 'nope'; known: claude-code, codex" in capsys.readouterr().err


def test_clients_listing(home, capsys):
    assert main(["clients", "--json", "--url", URL, "--api-key", KEY]) == 0
    found = {c["id"]: c for c in json.loads(capsys.readouterr().out)}
    expected = {
        "claude-code",
        "codex",
        "grok",
        "qwen-code",
        "gemini-cli",
        "opencode",
        "hermes",
        "goose",
        "claude-desktop",
        "cursor",
        "windsurf",
        "lm-studio",
        "vscode",
    }
    assert expected == set(found)
    assert all(found[c]["snippet"] for c in expected)
    assert "claude mcp add" in found["claude-code"]["snippet"] and "<API_KEY>" in found["claude-code"]["snippet"]


def test_bundle(tmp_path):
    path = build(tmp_path / "visiofirm.mcpb", default_url="http://vf.local:8000")
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        manifest = json.loads(archive.read("manifest.json"))
    assert {"manifest.json", "server/main.py", "server/lib/visiofirm_mcp/cli.py"} <= names
    assert any(n.startswith("server/lib/httpx/") for n in names)
    assert manifest["user_config"]["api_key"]["sensitive"] is True
    assert manifest["user_config"]["visiofirm_url"]["default"] == "http://vf.local:8000"
    # The bundle runs on its own, with nothing but the vendored libraries.
    extracted = tmp_path / "x"
    zipfile.ZipFile(path).extractall(extracted)
    env = {"PATH": os.environ["PATH"], "VISIOFIRM_URL": URL, "VISIOFIRM_API_KEY": KEY}
    init = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    done = subprocess.run(
        check=False,
        args=[sys.executable, "-I", str(extracted / "server/main.py")],
        input=init + "\n",
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert json.loads(done.stdout)["result"]["serverInfo"]["name"] == "visiofirm", done.stderr
    assert manifest["version"] == __version__
    # What typing_extensions brings to 3.11 is there, though the Python building it may not need it.
    assert "server/lib/typing_extensions.py" in names


# ------------------------------------------------------------------ uvx launcher
def test_uvx_command_for_each_source(monkeypatch):
    monkeypatch.delenv("VISIOFIRM_MCP_SOURCE", raising=False)
    # The default is the PyPI release, run directly.
    assert uvx_command() == ["uvx", "visiofirm-mcp"]
    # A PyPI name, with or without a version, runs directly.
    assert uvx_command("visiofirm-mcp") == ["uvx", "visiofirm-mcp"]
    assert uvx_command("visiofirm-mcp==0.2.0") == ["uvx", "visiofirm-mcp==0.2.0"]
    assert uvx_command("visiofirm-mcp@latest") == ["uvx", "visiofirm-mcp@latest"]
    # Anything else goes through --from; the environment sets the default.
    assert uvx_command("/src/visiofirm-mcp") == ["uvx", "--from", "/src/visiofirm-mcp", "visiofirm-mcp"]
    monkeypatch.setenv("VISIOFIRM_MCP_SOURCE", REPOSITORY)
    assert uvx_command() == ["uvx", "--from", REPOSITORY, "visiofirm-mcp"]


def test_snippets_use_uvx_and_install_uses_the_local_copy(home, capsys, monkeypatch):
    monkeypatch.delenv("VISIOFIRM_MCP_SOURCE", raising=False)
    assert main(["clients", "--json", "--url", URL, "--api-key", KEY]) == 0
    listed = {c["id"]: c for c in json.loads(capsys.readouterr().out)}
    assert listed["claude-code"]["snippet"].endswith("-- uvx visiofirm-mcp")
    desktop = json.loads(listed["claude-desktop"]["snippet"].split("\n", 1)[1])["mcpServers"]["visiofirm"]
    assert desktop["command"] == "uvx" and desktop["args"][-1] == "visiofirm-mcp"

    assert main(["clients", "--json", "--url", URL, "--api-key", KEY, "--source", REPOSITORY]) == 0
    listed = {c["id"]: c for c in json.loads(capsys.readouterr().out)}
    assert f"-- uvx --from {REPOSITORY} visiofirm-mcp" in listed["claude-code"]["snippet"]

    # install writes the copy installed here unless asked for uvx.
    (home / ".qwen").mkdir()
    assert main(["install", "qwen-code", "--url", URL, "--api-key", KEY]) == 0
    entry = json.loads((home / ".qwen/settings.json").read_text())["mcpServers"]["visiofirm"]
    assert entry["command"] != "uvx"
    if shutil.which("uvx"):
        assert main(["install", "qwen-code", "--url", URL, "--api-key", KEY, "--launcher", "uvx"]) == 0
        entry = json.loads((home / ".qwen/settings.json").read_text())["mcpServers"]["visiofirm"]
        assert entry["command"] == "uvx" and entry["args"] == ["visiofirm-mcp"]


def test_install_with_uvx_refuses_when_uv_is_missing(home, monkeypatch, capsys):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    (home / ".qwen").mkdir()
    assert main(["install", "qwen-code", "--url", URL, "--api-key", KEY, "--launcher", "uvx"]) == 2
    assert "uvx is not installed" in capsys.readouterr().err
    assert not (home / ".qwen/settings.json").exists()


@pytest.mark.skipif(not shutil.which("uvx"), reason="uv not installed")
def test_uvx_really_runs_the_server_from_git(tmp_path):
    """The same mechanism as the published snippet, against this repository's
    own git history (a git+file URL), so it runs before the repo is public."""
    repo = Path(__file__).resolve().parents[1]
    if not (repo / ".git").exists():
        pytest.skip("not a git checkout")
    argv = uvx_command(f"git+file://{repo}")
    done = subprocess.run(
        [*argv, "--version"],
        capture_output=True,
        text=True,
        timeout=600,
        env={**os.environ, "UV_CACHE_DIR": str(tmp_path / "uv-cache")},
        check=False,
    )
    assert done.returncode == 0, done.stderr[-800:]
    # Built from the last commit, which may be newer than the copy installed here.
    assert re.fullmatch(r"\d+\.\d+\.\d+(\.dev\d+\+g\w+)?", done.stdout.strip())


@pytest.mark.parametrize("command", [["install", "--all", "--dry-run"], ["clients", "--json"], ["clients"]])
@pytest.mark.parametrize("where", [["--url", URL], ["--remote-url", "https://vf.test/mcp"]], ids=["local", "remote"])
def test_what_is_only_shown_never_holds_the_key(home, capsys, monkeypatch, command, where):
    """A preview is pasted into tickets and films; the key comes from the environment, so nobody typed it there."""
    (home / ".qwen").mkdir()
    monkeypatch.setenv("VISIOFIRM_API_KEY", KEY)
    main([*command, *where])
    shown = capsys.readouterr()
    assert shown.out and KEY not in shown.out + shown.err
