"""What the server tells an agent names only tools the VisioFirm it bridges serves.

The tools themselves come from VisioFirm at run time, so a tool renamed or
removed there would leave the instructions pointing at nothing.
"""

from __future__ import annotations

import re

from visiofirm_mcp.bridge import VisioFirm
from visiofirm_mcp.protocol import INSTRUCTIONS


def _named_tools(text: str) -> set[str]:
    """Backticked names, and snake_case words: how the instructions name a tool."""
    return {a or b for a, b in re.findall(r"`([a-z_]+)`|\b([a-z]+(?:_[a-z]+)+)\b", text)}


def test_the_names_are_read_from_the_instructions():
    assert {"list_projects", "detect", "write_predictions", "flag_for_review"} <= _named_tools(INSTRUCTIONS)
    assert {"list_runs", "evaluate_run", "uncertain_images"} <= _named_tools(INSTRUCTIONS)


def test_every_tool_the_instructions_name_exists(visiofirm):
    bridge = VisioFirm(visiofirm["url"], visiofirm["key"])
    try:
        served = {tool["name"] for tool in bridge.tools()}
    finally:
        bridge.close()
    assert not sorted(_named_tools(INSTRUCTIONS) - served), "the instructions name tools VisioFirm does not serve"
