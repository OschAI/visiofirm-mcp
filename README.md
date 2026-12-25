# VisioFirm Model Context Protocol (MCP)

[![PyPI](https://img.shields.io/pypi/v/visiofirm-mcp)](https://pypi.org/project/visiofirm-mcp/)
[![CI](https://github.com/OschAI/visiofirm-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/OschAI/visiofirm-mcp/actions/workflows/ci.yml)
[![Python](https://img.shields.io/pypi/pyversions/visiofirm-mcp)](https://pypi.org/project/visiofirm-mcp/)
[![Licence](https://img.shields.io/badge/licence-Apache--2.0-blue)](LICENSE)

Label computer-vision datasets in [VisioFirm](https://github.com/OschAI/VisioFirm) from the AI agent you
already use: Claude Code, Codex, Gemini CLI, Cursor, VS Code and any other
[MCP](https://modelcontextprotocol.io) client.

<p align="center">
  <img src="https://raw.githubusercontent.com/OschAI/visiofirm-mcp/main/docs/demo.webp" alt="Connecting an agent to VisioFirm over MCP, then labelling an image from Claude Code" width="900">
</p>

- **Sees what it labels.** Images come back with their boxes drawn and numbered.
- **Uses VisioFirm's models.** The agent runs the detector and segmenter with any prompt.
- **A person stays in charge.** The agent writes predictions for review, and final annotations only when
  you ask for them. Whatever deletes, invites or sends data out is a dry run until it is confirmed, every
  edit is credited to the agent, and a whole session can be undone. Your client sees which tools VisioFirm's
  own assistant would ask you about first, marked destructive, so one that asks before such a tool shows you
  the call and waits for your yes.
- **Keeps your credentials out of it.** No tool makes or shows a password, a token or a webhook's signing
  secret, or changes how an account signs in. The admin console's tools stay hidden until an administrator
  switches on **Agents may use admin tokens** there.
- **Always current.** The tools come from VisioFirm itself, so a VisioFirm upgrade brings new tools
  without updating this package.

## Part of VisioFirm

This is the MCP bridge for [VisioFirm](https://github.com/OschAI/VisioFirm), the open-source annotation
tool for computer vision. Install VisioFirm with `pip install visiofirm` or
`docker pull ghcr.io/oschai/visiofirm:latest`; its [MCP guide](https://github.com/OschAI/VisioFirm/blob/main/docs/guides/mcp.md)
covers connecting agents from its settings page. Issues with the tools themselves belong in the
[VisioFirm repository](https://github.com/OschAI/VisioFirm/issues).

## Requirements

- [VisioFirm](https://github.com/OschAI/VisioFirm), reachable over HTTP, with the **same first two
  numbers** as this package: any 2.0.x works with any other 2.0.x. When they differ, the server says so
  once on stderr, with what to install, and carries on.
- Python 3.11+, or [uv](https://docs.astral.sh/uv/) to run it without installing anything.

## Quick start

Create an access token in VisioFirm under **Settings → Security → Access tokens**, then:

```bash
pip install visiofirm-mcp
export VISIOFIRM_URL=http://localhost:8000 VISIOFIRM_API_KEY=vfp_...

visiofirm-mcp install claude-code   # or: visiofirm-mcp install --all
visiofirm-mcp doctor                # checks the URL, the token and the tools
```

When VisioFirm runs on the same machine, **Settings → Assistant & MCP** connects each detected agent
in one click instead.

For any other MCP client, add the server over stdio:

```json
{ "mcpServers": { "visiofirm": {
    "command": "uvx", "args": ["visiofirm-mcp"],
    "env": { "VISIOFIRM_URL": "http://localhost:8000", "VISIOFIRM_API_KEY": "vfp_..." } } } }
```

## Supported clients

`visiofirm-mcp install <id>` registers the server with:

`claude-code` · `codex` · `gemini-cli` · `qwen-code` · `grok` · `opencode` · `hermes` · `goose` ·
`claude-desktop` · `cursor` · `windsurf` · `lm-studio` · `vscode`

Config files are backed up before they change. Add `--dry-run` to preview, and use `uninstall <id>` to
remove the entry. `visiofirm-mcp clients` lists the agents found on this machine. Hermes and Goose keep
their settings in YAML, which needs `pip install "visiofirm-mcp[yaml]"`.

For Claude Desktop, `visiofirm-mcp bundle` writes a one-click `visiofirm.mcpb` that keeps the token in
the system keychain.

## Shared server

```bash
visiofirm-mcp serve --http --host 0.0.0.0 --port 8765 --url http://visiofirm.internal:8000
```

Clients connect to `http://<host>:8765/mcp` and send their own token as `Authorization: Bearer ...`,
so each person sees only their own projects.

**Start it without an API key.** With `--api-key`, or `VISIOFIRM_API_KEY` in its environment (the quick
start sets it: `unset VISIOFIRM_API_KEY`), a request without a token uses that key: anyone who can reach the
server then acts as its owner. The server warns about it on stderr when `--host` is not this machine alone.

VisioFirm checks the token when a client connects, so it has to be running. A message may be up to 64 MB, and
a token may have 1,000 sessions open; past that, its own least recently used one
ends, but never one with a call running.

## Configuration

| Flag | Environment | Purpose |
|---|---|---|
| `--url` | `VISIOFIRM_URL` | VisioFirm address (default `http://localhost:8000`) |
| `--api-key` | `VISIOFIRM_API_KEY` | Access token |
| `--project` | `VISIOFIRM_PROJECT` | Default project for tools that take one |
| `--source` | `VISIOFIRM_MCP_SOURCE` | Where uvx gets the server (default: PyPI) |
| | `VISIOFIRM_MCP_LOG` | Log level (default `WARNING`) |

## Development

```bash
uv venv && uv pip install -e ".[test]" /path/to/VisioFirm
.venv/bin/pytest -n 3 --dist loadfile
```

The tests start a real VisioFirm server and drive this one with the official MCP SDK's client, over stdio
and HTTP. `VISIOFIRM_PYTHON` names the Python that has VisioFirm, if it is another. The version comes from
the git tag: a release is `git tag v2.0.1`, pushed.

## Licence

Apache-2.0, like VisioFirm.
