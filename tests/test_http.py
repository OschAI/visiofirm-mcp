"""The shared HTTP server: each client with its own token and session."""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading

import httpx
import pytest
from mcp import Client, ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from visiofirm_mcp.transports import HttpServer


@contextlib.contextmanager
def serving(url: str, **options):
    server = HttpServer(url, host="127.0.0.1", port=0, **options)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", server
    finally:
        server.shutdown()
        server.server_close()


INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}},
}
LISTED = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}


@pytest.fixture
def http_server(visiofirm):
    with serving(visiofirm["url"]) as (address, _):
        yield address


def test_http_with_sdk_client(visiofirm, http_server):
    async def go():
        headers = {"Authorization": f"Bearer {visiofirm['key']}"}
        async with (
            create_mcp_http_client(headers=headers) as http,
            streamable_http_client(f"{http_server}/mcp", http_client=http) as streams,
            ClientSession(streams[0], streams[1]) as session,
        ):
            await session.initialize()
            tools = (await session.list_tools()).tools
            out = await session.call_tool("list_projects", {})
            return len(tools), out.content[0].text

    count, text = asyncio.run(go())
    assert count >= 28 and visiofirm["project"] in text


def test_http_auth_and_sessions(visiofirm, http_server):
    # No token: 401 pointing at the protected-resource metadata, for OAuth clients.
    response = httpx.post(f"{http_server}/mcp", json=INIT)
    assert response.status_code == 401 and "resource_metadata" in response.headers["www-authenticate"]
    meta = httpx.get(f"{http_server}/.well-known/oauth-protected-resource").json()
    assert meta["authorization_servers"] == [visiofirm["url"]]

    mine = {"Authorization": f"Bearer {visiofirm['key']}"}
    response = httpx.post(f"{http_server}/mcp", json=INIT, headers=mine)
    session_id = response.headers["mcp-session-id"]
    assert response.json()["result"]["protocolVersion"] == "2025-06-18"
    # Another person's token cannot ride on this session.
    theirs = {"Authorization": f"Bearer {visiofirm['other_key']}", "Mcp-Session-Id": session_id}
    assert httpx.post(f"{http_server}/mcp", json=LISTED, headers=theirs).status_code == 403
    # Unknown session: 404, so the client re-initialises.
    assert httpx.post(f"{http_server}/mcp", json=LISTED, headers={**mine, "Mcp-Session-Id": "nope"}).status_code == 404
    # The other user sees only their own projects through their own session.
    other_init = httpx.post(f"{http_server}/mcp", json=INIT, headers={"Authorization": theirs["Authorization"]})
    other_session = other_init.headers["mcp-session-id"]
    call = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_projects", "arguments": {}}}
    out = httpx.post(
        f"{http_server}/mcp",
        json=call,
        headers={"Authorization": theirs["Authorization"], "Mcp-Session-Id": other_session},
    ).json()
    assert visiofirm["project"] not in json.dumps(out)
    # Notifications get 202; DELETE ends the session.
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert (
        httpx.post(f"{http_server}/mcp", json=note, headers={**mine, "Mcp-Session-Id": session_id}).status_code == 202
    )
    assert httpx.delete(f"{http_server}/mcp", headers={**mine, "Mcp-Session-Id": session_id}).status_code == 200
    assert (
        httpx.post(f"{http_server}/mcp", json=LISTED, headers={**mine, "Mcp-Session-Id": session_id}).status_code == 404
    )
    # GET (server-initiated stream) is not offered.
    assert httpx.get(f"{http_server}/mcp").status_code == 405


def test_a_client_of_a_later_protocol_falls_back_over_http(visiofirm, http_server):
    async def go():
        headers = {"Authorization": f"Bearer {visiofirm['key']}"}
        async with (
            create_mcp_http_client(headers=headers) as http,
            Client(streamable_http_client(f"{http_server}/mcp", http_client=http)) as client,
        ):
            assert client.protocol_version == "2025-11-25"
            return len((await client.list_tools()).tools)

    assert asyncio.run(go()) >= 28


def test_what_is_not_a_message_is_refused():
    with serving("http://127.0.0.1:9", api_key="vfp_x") as (address, _):
        for content in (b"{", b"", b"\xff"):
            refused = httpx.post(f"{address}/mcp", content=content)
            assert refused.status_code == 400 and refused.json()["error"]["code"] == -32700
        assert httpx.post(f"{address}/other", json=INIT).status_code == 404
        assert httpx.get(f"{address}/health").json() == {"status": "ok"}


def test_the_servers_own_token_is_not_lent_to_a_web_page():
    """A page that rebinds its name to this address would otherwise act as the server's owner."""
    with serving("http://127.0.0.1:9", api_key="vfp_x") as (address, _):
        assert httpx.post(f"{address}/mcp", json=INIT).status_code == 200
        page = {"Origin": "http://page.example"}
        assert httpx.post(f"{address}/mcp", json=INIT, headers=page).status_code == 401
        mine = {**page, "Authorization": "Bearer vfp_mine"}
        assert httpx.post(f"{address}/mcp", json=INIT, headers=mine).status_code == 200


def test_a_client_silent_for_a_day_is_forgotten(monkeypatch):
    with serving("http://127.0.0.1:9", api_key="vfp_x") as (address, server):
        first = httpx.post(f"{address}/mcp", json=INIT).headers["mcp-session-id"]
        assert server.client(first)
        monkeypatch.setattr("visiofirm_mcp.transports.IDLE_SECONDS", -1)
        second = httpx.post(f"{address}/mcp", json=INIT).headers["mcp-session-id"]
        assert server.client(first) is None and server.client(second)
