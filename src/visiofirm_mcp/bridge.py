"""The VisioFirm side: its tool catalogue and tool calls, over REST.

VisioFirm defines the tools (``GET /api/v1/agent/tools``) and runs them
(``POST /api/v1/agent/tools/{name}``). This module only speaks that API, so a
tool added to VisioFirm reaches every MCP client without a release here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

USER_AGENT = "visiofirm-mcp"


class BridgeError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class VisioFirm:
    url: str
    api_key: str | None
    timeout: float = 600.0
    session_id: str | None = None
    _client: httpx.Client | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.url = self.url.rstrip("/")

    @property
    def client(self) -> httpx.Client:
        if self._client is None:
            headers = {"User-Agent": USER_AGENT}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            # A refused connection (the server restarting) is tried twice more; a request
            # that reached the server is never resent, so a tool call never runs twice.
            self._client = httpx.Client(
                base_url=f"{self.url}/api/v1",
                headers=headers,
                timeout=self.timeout,
                transport=httpx.HTTPTransport(retries=2),
            )
        return self._client

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = kwargs.pop("headers", {})
        if self.session_id:
            headers["X-VisioFirm-Agent-Session"] = self.session_id
        try:
            response = self.client.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise BridgeError(f"Cannot reach VisioFirm at {self.url}: {exc}") from exc
        if response.status_code >= 400:
            try:
                body = response.json()
            except ValueError:
                body = {"detail": response.text[:300]}
            # A 5xx names the incident an administrator finds under Incidents; any error, its request.
            refs = [f"incident {body['incident']}"] if body.get("incident") else []
            request_id = body.get("request_id") or response.headers.get("X-Request-ID")
            if request_id:
                refs.append(f"request {request_id}")
            suffix = f" ({', '.join(refs)})" if refs else ""
            raise BridgeError(
                f"VisioFirm refused ({response.status_code}): {body.get('detail')}{suffix}", response.status_code
            )
        return response.json() if response.content else None

    # ---------------------------------------------------------------- API
    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health")

    def me(self) -> dict[str, Any]:
        return self._request("GET", "/me")

    def tools(self) -> list[dict[str, Any]]:
        return self._request("GET", "/agent/tools")

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", f"/agent/tools/{name}", json={"arguments": arguments or {}})

    def start_session(self, title: str, project: str | None = None) -> str | None:
        """An agent session gives provenance ("agent:<id>") and undo; optional."""
        try:
            found = self._request(
                "POST", "/agent/sessions", json={"channel": "mcp", "title": title[:200], "project": project}
            )
        except BridgeError:
            return None
        self.session_id = found.get("id")
        return self.session_id

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
