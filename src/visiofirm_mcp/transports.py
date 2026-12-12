"""stdio and streamable-HTTP transports for :class:`~visiofirm_mcp.protocol.Session`.

**stdio**: newline-delimited JSON-RPC on stdin/stdout, one session for the
process, authenticated with the API key it was started with. This is what
Claude Code, Codex, Qwen Code, Grok Build, opencode, Hermes and Claude Desktop
launch.

**HTTP**: ``POST /mcp`` with JSON responses (the streamable-HTTP transport's
JSON mode). Each client authenticates with its own ``Authorization: Bearer``
token -- a VisioFirm API key or an OAuth token VisioFirm issued -- which is
forwarded, so one server can serve a whole team. Sessions are tracked by the
``Mcp-Session-Id`` header. ``/.well-known/oauth-protected-resource`` points
OAuth-capable clients (ChatGPT connectors, Claude) at VisioFirm's authorisation
server when it has one.
"""

from __future__ import annotations

import json
import logging
import secrets
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from visiofirm_mcp.bridge import VisioFirm
from visiofirm_mcp.protocol import PARSE_ERROR, Session, _error

logger = logging.getLogger(__name__)


# -------------------------------------------------------------------------- stdio
def serve_stdio(session: Session) -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            _write(_error(None, PARSE_ERROR, "Invalid JSON"))
            continue
        batch = message if isinstance(message, list) else [message]
        replies = [r for r in (session.handle(m) for m in batch) if r is not None]
        if replies:
            _write(replies if isinstance(message, list) else replies[0])
    session.visiofirm.close()


def _write(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()


# --------------------------------------------------------------------------- http
class _State:
    def __init__(self, url: str, api_key: str | None, default_project: str | None, public_url: str | None) -> None:
        self.url = url
        self.api_key = api_key
        self.default_project = default_project
        self.public_url = public_url
        self.sessions: dict[str, tuple[str, Session]] = {}
        self.lock = threading.Lock()


def serve_http(
    url: str,
    *,
    host: str,
    port: int,
    api_key: str | None = None,
    default_project: str | None = None,
    public_url: str | None = None,
) -> ThreadingHTTPServer:
    state = _State(url, api_key, default_project, public_url)

    class Handler(BaseHTTPRequestHandler):
        server_version = "visiofirm-mcp"

        def log_message(self, fmt: str, *args: Any) -> None:
            logger.debug(fmt, *args)

        def _send(self, status: int, body: Any = None, headers: dict[str, str] | None = None) -> None:
            data = b"" if body is None else json.dumps(body).encode()
            self.send_response(status)
            if body is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if data:
                self.wfile.write(data)

        def _resource(self) -> str:
            return state.public_url or f"http://{self.headers.get('Host', f'{host}:{port}')}/mcp"

        def _token(self) -> str | None:
            auth = self.headers.get("Authorization", "")
            if auth.lower().startswith("bearer "):
                return auth[7:].strip()
            return state.api_key

        def do_GET(self) -> None:
            if self.path.startswith("/.well-known/oauth-protected-resource"):
                self._send(
                    200,
                    {
                        "resource": self._resource(),
                        "authorization_servers": [state.url],
                        "bearer_methods_supported": ["header"],
                        "scopes_supported": ["read", "write"],
                    },
                )
            elif self.path in ("/health", "/healthz"):
                self._send(200, {"status": "ok"})
            else:
                # No server-initiated stream: this server never sends requests to the client.
                self._send(HTTPStatus.METHOD_NOT_ALLOWED, headers={"Allow": "POST, DELETE"})

        def do_DELETE(self) -> None:
            session_id = self.headers.get("Mcp-Session-Id")
            with state.lock:
                found = state.sessions.pop(session_id or "", None)
            if found:
                found[1].visiofirm.close()
            self._send(200 if found else 404)

        def do_POST(self) -> None:
            if self.path.split("?")[0] != "/mcp":
                self._send(404)
                return
            token = self._token()
            if not token:
                self._send(
                    401,
                    {"error": "unauthorized"},
                    {
                        "WWW-Authenticate": f'Bearer resource_metadata="{self._resource().rsplit("/mcp", 1)[0]}'
                        '/.well-known/oauth-protected-resource"'
                    },
                )
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                message = json.loads(self.rfile.read(length) or b"null")
            except json.JSONDecodeError:
                self._send(400, _error(None, PARSE_ERROR, "Invalid JSON"))
                return
            batch = message if isinstance(message, list) else [message]
            is_initialize = any(isinstance(m, dict) and m.get("method") == "initialize" for m in batch)
            session_id = self.headers.get("Mcp-Session-Id")
            headers: dict[str, str] = {}
            with state.lock:
                if is_initialize:
                    session_id = secrets.token_urlsafe(24)
                    session = Session(VisioFirm(state.url, token), default_project=state.default_project)
                    state.sessions[session_id] = (token, session)
                    headers["Mcp-Session-Id"] = session_id
                else:
                    found = state.sessions.get(session_id or "")
                    if found is None:
                        # Unknown or expired session: tell the client to start over.
                        self._send(404, _error(None, -32001, "Session not found; initialize again"))
                        return
                    if found[0] != token:
                        self._send(403, _error(None, -32002, "Token does not match this session"))
                        return
                    session = found[1]
            replies = [r for r in (session.handle(m) for m in batch) if r is not None]
            if not replies:
                self._send(202, headers=headers)
                return
            self._send(200, replies if isinstance(message, list) else replies[0], headers)

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server
