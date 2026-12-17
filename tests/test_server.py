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


def test_tasks_reach_mcp_clients(visiofirm):
    """A project of several tasks: the agent lists the types, adds a task and writes to it by key."""

    async def body(session, init):
        types = await session.call_tool("list_annotation_types", {})
        assert '"polygon"' in types.content[0].text and not types.is_error
        added = await session.call_tool(
            "add_task",
            {"project": "McpTasks", "key": "weather", "type": "classification", "classes": ["sunny", "rain"]},
        )
        assert not added.is_error, added.content[0].text
        tasks = await session.call_tool("list_tasks", {"project": "McpTasks"})
        assert '"weather"' in tasks.content[0].text
        wrote = await session.call_tool(
            "write_predictions",
            {
                "project": "McpTasks",
                "image": "t0.png",
                "task": "weather",
                "predictions": [{"label": "rain", "confidence": 0.9}],
            },
        )
        assert not wrote.is_error, wrote.content[0].text

    run(_with_stdio(visiofirm, body))
    api = visiofirm["api"]
    tasks = {t["id"]: t["key"] for t in api.get("/projects/McpTasks/tasks").json()}
    rows = api.get("/projects/McpTasks/images/t0.png/annotations").json()["predictions"]
    assert [(tasks[r["task_id"]], r["label"]) for r in rows] == [("weather", "rain")]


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


def test_default_project_stays_out_of_an_organisations_calls(visiofirm):
    """--project was added to calls that name an org, which refuse a project beside it."""

    async def body(session, init):
        async def call(tool, **arguments):
            out = await session.call_tool(tool, arguments)
            assert not out.is_error, (tool, out.content[0].text)
            return out.structured_content

        org = (await call("create_org", name="Mcp Hooks"))["slug"]
        hook = await call("create_webhook", org=org, url="http://127.0.0.1:9/x", confirm=True)
        assert hook["scope"] == "org"
        assert [h["id"] for h in (await call("list_webhooks", org=org))["webhooks"]] == [hook["id"]]
        assert (await call("list_webhook_deliveries", org=org))["deliveries"] == []
        # Its id is enough: the default project would be the wrong place to look.
        assert (await call("list_webhook_deliveries", webhook_id=hook["id"]))["deliveries"] == []
        assert (await call("list_orgs", org=org))["org"] == org
        for tool, arguments in (
            ("set_member", {"member": "nobody", "role": "viewer"}),
            ("remove_member", {"member": "nobody"}),
            ("invite_member", {"email": "a@mcp.test"}),
            ("cancel_invitation", {"invitation_id": 1}),
            ("create_project_from_template", {"name": "FromOrg", "template": "driving_scenes"}),
            ("create_project", {"name": "InOrg", "setup_type": "Bounding Box", "classes": ["car"]}),
        ):
            out = await session.call_tool(tool, {"org": org, **arguments})
            assert "project" not in out.content[0].text.lower() or not out.is_error, (tool, out)
        # Where the project is required it is still filled in: the org is where it would go.
        moved = await call("transfer_project", org=org)
        assert moved["dry_run"] and moved["project"] == visiofirm["project"]
        # A document is a template by itself; without one, the template is the default project's.
        schema = {"tasks": [{"key": "box", "type": "box", "name": "Box", "classes": ["only-here"]}]}
        saved = await call("save_template", name="From document", document=schema)
        assert "only-here" in json.dumps(saved)
        assert "only-here" not in json.dumps(await call("save_template", name="From project"))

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


def test_attributes_and_keypoints_reach_mcp_clients(visiofirm):
    """A class schema and a keypoint prediction, written through the MCP tools."""
    api = visiofirm["api"]
    made = api.post("/projects/McpTasks/tasks", json={"key": "pose", "type": "keypoints", "classes": ["person"]})
    assert made.status_code == 201, made.text

    async def body(session, init):
        schema = await session.call_tool(
            "set_attributes",
            {
                "project": "McpTasks",
                "task": "pose",
                "class_name": "person",
                "attributes": [
                    {"key": "occluded", "type": "bool", "hotkey": "1"},
                    {"key": "activity", "type": "select", "options": ["Standing", "Walking"]},
                ],
                "skeleton": "coco17",
            },
        )
        assert not schema.is_error, schema.content[0].text
        assert '"COCO person"' in schema.content[0].text
        wrote = await session.call_tool(
            "write_predictions",
            {
                "project": "McpTasks",
                "task": "pose",
                "image": "t0.png",
                "predictions": [
                    {
                        "label": "person",
                        "task": "pose",
                        "keypoints": [[10 + i, 20 + i, 2] for i in range(17)],
                        "attributes": {"activity": "Standing", "occluded": True},
                        "confidence": 0.9,
                    }
                ],
            },
        )
        assert not wrote.is_error, wrote.content[0].text

    run(_with_stdio(visiofirm, body))
    tasks = {t["id"]: t["key"] for t in api.get("/projects/McpTasks/tasks").json()}
    rows = api.get("/projects/McpTasks/images/t0.png/annotations").json()["predictions"]
    pose = next(r for r in rows if tasks[r["task_id"]] == "pose")
    assert pose["type"] == "keypoints" and len(pose["keypoints"]) == 17
    assert pose["attributes"] == {"occluded": True, "activity": "Standing"}
    schema = api.get("/projects/McpTasks/classes/person/schema", params={"task": "pose"}).json()
    assert schema["skeleton"]["name"] == "COCO person" and len(schema["attributes"]) == 2


def test_fields_columns_responses_and_templates_through_mcp(visiofirm):
    """The W14b tools are served and drive a project from an MCP client."""
    name = "McpFields"

    async def body(session, init):
        templates = await session.call_tool("list_templates", {})
        assert not templates.is_error and "count_video_events" in templates.content[0].text
        made = await session.call_tool(
            "create_project_from_template",
            {"template": "driving_scenes", "name": name},
        )
        assert not made.is_error, made.content[0].text
        schema = await session.call_tool("get_schema", {"project": name})
        assert not schema.is_error and "time_of_day" in schema.content[0].text
        # Draft a schema change without saving it.
        doc = json.loads(schema.content[0].text)["schema"]
        doc["fields"].append({"key": "notes", "type": "text"})
        drafted = await session.call_tool("set_schema", {"project": name, "document": doc, "dry_run": True})
        assert not drafted.is_error and '"dry_run": true' in drafted.content[0].text
        added = await session.call_tool("add_field", {"project": name, "field": {"key": "score", "type": "rating"}})
        assert not added.is_error, added.content[0].text
        column = await session.call_tool(
            "add_column",
            {
                "project": name,
                "column": {"name": "Time", "source": {"type": "field", "field": "time_of_day"}},
            },
        )
        assert not column.is_error and "time_of_day" in column.content[0].text
        # Item metadata and answers (the project has no media: item 1 is created for a synthetic image).
        written = await session.call_tool(
            "write_response",
            {
                "project": name,
                "item_id": 999999,
                "values": {"time_of_day": "day"},
            },
        )
        assert written.is_error or "not found" in written.content[0].text.lower()
        listed = await session.call_tool("query_items", {"project": name, "where": {"col.time__gte": 0}})
        assert not listed.is_error, listed.content[0].text
        assert "total" in listed.content[0].text

    run(_with_stdio(visiofirm, body))


def test_runs_evaluation_and_uncertainty_through_mcp(visiofirm):
    """The W9 tools are served and drive a project's model loop from an MCP client."""
    project = visiofirm["project"]

    async def body(session, init):
        wrote = await session.call_tool(
            "write_predictions",
            {
                "project": project,
                "image": "m2.png",
                "predictions": [
                    {"label": "car", "bbox": [10, 10, 40, 40], "confidence": 0.8},
                    {"label": "person", "bbox": [80, 10, 40, 40], "confidence": 0.3},
                ],
                "replace": True,
            },
        )
        assert not wrote.is_error, wrote.content[0].text
        runs = await session.call_tool("list_runs", {"project": project})
        assert not runs.is_error, runs.content[0].text
        listed = json.loads(runs.content[0].text)["runs"]
        assert listed and listed[0]["kind"] == "agent"
        run_id = listed[0]["id"]
        one = await session.call_tool("get_run", {"project": project, "run_id": run_id})
        assert not one.is_error and run_id in one.content[0].text
        evaluated = await session.call_tool("evaluate_run", {"project": project, "run_id": run_id})
        assert not evaluated.is_error, evaluated.content[0].text
        evaluation = json.loads(evaluated.content[0].text)["evaluation"]
        assert evaluation["run_id"] == run_id and evaluation["result"]["tasks"]
        saved = await session.call_tool("list_evaluations", {"project": project})
        assert not saved.is_error and str(evaluation["id"]) in saved.content[0].text
        again = await session.call_tool("get_evaluation", {"project": project, "evaluation_id": evaluation["id"]})
        assert not again.is_error and json.loads(again.content[0].text)["evaluation"]["id"] == evaluation["id"]
        uncertain = await session.call_tool("uncertain_images", {"project": project, "order": "least_confident"})
        assert not uncertain.is_error, uncertain.content[0].text
        items = json.loads(uncertain.content[0].text)["items"]
        assert items and items[0]["filename"] == "m1.png"

    run(_with_stdio(visiofirm, body))


def test_data_manager_and_analytics_tools_through_mcp(visiofirm):
    """query_images, bulk_images, project_analytics and log_time are served and work end to end."""
    project = visiofirm["project"]
    api = visiofirm["api"]

    async def body(session, init):
        tools = {t.name for t in (await session.list_tools()).tools}
        assert {"query_images", "bulk_images", "project_analytics", "log_time"} <= tools
        filtered = await session.call_tool(
            "query_images",
            {
                "project": project,
                "filter": {"key": "filename", "op": "contains", "value": "m0"},
                "order": "-updated",
            },
        )
        assert not filtered.is_error, filtered.content[0].text
        assert "m0.png" in filtered.content[0].text and "total" in filtered.content[0].text
        logged = await session.call_tool("log_time", {"project": project, "image": "m0.png", "seconds": 3.5})
        assert not logged.is_error and "3.5" in logged.content[0].text
        # Destructive actions return a dry run first.
        dry = await session.call_tool(
            "bulk_images",
            {
                "project": project,
                "action": "delete",
                "filter": {"key": "filename", "op": "contains", "value": "nothing"},
            },
        )
        assert not dry.is_error and "requires_confirmation" in dry.content[0].text
        split = await session.call_tool(
            "bulk_images",
            {
                "project": project,
                "action": "split",
                "split": "val",
                "filter": {"key": "filename", "op": "contains", "value": "m1"},
            },
        )
        assert not split.is_error, split.content[0].text
        job_id = json.loads(split.content[0].text)["job_id"]
        waited = await session.call_tool("wait_job", {"job_id": job_id})
        assert not waited.is_error, waited.content[0].text
        analytics = await session.call_tool("project_analytics", {"project": project, "days": 7})
        assert not analytics.is_error and '"by_day"' in analytics.content[0].text
        csv_out = await session.call_tool("project_analytics", {"project": project, "format": "csv"})
        assert not csv_out.is_error and "section," in csv_out.content[0].text

    run(_with_stdio(visiofirm, body))
    items = api.get(f"/projects/{project}/images/page", params={"limit": 20}).json()["items"]
    assert any(item["filename"] == "m1.png" and item["split"] == "val" for item in items)
    assert any(p["time_seconds"] >= 3.5 for p in api.get(f"/projects/{project}/analytics").json()["people"])


def test_webhooks_ask_first_and_keep_their_secret(visiofirm):
    """A webhook is created, listed and deleted; each change is a dry run until confirmed."""

    async def body(session, init):
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        for name in ("create_webhook", "update_webhook", "delete_webhook", "send_webhook"):
            assert tools[name].annotations.destructive_hint, name
            assert "confirm" in tools[name].input_schema["properties"], name
        for name in ("list_webhooks", "list_webhook_deliveries"):
            assert tools[name].annotations.read_only_hint, name

        async def call(tool, **arguments):
            answer = await session.call_tool(tool, {"project": "McpPlay", **arguments})
            assert not answer.is_error, answer.content[0].text
            return answer.structured_content

        hook = {"url": "http://127.0.0.1:9/hook", "events": ["annotations.saved"]}
        assert (await call("create_webhook", **hook))["dry_run"]
        found = await call("list_webhooks")
        assert found["webhooks"] == [] and "annotations.saved" in found["events"]
        made = await call("create_webhook", **hook, confirm=True)
        assert "whsec_" not in json.dumps(made)
        assert [item["id"] for item in (await call("list_webhooks"))["webhooks"]] == [made["id"]]
        assert (await call("list_webhook_deliveries"))["deliveries"] == []
        gone = await session.call_tool("delete_webhook", {"webhook_id": made["id"], "confirm": True})
        assert not gone.is_error, gone.content[0].text
        assert (await call("list_webhooks"))["webhooks"] == []
        # A cloud's metadata address is refused, as it is in the app.
        refused = await session.call_tool(
            "create_webhook", {"project": "McpPlay", "url": "http://169.254.169.254/x", "confirm": True}
        )
        assert refused.is_error

    run(_with_stdio(visiofirm, body))


def test_final_annotations_and_people_ask_first(visiofirm):
    """What a person would have to undo is shown before it is done."""

    async def body(session, init):
        box = {"label": "car", "bbox": [2, 2, 10, 10]}
        arguments = {"project": "McpPlay", "annotations": {"m0.png": [box]}}
        dry = await session.call_tool("save_annotations", arguments)
        assert not dry.is_error and dry.structured_content["dry_run"]
        made = await session.call_tool("create_org", {"name": "Mcp Lab"})
        org = made.structured_content["slug"]
        invited = await session.call_tool("invite_member", {"org": org, "email": "someone@mcp.test"})
        assert invited.structured_content["dry_run"]
        listed = await session.call_tool("list_orgs", {"org": org})
        assert listed.structured_content["invitations"] == []
        tools = {tool.name for tool in (await session.list_tools()).tools}
        assert not [name for name in tools if "password" in name or "passkey" in name or "secret" in name]

    run(_with_stdio(visiofirm, body))
