"""JSON-RPC and protocol versions, without a transport."""

from __future__ import annotations

import httpx
import pytest
from fake_visiofirm import fake_visiofirm

from visiofirm_mcp.bridge import VisioFirm
from visiofirm_mcp.protocol import Session


def test_protocol_edge_cases(visiofirm):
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
    for params in ({"name": "detect", "arguments": [1]}, [1]):
        wrong = session.handle({"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": params})
        assert wrong["error"]["code"] == -32602


@pytest.mark.parametrize(
    "said,hint",
    [
        ({"destructive": False, "asks_first": True}, True),
        ({"destructive": True, "asks_first": True}, True),
        ({"destructive": False, "asks_first": False}, False),
        # A VisioFirm from before asks_first.
        ({"destructive": True}, True),
        ({"destructive": False}, False),
    ],
)
def test_the_client_is_told_which_tools_to_ask_about(said, hint):
    with fake_visiofirm(agent__tools=[{"name": "update_task", "scope": "write", **said}]) as (url, _):
        session = Session(VisioFirm(url, "vfp_x"), track_session=False)
        [listed] = session.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    assert listed["annotations"]["destructiveHint"] is hint


def test_a_tool_new_to_visiofirm_is_listed_and_called():
    """Nothing here knows its name."""
    new = {
        "name": "create_sample_project",
        "description": "A small project to learn on.",
        "input_schema": {"type": "object", "properties": {"name": {"type": "string"}}},
        "scope": "write",
        "destructive": False,
    }
    called = []

    def visiofirm(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        if path == "/agent/tools":
            return httpx.Response(200, json=[new])
        if path == "/health":
            return httpx.Response(200, json={"status": "ok", "version": "2.0.0"})
        called.append((path, request.read()))
        return httpx.Response(200, json={"content": [{"type": "text", "text": "made"}], "isError": False})

    bridge = VisioFirm("http://vf.test", "vfp_x", transport=httpx.MockTransport(visiofirm))
    session = Session(bridge, track_session=False)
    [listed] = session.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    assert (listed["name"], listed["inputSchema"]) == (new["name"], new["input_schema"])
    params = {"name": new["name"], "arguments": {"name": "Sample"}}
    answer = session.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": params})
    assert answer["result"]["content"] == [{"type": "text", "text": "made"}]
    assert called == [("/agent/tools/create_sample_project", b'{"arguments":{"name":"Sample"}}')]
