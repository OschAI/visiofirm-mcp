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
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from visiofirm_mcp.bridge import BridgeError, VisioFirm, connection
from visiofirm_mcp.json_object import JsonObject
from visiofirm_mcp.protocol import INTERNAL_ERROR, PARSE_ERROR, Session, failure, reply
from visiofirm_mcp.versions import VersionCheck

logger = logging.getLogger(__name__)

SESSION_NOT_FOUND, WRONG_TOKEN = -32001, -32002
# Of one token. Few clients say goodbye; past this, the session its owner has left unused for longest ends.
MAX_SESSIONS = 1000
# Of one message. A tool call may carry images, in base64: about 48 MB of them.
MAX_BYTES = 64 * 1024 * 1024


def _answers(session: Session, message: object) -> object:
    """The reply to a message or to a batch; None when nothing in it wants one."""
    if not isinstance(message, list):
        return session.handle(message)
    return [answer for answer in map(session.handle, message) if answer is not None] or None


# -------------------------------------------------------------------------- stdio
def serve_stdio(session: Session) -> None:
    for line in sys.stdin.buffer:  # bytes: JSON is UTF-8, whatever the system's own encoding
        if not line.strip():
            continue
        try:
            message: object = json.loads(line)
        except (ValueError, RecursionError):
            answer: object = reply(None, failure(PARSE_ERROR, "Invalid JSON"))
        else:
            answer = _answers(session, message)
        if answer is not None:
            print(json.dumps(answer, separators=(",", ":")), flush=True)
    session.visiofirm.close()


# --------------------------------------------------------------------------- http
@dataclass
class _Client:
    token: str
    session: Session


class HttpServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        url: str,
        *,
        host: str,
        port: int,
        api_key: str | None = None,
        default_project: str | None = None,
        public_url: str | None = None,
        track_session: bool = True,
    ) -> None:
        super().__init__((host, port), _Handler)
        self.url = url
        self.api_key = api_key
        self._default_project = default_project
        self.public_url = public_url
        self._track_session = track_session
        self._check_version = VersionCheck()
        self._connection = connection()
        # The one used last is at the end.
        self._clients: dict[str, _Client] = {}
        self._lock = threading.Lock()

    def connect(self, token: str) -> tuple[str, Session]:
        """A new session, once VisioFirm has accepted its token: a caller without one takes no room here.

        It is small and never expires, as clients do not start again by themselves.
        """
        visiofirm = VisioFirm(self.url, token, transport=self._connection)
        visiofirm.username()
        session = Session(
            visiofirm,
            default_project=self._default_project,
            track_session=self._track_session,
            check_version=self._check_version,
        )
        session_id = secrets.token_urlsafe(24)
        with self._lock:
            same = [key for key, client in self._clients.items() if client.token == token]
            for key in same[: len(same) + 1 - MAX_SESSIONS]:
                del self._clients[key]
            self._clients[session_id] = _Client(token, session)
        return session_id, session

    def client(self, session_id: str) -> _Client | None:
        with self._lock:
            found = self._clients.pop(session_id, None)
            if found:
                self._clients[session_id] = found
            return found

    def disconnect(self, session_id: str) -> None:
        with self._lock:
            self._clients.pop(session_id, None)


class _Handler(BaseHTTPRequestHandler):
    server: HttpServer
    server_version = "visiofirm-mcp"

    def log_message(self, format: str, *args: object) -> None:
        logger.debug(format, *args)

    def _send(self, status: int, body: object = None, headers: dict[str, str] | None = None) -> None:
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        if body is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _resource(self) -> str:
        host, port = self.server.server_address[:2]
        return self.server.public_url or f"http://{self.headers.get('Host', f'{host!s}:{port}')}/mcp"

    def _token(self) -> str | None:
        """The caller's own token, else the server's: never lent to a web page, which has an Origin."""
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return None if "Origin" in self.headers else self.server.api_key

    def _session_id(self) -> str:
        return self.headers.get("Mcp-Session-Id", "")

    def do_GET(self) -> None:
        if self.path.startswith("/.well-known/oauth-protected-resource"):
            described: JsonObject = {
                "resource": self._resource(),
                "authorization_servers": [self.server.url],
                "bearer_methods_supported": ["header"],
                "scopes_supported": ["read", "write"],
            }
            self._send(HTTPStatus.OK, described)
        elif self.path in ("/health", "/healthz"):
            self._send(HTTPStatus.OK, {"status": "ok"})
        else:
            # No server-initiated stream: this server never sends requests to the client.
            self._send(HTTPStatus.METHOD_NOT_ALLOWED, headers={"Allow": "POST, DELETE"})

    def do_DELETE(self) -> None:
        token = self._token()
        if not token:
            self._challenge()
        elif self._client(token):
            self.server.disconnect(self._session_id())
            self._send(HTTPStatus.OK)

    def do_POST(self) -> None:
        if self.path.split("?")[0] != "/mcp":
            self._send(HTTPStatus.NOT_FOUND)
            return
        token = self._token()
        if not token:
            self._challenge()
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BYTES:
                self._refuse(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, PARSE_ERROR, f"More than {MAX_BYTES} bytes")
                return
            # A negative length reads nothing, which is not JSON either.
            message: object = json.loads(self.rfile.read(max(length, 0)))
        except (ValueError, RecursionError):
            self._refuse(HTTPStatus.BAD_REQUEST, PARSE_ERROR, "Invalid JSON")
            return
        if _starts(message):
            self._start(token, message)
        elif client := self._client(token):
            self._answer(client.session, message)

    def _start(self, token: str, message: object) -> None:
        try:
            session_id, session = self.server.connect(token)
        except (BridgeError, ValueError) as exc:
            status = exc.status if isinstance(exc, BridgeError) else None
            if status == HTTPStatus.UNAUTHORIZED:
                self._challenge()
            else:
                forbidden = status == HTTPStatus.FORBIDDEN
                self._refuse(
                    HTTPStatus.FORBIDDEN if forbidden else HTTPStatus.SERVICE_UNAVAILABLE, INTERNAL_ERROR, str(exc)
                )
            return
        self._answer(session, message, {"Mcp-Session-Id": session_id})

    def _client(self, token: str) -> _Client | None:
        """The caller's session; None once it has been refused."""
        client = self.server.client(self._session_id())
        if client is None:
            # Unknown or ended: tell the client to start over.
            self._refuse(HTTPStatus.NOT_FOUND, SESSION_NOT_FOUND, "Session not found; initialize again")
        elif client.token != token:
            self._refuse(HTTPStatus.FORBIDDEN, WRONG_TOKEN, "Token does not match this session")
            return None
        return client

    def _challenge(self) -> None:
        metadata = self._resource().rsplit("/mcp", 1)[0] + "/.well-known/oauth-protected-resource"
        challenge = {"WWW-Authenticate": f'Bearer resource_metadata="{metadata}"'}
        self._send(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"}, challenge)

    def _refuse(self, status: int, code: int, message: str) -> None:
        self._send(status, reply(None, failure(code, message)))

    def _answer(self, session: Session, message: object, headers: dict[str, str] | None = None) -> None:
        answer = _answers(session, message)
        self._send(HTTPStatus.ACCEPTED if answer is None else HTTPStatus.OK, answer, headers)


def _starts(message: object) -> bool:
    batch = message if isinstance(message, list) else [message]
    return any(isinstance(item, dict) and item.get("method") == "initialize" for item in batch)
