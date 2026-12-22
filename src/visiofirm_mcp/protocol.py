"""The MCP server: JSON-RPC methods, independent of the transport.

Implements the handshake protocol (``initialize`` / ``notifications/
initialized``), ``ping``, ``tools/list`` and ``tools/call``, for protocol
versions 2024-11-05 through 2025-11-25. A client that asks for a later one
(``server/discover``) is told the method is unknown, and falls back to these.

Not built on the official ``mcp`` package (2.4): it needs 26 packages, four of
them compiled, where this needs httpx alone, so the Claude Desktop bundle would
no longer be one file for every system and Python; and it starts in 0.35 s, not
0.05 s, each time an agent starts. The tests use its client.
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field

from visiofirm_mcp import __version__
from visiofirm_mcp.bridge import BridgeError, Tool, VisioFirm
from visiofirm_mcp.json_object import JsonObject
from visiofirm_mcp.versions import VersionCheck

logger = logging.getLogger(__name__)

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
LATEST = SUPPORTED_VERSIONS[0]

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603

INSTRUCTIONS = (
    "VisioFirm is a computer-vision annotation tool. Start with list_projects, then get_project and read its "
    "labelling guide. Never invent box coordinates: get geometry from `detect` or `segment`, and check it with "
    "`view_image`, whose boxes are labelled with their ids. Store work with `write_predictions` so a person "
    "reviews it; use `flag_for_review` when unsure. A project may hold several tasks (`list_tasks`): pass "
    "task= to work on one. `set_attributes` sets a class's attributes and keypoint skeleton; "
    "`write_predictions` accepts keypoints and attributes too. On an OCR project, read an image with "
    "`read_text` or a region with `ocr_region`, find transcriptions with `search_text`, and set their order "
    "with `set_reading_order`. Video projects have persistent tracks: `list_tracks` lists them, "
    "`set_track_attribute` sets track and per-frame attributes, and `track_video` tracks boxes or keypoints. "
    "Read a project's fields, columns and tasks with `get_schema`; draft a schema without saving first "
    "with `set_schema`, then apply it; add item fields with `add_field` and custom columns with "
    "`add_column`. Read and write an item's answers with `get_response` and `write_response`, query items "
    "with `query_items`, and start a project from a template with `list_templates` and "
    "`create_project_from_template`. Prediction writes are runs: list them with `list_runs`, evaluate "
    "one against the Final annotations with `evaluate_run` (per-class metrics, mAP, confusion matrix, "
    "per-image FP/FN; pass a baseline run id for two runs side by side), read saved results with "
    "`list_evaluations` and `get_evaluation`, and order images by uncertainty with `uncertain_images` "
    "or next_task order. Use `query_images` for structured filters and sorts, `bulk_images` for "
    "bulk actions over selected or matching images, `project_analytics` for per-person and per-day "
    "numbers, and `log_time` to report active time on an image visit. Only when the person asks for final "
    "annotations rather than proposals, write them with `save_annotations`, or your own pass of an image several "
    "people annotate with `save_annotation_set`. `list_orgs` shows organisations and their members, "
    "`list_webhooks` a project's or an organisation's webhooks and the event names. Tools that delete, invite, "
    "change who has access or send data out return a dry run: show the person what it would do, and repeat the "
    "call with confirm=true once they agree. No tool handles passwords, tokens or webhook secrets: send the "
    "person to VisioFirm's settings for those."
)

# An optional ``project`` is left out of a call that names one of these instead.
INSTEAD_OF_PROJECT = ("org", "document", "webhook_id")


class InvalidParams(ValueError):
    pass


def failure(code: int, message: str) -> JsonObject:
    return {"error": {"code": code, "message": message}}


def reply(request_id: object, outcome: JsonObject) -> JsonObject:
    return {"jsonrpc": "2.0", "id": request_id, **outcome}


def _object(params: JsonObject, key: str) -> JsonObject:
    found = params.get(key) or {}
    if not isinstance(found, dict):
        raise InvalidParams(f"{key} must be an object")
    return found


@dataclass
class Session:
    """One MCP client's connection state."""

    visiofirm: VisioFirm
    protocol_version: str = LATEST
    client_name: str = "MCP client"
    default_project: str | None = None
    track_session: bool = True
    check_version: VersionCheck = field(default_factory=VersionCheck)
    # Tools whose schema has a ``project`` argument, and whether they require it.
    project_tools: dict[str, bool] | None = None

    # ----------------------------------------------------------- dispatch
    def handle(self, message: object) -> JsonObject | None:
        """One JSON-RPC message in, one response out (``None`` for notifications)."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return reply(None, failure(INVALID_REQUEST, "Not a JSON-RPC 2.0 message"))
        method, request_id = message.get("method"), message.get("id")
        if method is None:
            return None  # a response to something we never send
        if not isinstance(method, str) or isinstance(request_id, dict | list):
            return reply(None, failure(INVALID_REQUEST, "The method must be a string, and the id one or a number"))
        outcome = self._run(method, message)
        return reply(request_id, outcome) if "id" in message else None

    def _run(self, method: str, message: JsonObject) -> JsonObject:
        methods: dict[str, Callable[[JsonObject], JsonObject]] = {
            "initialize": self._initialize,
            "ping": lambda params: {},
            "tools/list": lambda params: {"tools": [self._described(tool) for tool in self._catalogue()]},
            "tools/call": self._call,
        }
        if method not in methods:
            return failure(METHOD_NOT_FOUND, f"Unknown method {method}")
        try:
            return {"result": methods[method](_object(message, "params"))}
        except InvalidParams as exc:
            return failure(INVALID_PARAMS, str(exc))
        except BridgeError as exc:
            logger.warning("%s failed: %s", method, exc)
            return failure(INTERNAL_ERROR, str(exc))
        except Exception as exc:
            # The one boundary: no message may end the server for the next one. Where it happened
            # is logged, and not its text, which may hold what the agent sent.
            kind = type(exc).__name__
            logger.error("%s failed: %s\n%s", method, kind, "".join(traceback.format_tb(exc.__traceback__)))
            return failure(INTERNAL_ERROR, f"visiofirm-mcp could not do this ({kind})")

    # ------------------------------------------------------------ methods
    def _initialize(self, params: JsonObject) -> JsonObject:
        wanted = params.get("protocolVersion")
        self.protocol_version = wanted if isinstance(wanted, str) and wanted in SUPPORTED_VERSIONS else LATEST
        self.client_name = str(_object(params, "clientInfo").get("name") or self.client_name)
        return {
            "protocolVersion": self.protocol_version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "visiofirm", "title": "VisioFirm", "version": __version__},
            "instructions": INSTRUCTIONS,
        }

    def _call(self, params: JsonObject) -> JsonObject:
        name = params.get("name")
        if not isinstance(name, str):
            raise InvalidParams("tools/call needs a tool name")
        arguments = dict(_object(params, "arguments"))
        if self.default_project and self._wants_project(name, arguments):
            arguments["project"] = self.default_project
        if self.track_session:
            # On the first call, not at connect: clients probe servers (``mcp list``,
            # health checks) without doing anything.
            self.visiofirm.ensure_session(f"MCP: {self.client_name}", self.default_project)
        try:
            return self._result(self.visiofirm.call(name, arguments))
        except BridgeError as exc:
            if exc.status == 404:
                raise InvalidParams(f"Unknown tool: {name}") from exc
            return {"content": [{"type": "text", "text": str(exc)}], "isError": True}

    # ------------------------------------------------------------ helpers
    def _result(self, result: JsonObject) -> JsonObject:
        parts = result.get("content")
        known = [
            part
            for part in (parts if isinstance(parts, list) else [])
            if isinstance(part, dict) and part.get("type") in ("text", "image")
        ]
        out: JsonObject = {
            "content": known or [{"type": "text", "text": ""}],
            "isError": bool(result.get("isError")),
        }
        structured = result.get("structuredContent")
        if isinstance(structured, dict) and self.protocol_version >= "2025-06-18":
            out["structuredContent"] = structured
        return out

    def _catalogue(self) -> list[Tool]:
        tools = self.visiofirm.tools()
        self.check_version(self.visiofirm)
        self.project_tools = {tool.name: "project" in tool.required for tool in tools if "project" in tool.arguments}
        return tools

    def _wants_project(self, name: str, arguments: JsonObject) -> bool:
        """Whether the default project belongs in this call.

        A tool without a ``project`` argument, such as create_project, must not
        be handed one. Nor must a call of one where it is optional and that
        names something else instead: an organisation, or a whole document.
        """
        if self.project_tools is None:
            self._catalogue()
        required = (self.project_tools or {}).get(name)
        if required is None or "project" in arguments:
            return False
        return required or not any(arguments.get(other) for other in INSTEAD_OF_PROJECT)

    def _described(self, tool: Tool) -> JsonObject:
        schema = tool.input_schema
        if self.default_project and "project" in tool.arguments:
            schema = {**schema, "required": [name for name in tool.required if name != "project"]}
        described: JsonObject = {"name": tool.name, "description": tool.description, "inputSchema": schema}
        if self.protocol_version >= "2025-03-26":
            described["annotations"] = {
                "title": tool.name.replace("_", " ").capitalize(),
                "readOnlyHint": tool.read_only,
                "destructiveHint": tool.destructive,
                "idempotentHint": tool.read_only,
                "openWorldHint": False,
            }
        return described
