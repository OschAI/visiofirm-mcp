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

import contextlib
import json
import logging
import secrets
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socket import socket
from typing import TypeGuard

from visiofirm_mcp.bridge import BridgeError, VisioFirm, connection
from visiofirm_mcp.json_object import JsonObject
from visiofirm_mcp.protocol import INTERNAL_ERROR, PARSE_ERROR, Session, failure, reply
from visiofirm_mcp.versions import VersionCheck

logger = logging.getLogger(__name__)

SESSION_NOT_FOUND, WRONG_TOKEN = -32001, -32002
# Of one token. Few clients say goodbye; past this, the one unused for longest ends.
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
    running: int = 0  # its requests being answered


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

    def handle_error(self, request: socket | tuple[bytes, socket], client_address: object) -> None:
        if isinstance(sys.exception(), ConnectionError):
            logger.debug("%s left before its answer", client_address)
        else:
            super().handle_error(request, client_address)

    def connect(self, token: str) -> tuple[str, Session]:
        """A new session, once VisioFirm has accepted its token: a caller without one takes no room here.

        It is small and never expires, as clients do not start again by themselves.
        """
        visiofirm = VisioFirm(self.url, token, transport=self._connection)
        try:
            visiofirm.username()
        except BridgeError as exc:
            if exc.status == HTTPStatus.UNAUTHORIZED:  # revoked: its sessions are of no more use
                with self._lock:
                    self._end_idle(token, keep=0)
            raise
        session = Session(
            visiofirm,
            default_project=self._default_project,
            track_session=self._track_session,
            check_version=self._check_version,
        )
        session_id = secrets.token_urlsafe(24)
        with self._lock:
            self._end_idle(token, keep=MAX_SESSIONS - 1)
            self._clients[session_id] = _Client(token, session)
        return session_id, session

    def _end_idle(self, token: str, *, keep: int) -> None:
        """End the token's sessions past ``keep``, but none with a request running. Needs the lock."""
        same = [key for key, client in self._clients.items() if client.token == token]
        idle = [key for key in same if not self._clients[key].running]
        for key in idle[: max(len(same) - keep, 0)]:
            del self._clients[key]

    @contextlib.contextmanager
    def using(self, session_id: str) -> Iterator[_Client | None]:
        """A session while a request of it runs; afterwards it is the one used last."""
        with self._lock:
            found = self._clients.get(session_id)
            if found:
                found.running += 1
        try:
            yield found
        finally:
            with self._lock:
                if found:
                    found.running -= 1
                    if self._clients.pop(session_id, None):  # unless it was ended meanwhile
                        self._clients[session_id] = found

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
            return
        with self.server.using(self._session_id()) as client:
            if self._allowed(client, token):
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
            return
        with self.server.using(self._session_id()) as client:
            if not self._allowed(client, token):
                return
            answer = _answers(client.session, message)
        self._answer(answer)  # no longer running once the client hears of it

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
        self._answer(_answers(session, message), {"Mcp-Session-Id": session_id})

    def _allowed(self, client: _Client | None, token: str) -> TypeGuard[_Client]:
        """Whether the caller may use this session; refused here if not."""
        if client is None:
            # Unknown or ended: tell the client to start over.
            self._refuse(HTTPStatus.NOT_FOUND, SESSION_NOT_FOUND, "Session not found; initialize again")
        elif client.token != token:
            self._refuse(HTTPStatus.FORBIDDEN, WRONG_TOKEN, "Token does not match this session")
        else:
            return True
        return False

    def _challenge(self) -> None:
        metadata = self._resource().rsplit("/mcp", 1)[0] + "/.well-known/oauth-protected-resource"
        challenge = {"WWW-Authenticate": f'Bearer resource_metadata="{metadata}"'}
        why = "VisioFirm accepts no request without an access token, nor one that is wrong, expired or revoked"
        self._send(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized", "error_description": why}, challenge)

    def _refuse(self, status: int, code: int, message: str) -> None:
        self._send(status, reply(None, failure(code, message)))

    def _answer(self, answer: object, headers: dict[str, str] | None = None) -> None:
        self._send(HTTPStatus.ACCEPTED if answer is None else HTTPStatus.OK, answer, headers)


def _starts(message: object) -> bool:
    batch = message if isinstance(message, list) else [message]
    return any(isinstance(item, dict) and item.get("method") == "initialize" for item in batch)
