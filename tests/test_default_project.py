"""``--project``: filled in where a tool takes one, and nowhere else."""

from __future__ import annotations

import asyncio
import json

from sessions import with_stdio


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

    asyncio.run(with_stdio(visiofirm, body, VISIOFIRM_PROJECT=visiofirm["project"]))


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

    asyncio.run(with_stdio(visiofirm, body, VISIOFIRM_PROJECT=visiofirm["project"]))
