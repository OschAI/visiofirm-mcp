"""The MCP server: JSON-RPC methods, independent of the transport.

Implements the handshake protocol (``initialize`` / ``notifications/
initialized``), ``ping``, ``tools/list`` and ``tools/call``, for protocol
versions 2024-11-05 through 2025-11-25. Small enough to read in one sitting,
and free of an SDK whose API moves faster than this server needs to.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from visiofirm_mcp import __version__
from visiofirm_mcp.bridge import BridgeError, VisioFirm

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


@dataclass
class Session:
    """One MCP client's connection state."""

    visiofirm: VisioFirm
    protocol_version: str = LATEST
    client_info: dict[str, Any] = field(default_factory=dict)
    initialized: bool = False
    default_project: str | None = None
    track_session: bool = True
    # Tools whose schema has a ``project`` argument, and whether they require it.
    project_tools: dict[str, bool] | None = None

    # ----------------------------------------------------------- dispatch
    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """One JSON-RPC message in, one response out (``None`` for notifications)."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, INVALID_REQUEST, "Not a JSON-RPC 2.0 message")
        method, request_id = message.get("method"), message.get("id")
        params = message.get("params") or {}
        if method is None:
            return None  # a response to something we never send
        is_notification = "id" not in message
        try:
            handler = getattr(self, "m_" + method.replace("/", "_"), None)
            if handler is None:
                if is_notification:
                    return None
                return _error(request_id, METHOD_NOT_FOUND, f"Unknown method {method}")
            result = handler(params)
        except InvalidParams as exc:
            return None if is_notification else _error(request_id, INVALID_PARAMS, str(exc))
        except Exception as exc:
            logger.exception("MCP method %s failed", method)
            return None if is_notification else _error(request_id, INTERNAL_ERROR, str(exc))
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    # ------------------------------------------------------------ methods
    def m_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        wanted = params.get("protocolVersion") or LATEST
        self.protocol_version = wanted if wanted in SUPPORTED_VERSIONS else LATEST
        self.client_info = params.get("clientInfo") or {}
        return {
            "protocolVersion": self.protocol_version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "visiofirm", "title": "VisioFirm", "version": __version__},
            "instructions": INSTRUCTIONS,
        }

    def m_notifications_initialized(self, params: dict[str, Any]) -> None:
        self.initialized = True

    def _ensure_session(self) -> None:
        """Open the VisioFirm agent session on the first tool call, not at connect:
        clients probe servers (``mcp list``, health checks) without doing anything."""
        if self.track_session and self.visiofirm.session_id is None:
            client = self.client_info.get("name") or "MCP client"
            self.visiofirm.start_session(f"MCP: {client}", self.default_project)

    def m_notifications_cancelled(self, params: dict[str, Any]) -> None:
        return None

    def m_ping(self, params: dict[str, Any]) -> dict[str, Any]:
        return {}

    def m_tools_list(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"tools": [self._tool(t) for t in self._catalogue()]}

    def m_tools_call(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str):
            raise InvalidParams("tools/call needs a tool name")
        arguments = dict(params.get("arguments") or {})
        if self.default_project and self._wants_project(name, arguments):
            arguments["project"] = self.default_project
        self._ensure_session()
        try:
            result = self.visiofirm.call(name, arguments)
        except BridgeError as exc:
            if exc.status == 404:
                raise InvalidParams(f"Unknown tool: {name}") from exc
            return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        content = [c for c in result.get("content", []) if c.get("type") in ("text", "image")]
        out: dict[str, Any] = {
            "content": content or [{"type": "text", "text": ""}],
            "isError": bool(result.get("isError")),
        }
        structured = result.get("structuredContent")
        if isinstance(structured, dict) and self.protocol_version >= "2025-06-18":
            out["structuredContent"] = structured
        return out

    # ------------------------------------------------------------ helpers
    def _catalogue(self) -> list[dict[str, Any]]:
        try:
            tools = self.visiofirm.tools()
        except BridgeError as exc:
            raise RuntimeError(str(exc)) from exc
        schemas = {t["name"]: t.get("input_schema") or {} for t in tools}
        self.project_tools = {
            name: "project" in schema.get("required", [])
            for name, schema in schemas.items()
            if "project" in schema.get("properties", {})
        }
        return tools

    def _wants_project(self, name: str, arguments: dict[str, Any]) -> bool:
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

    def _tool(self, tool: dict[str, Any]) -> dict[str, Any]:
        schema = tool.get("input_schema") or {"type": "object", "properties": {}}
        if self.default_project and "project" in schema.get("properties", {}):
            schema = {**schema, "required": [r for r in schema.get("required", []) if r != "project"]}
        described: dict[str, Any] = {
            "name": tool["name"],
            "description": tool.get("description", ""),
            "inputSchema": schema,
        }
        if self.protocol_version >= "2025-03-26":
            described["annotations"] = {
                "title": tool["name"].replace("_", " ").capitalize(),
                "readOnlyHint": tool.get("scope") == "read",
                "destructiveHint": bool(tool.get("destructive")),
                "idempotentHint": tool.get("scope") == "read",
                "openWorldHint": False,
            }
        return described


class InvalidParams(ValueError):
    pass


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}
