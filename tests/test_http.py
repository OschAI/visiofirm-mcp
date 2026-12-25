"""The shared HTTP server: each client with its own token and session."""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fake_visiofirm import fake_visiofirm
from mcp import Client, ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from visiofirm_mcp import cli, transports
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
    assert "expired" in response.json()["error_description"]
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


def test_a_client_that_leaves_during_its_answer_is_no_error(capfd):
    text = [{"type": "text", "text": "x" * 5_000_000}]
    with fake_visiofirm(agent__tools__ok={"content": text}) as (url, _), serving(url) as (address, server):
        headers = {"Authorization": "Bearer vfp_x"}
        headers["Mcp-Session-Id"] = httpx.post(f"{address}/mcp", json=INIT, headers=headers).headers["mcp-session-id"]
        call = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ok"}}
        left = threading.Event()
        ended = server.shutdown_request
        server.shutdown_request = lambda request: (ended(request), left.set())
        with httpx.stream("POST", f"{address}/mcp", json=call, headers=headers) as answer:
            assert answer.status_code == 200
        assert left.wait(10)
        ping = {"jsonrpc": "2.0", "id": 4, "method": "ping"}
        assert httpx.post(f"{address}/mcp", json=ping, headers=headers).json()["result"] == {}
    assert "Traceback" not in capfd.readouterr().err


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


def _start(address: str, token: str | None = "vfp_x", **headers: str) -> httpx.Response:
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.post(f"{address}/mcp", json=INIT, headers=headers)


def _ping(address: str, session_id: str, token: str = "vfp_x") -> int:
    headers = {"Authorization": f"Bearer {token}", "Mcp-Session-Id": session_id}
    return httpx.post(f"{address}/mcp", json={"jsonrpc": "2.0", "id": 9, "method": "ping"}, headers=headers).status_code


def test_the_servers_own_token_is_not_lent_to_a_web_page():
    """A page that rebinds its name to this address would otherwise act as the server's owner."""
    with fake_visiofirm() as (url, _), serving(url, api_key="vfp_x") as (address, _):
        assert _start(address, None).status_code == 200
        assert _start(address, None, Origin="http://page.example").status_code == 401
        assert _start(address, "vfp_mine", Origin="http://page.example").status_code == 200


def test_a_token_visiofirm_refuses_starts_nothing():
    with fake_visiofirm() as (url, fake), serving(url) as (address, server):
        for _ in range(3):
            refused = _start(address, "junk")
            assert refused.status_code == 401 and "resource_metadata" in refused.headers["www-authenticate"]
            assert "mcp-session-id" not in refused.headers
        assert fake.asked == ["/me"] * 3 and not server._clients


def test_a_token_no_header_can_hold_is_refused():
    with fake_visiofirm() as (url, fake), serving(url) as (address, _):
        for token in ("vfp_\xe9", "vfp_\x01"):
            sent = {b"Authorization": f"Bearer {token}".encode("latin-1")}
            assert httpx.post(f"{address}/mcp", json=INIT, headers=sent).status_code == 401
        assert not fake.asked


def test_an_unreachable_visiofirm_is_said_at_the_start():
    with serving("http://127.0.0.1:9") as (address, _):
        refused = _start(address)
        assert refused.status_code == 503
        assert "Cannot reach VisioFirm" in refused.json()["error"]["message"]


def test_sessions_are_capped_for_each_token(monkeypatch):
    """The one unused for longest goes, and never someone else's."""
    monkeypatch.setattr(transports, "MAX_SESSIONS", 2)
    with fake_visiofirm() as (url, _), serving(url) as (address, _):
        theirs = _start(address, "vfp_other").headers["mcp-session-id"]
        first, second = (_start(address).headers["mcp-session-id"] for _ in range(2))
        assert _ping(address, first) == 200  # so the second is the older one
        third = _start(address).headers["mcp-session-id"]
        assert [_ping(address, one) for one in (first, second, third)] == [200, 404, 200]
        assert _ping(address, theirs, "vfp_other") == 200


def _call(address: str, session_id: str, tool: str) -> httpx.Response:
    call = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": tool}}
    return httpx.post(
        f"{address}/mcp", json=call, headers={"Authorization": "Bearer vfp_x", "Mcp-Session-Id": session_id}, timeout=20
    )


def test_a_session_with_a_call_running_is_not_ended(monkeypatch):
    monkeypatch.setattr(transports, "MAX_SESSIONS", 2)
    with fake_visiofirm() as (url, fake), serving(url) as (address, _), ThreadPoolExecutor() as pool:
        busy, idle = (_start(address).headers["mcp-session-id"] for _ in range(2))
        running = pool.submit(_call, address, busy, "slow")
        assert fake.started.acquire(timeout=5)
        assert _ping(address, idle) == 200  # used since the call began
        newer = _start(address).headers["mcp-session-id"]
        assert [_ping(address, one) for one in (busy, idle, newer)] == [200, 404, 200]
        fake.finish.set()
        assert "result" in running.result().json()
        # Used when its call ended, so it is not the next to go either.
        _start(address)
        assert [_ping(address, one) for one in (busy, newer)] == [200, 404]


def test_busy_sessions_may_go_over_the_limit(monkeypatch):
    monkeypatch.setattr(transports, "MAX_SESSIONS", 1)
    with fake_visiofirm() as (url, fake), serving(url) as (address, server), ThreadPoolExecutor() as pool:
        busy = _start(address).headers["mcp-session-id"]
        running = pool.submit(_call, address, busy, "slow")
        assert fake.started.acquire(timeout=5)
        for _ in range(3):
            _start(address)
        assert len(server._clients) == 2 and busy in server._clients
        fake.finish.set()
        assert "result" in running.result().json()
        _start(address)
        assert len(server._clients) == 1


def test_a_token_visiofirm_no_longer_accepts_loses_its_sessions():
    with fake_visiofirm() as (url, fake), serving(url) as (address, server):
        _start(address)
        theirs = _start(address, "vfp_other").headers["mcp-session-id"]
        fake.revoked = True
        assert _start(address).status_code == 401
        assert list(server._clients) == [theirs]


def test_a_session_does_not_expire_and_keeps_its_agent_session():
    with fake_visiofirm() as (url, fake), serving(url) as (address, _):
        session_id = _start(address).headers["mcp-session-id"]
        assert "result" in _call(address, session_id, "ok").json()
        for _ in range(50):
            _start(address)
        assert "result" in _call(address, session_id, "ok").json()
        assert fake.asked.count("/agent/sessions") == 1  # the same one, so its work can still be undone


def test_ending_a_session_takes_its_token():
    with fake_visiofirm() as (url, _), serving(url) as (address, _):
        session_id = _start(address).headers["mcp-session-id"]
        for token, status in ((None, 401), ("vfp_other", 403), ("vfp_x", 200), ("vfp_x", 404)):
            headers = {"Mcp-Session-Id": session_id, **({"Authorization": f"Bearer {token}"} if token else {})}
            assert httpx.delete(f"{address}/mcp", headers=headers).status_code == status


@pytest.mark.parametrize("length,status", [("-1", 400), ("x", 400), (str(10**9), 413)])
def test_a_wrong_length_is_refused_unread(length, status):
    with serving("http://127.0.0.1:9") as (address, server):
        with socket.create_connection(("127.0.0.1", server.server_port), timeout=5) as raw:
            raw.sendall(
                f"POST /mcp HTTP/1.1\r\nAuthorization: Bearer vfp_x\r\nContent-Length: {length}\r\n\r\n".encode()
            )
            assert raw.recv(100).split()[1] == str(status).encode()


@pytest.mark.parametrize(
    "host,key,warned",
    [("0.0.0.0", "vfp_x", True), ("mcp.example", "vfp_x", True), ("0.0.0.0", None, False), ("::1", "vfp_x", False)]
    + [(host, "vfp_x", False) for host in ("127.0.0.1", "localhost")],
)
def test_lending_the_key_to_a_network_is_warned_about(monkeypatch, capsys, host, key, warned):
    class Stopped:
        server_port = 1

        def __init__(self, url, **options):
            assert options["host"] == host

        def serve_forever(self):
            raise KeyboardInterrupt

    monkeypatch.setattr(cli, "HttpServer", Stopped)
    monkeypatch.delenv("VISIOFIRM_API_KEY", raising=False)
    assert cli.main(["serve", "--http", "--host", host, *(["--api-key", key] if key else [])]) == 0
    said = capsys.readouterr().err
    assert ("warning" in said) == warned and "vfp_x" not in said
