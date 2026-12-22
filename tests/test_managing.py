"""Managing a project through MCP: runs, evaluation, bulk changes, analytics and webhooks."""

from __future__ import annotations

import asyncio
import json

from sessions import with_stdio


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
        assert items[0]["predictions"] == 0 and items[-1]["filename"] == "m2.png"  # nothing predicted: first

    asyncio.run(with_stdio(visiofirm, body))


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

    asyncio.run(with_stdio(visiofirm, body))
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

    asyncio.run(with_stdio(visiofirm, body))
