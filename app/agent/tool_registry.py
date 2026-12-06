"""Standardized tool interface, registry, and built-in utility tools."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Type
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, ValidationError

logger = logging.getLogger(__name__)


def _model_json_schema(model_cls: Type[BaseModel]) -> Dict[str, Any]:
    if hasattr(model_cls, "model_json_schema"):
        return model_cls.model_json_schema()
    return model_cls.schema()


def _model_dump(model_obj: BaseModel) -> Dict[str, Any]:
    if hasattr(model_obj, "model_dump"):
        return model_obj.model_dump()
    return model_obj.dict()


def model_to_json(model_obj: BaseModel) -> str:
    if hasattr(model_obj, "model_dump_json"):
        return model_obj.model_dump_json()
    return model_obj.json()


class ToolContext(BaseModel):
    """Per-request metadata passed to every backend tool execution."""

    sender_wa_id: str
    sender_name: Optional[str] = None
    default_timezone: str = "Asia/Kolkata"


class ToolResult(BaseModel):
    """Structured result returned by any tool execution."""

    success: bool
    data: Any = None
    error: Optional[str] = None
    requires_approval: bool = False
    approval_preview: Optional[str] = None


class BaseTool(ABC):
    """Standard contract for all SAHII tools (built-in and external integrations)."""

    name: str
    description: str
    args_schema: Type[BaseModel]
    requires_approval: bool = False

    def to_openai_schema(self) -> Dict[str, Any]:
        """Export tool definition in OpenAI function-calling JSON schema format."""
        raw_schema = dict(_model_json_schema(self.args_schema))
        raw_schema.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": raw_schema,
            },
        }

    def format_approval_preview(self, args: BaseModel) -> str:
        """Human-readable confirmation prompt shown before executing sensitive tools."""
        return (
            f"Confirm running `{self.name}` with arguments:\n{_model_dump(args)}\n\n"
            "Reply *YES* to confirm or *NO* to cancel."
        )

    @abstractmethod
    async def execute(self, args: BaseModel, context: ToolContext) -> ToolResult:
        """Execute validated backend logic and return a structured ToolResult."""


class ToolRegistry:
    """Central registry for discovering, validating, and invoking SAHII tools."""

    def __init__(self) -> None:
        self._tools: Dict[str, BaseTool] = {}

    def register(self, tool: BaseTool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Tool '{tool.name}' is already registered.")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Optional[BaseTool]:
        return self._tools.get(name)

    def list_tools(self) -> List[BaseTool]:
        return list(self._tools.values())

    def to_openai_tools(self) -> List[Dict[str, Any]]:
        return [tool.to_openai_schema() for tool in self._tools.values()]

    async def execute_tool(
        self,
        name: str,
        raw_arguments: Dict[str, Any],
        context: ToolContext,
        approved: bool = False,
    ) -> ToolResult:
        tool = self._tools.get(name)
        if not tool:
            return ToolResult(success=False, error=f"Unknown tool: '{name}'")

        try:
            validated_args = tool.args_schema(**raw_arguments)
        except ValidationError as exc:
            return ToolResult(
                success=False,
                error=f"Invalid arguments for '{name}': {exc}",
            )

        if tool.requires_approval and not approved:
            return ToolResult(
                success=False,
                requires_approval=True,
                approval_preview=tool.format_approval_preview(validated_args),
                data={"tool": name, "arguments": _model_dump(validated_args)},
                error="Explicit user approval is required before executing this action.",
            )

        try:
            return await tool.execute(validated_args, context)
        except Exception as exc:  # pragma: no cover - defensive runtime guard
            logger.exception("Unhandled error in tool '%s'", name)
            return ToolResult(success=False, error=f"Tool '{name}' failed: {exc}")


class GetDateTimeArgs(BaseModel):
    timezone_name: Optional[str] = Field(
        default=None,
        description="IANA timezone name such as 'Asia/Kolkata' or 'UTC'. Defaults to user timezone.",
    )


class GetCurrentDateTimeTool(BaseTool):
    name = "get_current_datetime"
    description = (
        "Returns the current local date, weekday, and time. Use this whenever "
        "the user mentions relative times like 'today', 'tomorrow', or 'next Monday'."
    )
    args_schema = GetDateTimeArgs
    requires_approval = False

    async def execute(self, args: GetDateTimeArgs, context: ToolContext) -> ToolResult:
        tz_name = args.timezone_name or context.default_timezone
        try:
            tz = ZoneInfo(tz_name)
        except ZoneInfoNotFoundError:
            tz = timezone.utc
            tz_name = "UTC"

        now = datetime.now(tz)
        return ToolResult(
            success=True,
            data={
                "iso": now.isoformat(),
                "date": now.strftime("%Y-%m-%d"),
                "weekday": now.strftime("%A"),
                "time_24h": now.strftime("%H:%M:%S"),
                "timezone": tz_name,
            },
        )


class EmptyArgs(BaseModel):
    pass


class ListCapabilitiesTool(BaseTool):
    name = "list_connected_capabilities"
    description = (
        "Lists which backend tools and integrations are currently enabled in SAHII "
        "versus planned for upcoming phases."
    )
    args_schema = EmptyArgs
    requires_approval = False

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry

    async def execute(self, args: EmptyArgs, context: ToolContext) -> ToolResult:
        return ToolResult(
            success=True,
            data={
                "active_tools": [t.name for t in self._registry.list_tools()],
                "upcoming_integrations": [
                    "Google Drive & Contacts (Phase 4)",
                    "Google Calendar (Phase 5)",
                    "Voice Notes & PDF/Local Files (Phase 6)",
                ],
            },
        )


def build_default_tool_registry() -> ToolRegistry:
    """Create the tool registry with built-in utility tools."""
    registry = ToolRegistry()
    registry.register(GetCurrentDateTimeTool())
    registry.register(ListCapabilitiesTool(registry))
    return registry
