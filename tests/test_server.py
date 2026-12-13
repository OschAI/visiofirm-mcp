"""The server, driven by the official MCP Python SDK client over stdio and HTTP."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import threading

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from visiofirm_mcp.transports import serve_http


def _stdio_params(vf: dict, **env: str) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "visiofirm_mcp"],
        env={**os.environ, "VISIOFIRM_URL": vf["url"], "VISIOFIRM_API_KEY": vf["key"], **env},
    )


async def _with_stdio(vf: dict, body, **env: str):
    async with stdio_client(_stdio_params(vf, **env)) as (read, write), ClientSession(read, write) as session:
        init = await session.initialize()
        return await body(session, init)


def run(coro):
    return asyncio.run(coro)


def test_stdio_handshake_and_catalogue(visiofirm):
    async def body(session, init):
        assert init.server_info.name == "visiofirm"
        assert "labelling guide" in (init.instructions or "")
        tools = (await session.list_tools()).tools
        names = {t.name for t in tools}
        assert {
            "list_projects",
            "view_image",
            "detect",
            "write_predictions",
            "discard_predictions",
            "commit",
            "undo_my_session",
        } <= names
        discard = next(t for t in tools if t.name == "discard_predictions")
        assert discard.annotations.destructive_hint is True and "confirm" in discard.input_schema["properties"]
        listed = next(t for t in tools if t.name == "list_projects")
        assert listed.annotations.read_only_hint is True
        return len(tools)

    assert run(_with_stdio(visiofirm, body)) >= 28


def test_stdio_tools_end_to_end(visiofirm):
    project = visiofirm["project"]

    async def body(session, init):
        projects = await session.call_tool("list_projects", {})
        assert project in projects.content[0].text and not projects.is_error

        wrote = await session.call_tool(
            "write_predictions",
            {
                "project": project,
                "image": "m0.png",
                "predictions": [{"label": "car", "bbox": [10, 10, 50, 40], "confidence": 0.8}],
            },
        )
        assert not wrote.is_error, wrote.content[0].text

        seen = await session.call_tool("view_image", {"project": project, "image": "m0.png"})
        images = [c for c in seen.content if c.type == "image"]
        assert images and images[0].mime_type == "image/jpeg"
        assert base64.b64decode(images[0].data)[:2] == b"\xff\xd8"

        dry = await session.call_tool("discard_predictions", {"project": project, "image": "m0.png"})
        assert "dry run" in dry.content[0].text.lower() or "would" in dry.content[0].text.lower()
        bad = await session.call_tool("get_annotations", {"project": project, "image": "missing.png"})
        assert bad.is_error
        unknown = None
        try:
            await session.call_tool("no_such_tool", {})
        except Exception as exc:  # noqa: BLE001 - the SDK raises on JSON-RPC errors
            unknown = exc
        return unknown

    run(_with_stdio(visiofirm, body))
    rows = visiofirm["api"].get(f"/projects/{project}/images/m0.png/annotations").json()["predictions"]
    assert rows and rows[0]["origin"].startswith("agent:"), rows  # the MCP session is the author
    sessions = visiofirm["api"].get("/agent/sessions").json()
    assert any(s["channel"] == "mcp" for s in sessions)


def test_probe_opens_no_session(visiofirm):
    before = len(visiofirm["api"].get("/agent/sessions").json())

    async def body(session, init):
        await session.list_tools()

    run(_with_stdio(visiofirm, body))
    assert len(visiofirm["api"].get("/agent/sessions").json()) == before


def test_default_project(visiofirm):
    async def body(session, init):
        tools = (await session.list_tools()).tools
        listing = next(t for t in tools if t.name == "list_images")
        assert "project" not in listing.input_schema.get("required", [])
        out = await session.call_tool("list_images", {})
        assert "m1.png" in out.content[0].text
        # A tool without a project argument is not handed the default one.
        made = await session.call_tool(
            "create_project", {"name": "FromMcp", "setup_type": "Bounding Box", "classes": ["car"]}
        )
        assert not made.is_error, made.content[0].text
        balance = await session.call_tool("class_balance", {})
        assert not balance.is_error and "imbalance_ratio" in balance.content[0].text

    run(_with_stdio(visiofirm, body, VISIOFIRM_PROJECT=visiofirm["project"]))


def test_agents_switch_blocks_mcp(visiofirm):
    api = visiofirm["api"]
    assert api.put("/admin/settings/agents", json={"enabled": False}).status_code == 200
    try:
        status = api.get("/agent/status").json()
        assert status["agents_enabled"] is False and status["chat_available"] is False

        async def body(session, init):
            with pytest.raises(Exception):  # noqa: B017 - tools/list fails as a JSON-RPC error
                await session.list_tools()

        run(_with_stdio(visiofirm, body))
    finally:
        assert api.put("/admin/settings/agents", json={"enabled": True}).status_code == 200
    # Only an install administrator may flip it.
    other = httpx.put(
        f"{visiofirm['url']}/api/v1/admin/settings/agents",
        json={"enabled": False},
        headers={"Authorization": f"Bearer {visiofirm['other_key']}"},
    )
    assert other.status_code == 403


@pytest.fixture
def http_server(visiofirm):
    server = serve_http(visiofirm["url"], host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_http_with_sdk_client(visiofirm, http_server):
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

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

    count, text = run(go())
    assert count >= 28 and visiofirm["project"] in text


def test_http_auth_and_sessions(visiofirm, http_server):
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}},
    }
    # No token: 401 pointing at the protected-resource metadata, for OAuth clients.
    response = httpx.post(f"{http_server}/mcp", json=init)
    assert response.status_code == 401 and "resource_metadata" in response.headers["www-authenticate"]
    meta = httpx.get(f"{http_server}/.well-known/oauth-protected-resource").json()
    assert meta["authorization_servers"] == [visiofirm["url"]]

    mine = {"Authorization": f"Bearer {visiofirm['key']}"}
    response = httpx.post(f"{http_server}/mcp", json=init, headers=mine)
    session_id = response.headers["mcp-session-id"]
    assert response.json()["result"]["protocolVersion"] == "2025-06-18"
    # Another person's token cannot ride on this session.
    theirs = {"Authorization": f"Bearer {visiofirm['other_key']}", "Mcp-Session-Id": session_id}
    listed = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    assert httpx.post(f"{http_server}/mcp", json=listed, headers=theirs).status_code == 403
    # Unknown session: 404, so the client re-initialises.
    assert httpx.post(f"{http_server}/mcp", json=listed, headers={**mine, "Mcp-Session-Id": "nope"}).status_code == 404
    # The other user sees only their own projects through their own session.
    other_init = httpx.post(f"{http_server}/mcp", json=init, headers={"Authorization": theirs["Authorization"]})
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
        httpx.post(f"{http_server}/mcp", json=listed, headers={**mine, "Mcp-Session-Id": session_id}).status_code == 404
    )
    # GET (server-initiated stream) is not offered.
    assert httpx.get(f"{http_server}/mcp").status_code == 405


def test_protocol_edge_cases(visiofirm):
    from visiofirm_mcp.bridge import VisioFirm
    from visiofirm_mcp.protocol import Session

    session = Session(VisioFirm(visiofirm["url"], visiofirm["key"]), track_session=False)
    old = session.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
    )
    assert old["result"]["protocolVersion"] == "2024-11-05"
    tools = session.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert "annotations" not in tools[0]  # not in the 2024-11-05 schema
    future = session.handle(
        {"jsonrpc": "2.0", "id": 3, "method": "initialize", "params": {"protocolVersion": "2099-01-01"}}
    )
    assert future["result"]["protocolVersion"] == "2025-11-25"
    assert session.handle({"jsonrpc": "2.0", "id": 4, "method": "ping"})["result"] == {}
    assert session.handle({"jsonrpc": "2.0", "id": 5, "method": "nope"})["error"]["code"] == -32601
    assert session.handle({"jsonrpc": "1.0", "id": 6})["error"]["code"] == -32600
    assert session.handle({"jsonrpc": "2.0", "method": "notifications/whatever"}) is None
    missing = session.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {}})
    assert missing["error"]["code"] == -32602


def test_doctor(visiofirm, capsys):
    from visiofirm_mcp.cli import main

    assert main(["doctor", "--url", visiofirm["url"], "--api-key", visiofirm["key"]]) == 0
    out = capsys.readouterr().out
    assert "signed in as mcpuser" in out and "tools:" in out
    assert main(["doctor", "--url", visiofirm["url"], "--api-key", "wrong"]) == 1
