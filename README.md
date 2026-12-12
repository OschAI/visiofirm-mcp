# visiofirm-mcp

An [MCP](https://modelcontextprotocol.io) server for [VisioFirm](https://github.com/OschAI/VisioFirm):
label computer-vision datasets from the AI agent you already use, on the subscription you already pay for.

The agent sees images with their boxes drawn and numbered. It runs VisioFirm's detector and
segmenter with any prompt, writes **predictions** (which a person reviews before they become ground truth),
flags images it is unsure about, and commits dataset versions. Destructive tools return a dry run unless
the agent passes `confirm: true`, and every edit is recorded as the agent's, so a whole session can be undone.

The tools come from VisioFirm itself (`GET /api/v1/agent/tools`), so a new VisioFirm release brings
new tools without updating this package.

## Install

Nothing needs installing beforehand: agents start the server with [uvx](https://docs.astral.sh/uv/),
which fetches it on first use and caches it. You only need `uv` itself
(`curl -LsSf https://astral.sh/uv/install.sh | sh`, or `pip install uv`).

```bash
uvx --from git+https://github.com/OschAI/visiofirm-mcp.git visiofirm-mcp --version
```

To install it instead, or to use the `visiofirm-mcp` command below:

```bash
pip install git+https://github.com/OschAI/visiofirm-mcp.git
```

Once it is on PyPI, these become `uvx visiofirm-mcp` and `pip install visiofirm-mcp`.

Create a token in VisioFirm (**Settings → Assistant & MCP** connects agents for you, or **Settings → Security → Access tokens**), then
register the server with your agents:

```bash
export VISIOFIRM_URL=http://localhost:8000 VISIOFIRM_API_KEY=vfp_...
visiofirm-mcp clients            # which agents are installed here
visiofirm-mcp install claude-code
visiofirm-mcp install --all      # every agent detected on this machine
visiofirm-mcp doctor             # check the URL, the token and the tools
```

If VisioFirm runs on the same machine as your browser, **Settings → Assistant → MCP** does all of
this for you with one click per agent.

## Supported clients

| Client | `install` id | How it is registered |
|---|---|---|
| Claude Code | `claude-code` | `claude mcp add -s user` |
| Codex CLI / app | `codex` | `codex mcp add` (`~/.codex/config.toml`) |
| Grok Build | `grok` | `grok mcp add -s user` (`~/.grok/config.toml`) |
| Qwen Code | `qwen-code` | `~/.qwen/settings.json` |
| Gemini CLI | `gemini-cli` | `~/.gemini/settings.json` |
| opencode | `opencode` | `~/.config/opencode/opencode.json[c]` |
| Hermes Agent | `hermes` | `~/.hermes/config.yaml` (run `/reload-mcp` after) |
| Goose | `goose` | `~/.config/goose/config.yaml` |
| Claude Desktop | `claude-desktop` | `claude_desktop_config.json`, or the `.mcpb` bundle |
| Cursor | `cursor` | `~/.cursor/mcp.json` |
| Windsurf | `windsurf` | `~/.codeium/windsurf/mcp_config.json` |
| LM Studio | `lm-studio` | `~/.lmstudio/mcp.json` |
| VS Code | `vscode` | `code --add-mcp` |

`install` registers the copy installed on this machine; `--launcher uvx` registers the uvx command
instead. The snippets `clients` prints, and those VisioFirm shows, use uvx, since they are meant for
machines where nothing is installed yet. `--source` (or `VISIOFIRM_MCP_SOURCE`) says where uvx gets the
server: a PyPI name, a git URL or a path.

Config files are backed up before they are changed. `visiofirm-mcp install <id> --dry-run` prints what
would be written instead, and `visiofirm-mcp uninstall <id>` removes the entry again.

Anything else that speaks MCP works with the generic stdio form:

```json
{ "mcpServers": { "visiofirm": {
    "command": "uvx",
    "args": ["--from", "git+https://github.com/OschAI/visiofirm-mcp.git", "visiofirm-mcp"],
    "env": { "VISIOFIRM_URL": "http://localhost:8000", "VISIOFIRM_API_KEY": "vfp_..." } } } }
```

With the package installed, `"command": "visiofirm-mcp"` and no `args` works as well.

### Claude Desktop, one click

```bash
visiofirm-mcp bundle --default-url http://localhost:8000    # writes visiofirm.mcpb
```

Double-click `visiofirm.mcpb`. Claude Desktop asks for the URL and the token and keeps the token in the
system keychain. The bundle carries its own dependencies.

## Remote server (a team, ChatGPT)

```bash
visiofirm-mcp serve --http --host 0.0.0.0 --port 8765 --url http://visiofirm.internal:8000
```

Each client sends its **own** token as `Authorization: Bearer ...`, which is passed through to
VisioFirm, so everyone sees only their own projects. Point clients at `http://<host>:8765/mcp`
(`visiofirm-mcp install qwen-code --remote-url https://mcp.example.com/mcp`). ChatGPT connectors need a
public HTTPS address and OAuth, which VisioFirm Enterprise provides; the server advertises it at
`/.well-known/oauth-protected-resource`.

## Settings

| Flag | Environment | |
|---|---|---|
| `--url` | `VISIOFIRM_URL` | VisioFirm base URL (default `http://localhost:8000`) |
| `--api-key` | `VISIOFIRM_API_KEY` | API key or access token |
| `--project` | `VISIOFIRM_PROJECT` | Default project, so tools need not name it |
| `--source` | `VISIOFIRM_MCP_SOURCE` | Where uvx gets the server (default: this repository) |
| | `VISIOFIRM_MCP_LOG` | Log level on stderr (default `WARNING`) |

## Development

```bash
pip install -e ".[test]"
VISIOFIRM_PYTHON=/path/to/visiofirm/venv/bin/python pytest
```

The tests start a real VisioFirm server and drive this one with the official MCP SDK client, over stdio
and HTTP. The installer tests run in a throwaway `HOME`, using the real `claude`, `codex`, `grok` and
`opencode` binaries when they are installed.

## Licence

Apache-2.0, like VisioFirm.
