"""The server over stdio, driven by the official MCP Python SDK's client."""

from __future__ import annotations

import asyncio
import base64

import httpx
import pytest
from mcp import Client, MCPError
from mcp.client.stdio import stdio_client
from sessions import stdio_params, with_stdio

from visiofirm_mcp.cli import main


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

    assert asyncio.run(with_stdio(visiofirm, body)) >= 28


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

        dry = await session.call_tool("discard_predictions", {"project": project, "images": ["m0.png"]})
        assert dry.structured_content["dry_run"] and dry.structured_content["would_delete"] == 1
        bad = await session.call_tool("get_annotations", {"project": project, "image": "missing.png"})
        assert bad.is_error
        with pytest.raises(MCPError, match="Unknown tool: no_such_tool"):
            await session.call_tool("no_such_tool", {})

    asyncio.run(with_stdio(visiofirm, body))
    rows = visiofirm["api"].get(f"/projects/{project}/images/m0.png/annotations").json()["predictions"]
    assert rows and rows[0]["origin"].startswith("agent:"), rows  # the MCP session is the author
    sessions = visiofirm["api"].get("/agent/sessions").json()
    assert any(s["channel"] == "mcp" for s in sessions)


def test_probe_opens_no_session(visiofirm):
    before = len(visiofirm["api"].get("/agent/sessions").json())

    async def body(session, init):
        await session.list_tools()

    asyncio.run(with_stdio(visiofirm, body))
    assert len(visiofirm["api"].get("/agent/sessions").json()) == before


def test_agents_switch_blocks_mcp(visiofirm):
    api = visiofirm["api"]
    assert api.put("/admin/settings/agents", json={"enabled": False}).status_code == 200
    try:
        status = api.get("/agent/status").json()
        assert status["agents_enabled"] is False and status["chat_available"] is False

        async def body(session, init):
            with pytest.raises(MCPError, match="Agents are turned off"):
                await session.list_tools()

        asyncio.run(with_stdio(visiofirm, body))
    finally:
        assert api.put("/admin/settings/agents", json={"enabled": True}).status_code == 200
    # Only an install administrator may flip it.
    other = httpx.put(
        f"{visiofirm['url']}/api/v1/admin/settings/agents",
        json={"enabled": False},
        headers={"Authorization": f"Bearer {visiofirm['other_key']}"},
    )
    assert other.status_code == 403


def test_doctor(visiofirm, capsys):
    assert main(["doctor", "--url", visiofirm["url"], "--api-key", visiofirm["key"]]) == 0
    out = capsys.readouterr().out
    assert "signed in as mcpuser" in out and "tools:" in out
    assert main(["doctor", "--url", visiofirm["url"], "--api-key", "wrong"]) == 1


def test_a_client_of_a_later_protocol_falls_back(visiofirm):
    """It asks for 2026-07-28 first, which has no handshake."""

    async def go():
        async with Client(stdio_client(stdio_params(visiofirm))) as client:
            assert client.protocol_version == "2025-11-25"
            out = await client.call_tool("list_projects", {})
            assert visiofirm["project"] in out.content[0].text

    asyncio.run(go())
