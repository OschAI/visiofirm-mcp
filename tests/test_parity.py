"""An MCP client gets every tool VisioFirm's assistant has, and is told of no other.

The tools come from VisioFirm at run time, so a tool renamed or removed there
would leave the instructions pointing at nothing.
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess

import pytest
from sessions import with_stdio

from visiofirm_mcp.bridge import VisioFirm
from visiofirm_mcp.protocol import INSTRUCTIONS

# Every Tool the modules of visiofirm.agent define, whether or not VisioFirm lists it: a tool left out of
# its catalogue is found too. A tool of an optional feature needs a plugin.
DEFINED = r"""
import json, pkgutil
from importlib import import_module
import visiofirm.agent
from visiofirm.agent.tools import Tool

found = {}
for module in pkgutil.walk_packages(visiofirm.agent.__path__, "visiofirm.agent."):
    for value in vars(import_module(module.name)).values():
        for item in value if isinstance(value, (list, tuple)) else [value]:
            if isinstance(item, Tool) and item.feature is None:
                found[item.name] = item.describe()
print(json.dumps(found))
"""


def _named_tools(text: str) -> set[str]:
    """Backticked names, and snake_case words: how the instructions name a tool."""
    return {a or b for a, b in re.findall(r"`([a-z_]+)`|\b([a-z]+(?:_[a-z]+)+)\b", text)}


def test_the_names_are_read_from_the_instructions():
    assert {"list_projects", "detect", "write_predictions", "flag_for_review"} <= _named_tools(INSTRUCTIONS)
    assert {"list_runs", "evaluate_run", "uncertain_images"} <= _named_tools(INSTRUCTIONS)


def test_every_tool_the_instructions_name_exists(visiofirm):
    bridge = VisioFirm(visiofirm["url"], visiofirm["key"])
    try:
        served = {tool.name for tool in bridge.tools()}
    finally:
        bridge.close()
    assert not sorted(_named_tools(INSTRUCTIONS) - served), "the instructions name tools VisioFirm does not serve"


@pytest.fixture
def agents_may(visiofirm, request):
    """Whether agents may administer: an administrator says so in the admin console."""
    setting = "/admin/settings/agents-administer"
    assert visiofirm["api"].put(setting, json={"enabled": request.param}).status_code == 200
    yield request.param
    assert visiofirm["api"].put(setting, json={"enabled": False}).status_code == 200


@pytest.mark.parametrize(
    "key,agents_may", [("key", True), ("key", False), ("other_key", True)], indirect=["agents_may"]
)
def test_every_tool_of_the_assistant_reaches_an_mcp_client(visiofirm, key, agents_may):
    """Name, description, arguments and hints; an administrator's tools only for one, when agents may use them."""
    administers = agents_may and key == "key"
    ran = subprocess.run(
        [visiofirm["python"], "-c", DEFINED], env=visiofirm["env"], capture_output=True, text=True, check=True
    )
    defined = json.loads(ran.stdout.splitlines()[-1])
    assert len(defined) > 100 and any(tool["admin"] for tool in defined.values())
    expected = {
        name: (
            tool["description"],
            tool["input_schema"],
            tool["scope"] == "read",
            tool["asks_first"],
        )
        for name, tool in defined.items()
        if administers or not tool["admin"]
    }

    async def body(session, init):
        return {
            tool.name: (
                tool.description,
                tool.input_schema,
                tool.annotations.read_only_hint,
                tool.annotations.destructive_hint,
            )
            for tool in (await session.list_tools()).tools
        }

    assert asyncio.run(with_stdio({**visiofirm, "key": visiofirm[key]}, body)) == expected
