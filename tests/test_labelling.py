"""Labelling through MCP: tasks, attributes, fields, final annotations and who may be invited."""

from __future__ import annotations

import asyncio
import json

from sessions import with_stdio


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

    asyncio.run(with_stdio(visiofirm, body))
    api = visiofirm["api"]
    tasks = {t["id"]: t["key"] for t in api.get("/projects/McpTasks/tasks").json()}
    rows = api.get("/projects/McpTasks/images/t0.png/annotations").json()["predictions"]
    assert [(tasks[r["task_id"]], r["label"]) for r in rows] == [("weather", "rain")]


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

    asyncio.run(with_stdio(visiofirm, body))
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

    asyncio.run(with_stdio(visiofirm, body))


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

    asyncio.run(with_stdio(visiofirm, body))
