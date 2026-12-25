"""The VisioFirm side: its tool catalogue and tool calls, over REST.

VisioFirm defines the tools (``GET /api/v1/agent/tools``) and runs them
(``POST /api/v1/agent/tools/{name}``). This module only speaks that API, so a
tool added to VisioFirm reaches every MCP client without a release here.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from urllib.parse import quote

import httpx

from visiofirm_mcp.json_object import JsonObject, json_object

logger = logging.getLogger(__name__)

USER_AGENT = "visiofirm-mcp"
# For what VisioFirm answers at once: its version, and whose token this is.
QUICK = 10.0


class BridgeError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Tool:
    """One tool, as VisioFirm describes it."""

    name: str
    description: str
    input_schema: JsonObject
    read_only: bool
    asks_first: bool  # a person should agree before it runs

    @classmethod
    def read(cls, value: object) -> Tool:
        found = json_object(value, "A tool")
        schema = found.get("input_schema") or {"type": "object", "properties": {}}
        return cls(
            name=str(found["name"]),
            description=str(found.get("description") or ""),
            input_schema=json_object(schema, "A tool's input schema"),
            read_only=found.get("scope") == "read",
            # A VisioFirm without ``asks_first`` says only which tools delete or replace.
            asks_first=bool(found.get("asks_first", found.get("destructive"))),
        )

    @property
    def arguments(self) -> JsonObject:
        return json_object(self.input_schema.get("properties") or {}, "A tool's properties")

    @property
    def required(self) -> list[str]:
        names = self.input_schema.get("required")
        return [str(name) for name in names] if isinstance(names, list) else []


def connection() -> httpx.HTTPTransport:
    """The sockets and TLS settings, about 0.6 MB: callers may share one, each with a client of its own.

    A refused connection (the server restarting) is tried twice more; a request
    that reached the server is never resent, so a tool call never runs twice.
    """
    return httpx.HTTPTransport(retries=2, limits=httpx.Limits(max_keepalive_connections=20))


class VisioFirm:
    """One caller's side of VisioFirm."""

    def __init__(
        self,
        url: str,
        api_key: str | None,
        *,
        timeout: float = 600.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.session_id: str | None = None
        self._timeout = timeout
        self._owns_connection = transport is None
        self._starting = threading.Lock()
        if api_key and not (api_key.isascii() and api_key.isprintable()):
            raise BridgeError("The access token has characters that no token has", 401)
        headers = {"User-Agent": USER_AGENT}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = httpx.Client(
            base_url=f"{self.url}/api/v1",
            headers=headers,
            transport=transport or connection(),
        )

    def _request(self, method: str, path: str, body: JsonObject | None = None, timeout: float | None = None) -> object:
        headers = {"X-VisioFirm-Agent-Session": self.session_id} if self.session_id else {}
        try:
            response = self._client.request(method, path, headers=headers, json=body, timeout=timeout or self._timeout)
        except (httpx.ReadError, httpx.ReadTimeout, httpx.RemoteProtocolError) as exc:
            raise BridgeError(
                f"The answer of VisioFirm at {self.url} was cut off: {exc}. It may have done what was asked, "
                "so look before asking again."
            ) from exc
        except httpx.HTTPError as exc:
            raise BridgeError(f"Cannot reach VisioFirm at {self.url}: {exc}") from exc
        if response.status_code >= 400:
            raise _refusal(response)
        try:
            found: object = response.json()
        except ValueError as exc:
            raise BridgeError(f"{self.url} did not answer as VisioFirm does: is the address right?") from exc
        return found

    def _object(
        self, method: str, path: str, body: JsonObject | None = None, timeout: float | None = None
    ) -> JsonObject:
        return json_object(self._request(method, path, body, timeout), f"The answer to {path}")

    # ---------------------------------------------------------------- API
    def version(self) -> str:
        return str(self._object("GET", "/health", timeout=QUICK).get("version"))

    def username(self) -> str:
        return str(self._object("GET", "/me", timeout=QUICK).get("username"))

    def tools(self) -> list[Tool]:
        found = self._request("GET", "/agent/tools")
        if not isinstance(found, list):
            raise BridgeError(f"{self.url} did not answer with a list of tools")
        return [Tool.read(item) for item in found]

    def call(self, name: str, arguments: JsonObject) -> JsonObject:
        # The name is the agent's: encoded, dots too, it cannot lead to another address.
        path = quote(name, safe="").replace(".", "%2E")
        return self._object("POST", f"/agent/tools/{path}", {"arguments": arguments})

    def ensure_session(self, title: str, project: str | None = None) -> None:
        """Open an agent session, once: it gives provenance ("agent:<id>") and undo. Optional, so
        a VisioFirm that refuses one is worked with all the same."""
        with self._starting:
            if self.session_id is not None:
                return
            body: JsonObject = {"channel": "mcp", "title": title[:200], "project": project}
            try:
                self.session_id = str(self._object("POST", "/agent/sessions", body)["id"])
            except (BridgeError, ValueError, KeyError) as exc:
                logger.warning("No agent session, so edits are not credited to the agent: %s", exc)

    def close(self) -> None:
        if self._owns_connection:  # one it was lent serves others too
            self._client.close()


def _refusal(response: httpx.Response) -> BridgeError:
    """What VisioFirm said, with the incident (of a 5xx) and request an administrator can look up."""
    try:
        body = json_object(response.json(), "The answer")
    except ValueError:
        body = {"detail": response.text[:300]}
    refs = [f"incident {body['incident']}"] if body.get("incident") else []
    request_id = body.get("request_id") or response.headers.get("X-Request-ID")
    if request_id:
        refs.append(f"request {request_id}")
    suffix = f" ({', '.join(refs)})" if refs else ""
    return BridgeError(
        f"VisioFirm refused ({response.status_code}): {body.get('detail')}{suffix}", response.status_code
    )
