"""Personal memory tools registered in SAHII's ToolRegistry."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from app.agent.tool_registry import BaseTool, ToolContext, ToolRegistry, ToolResult
from app.memory.store import MemorySecurityError, PersonalMemoryStore


class SaveMemoryArgs(BaseModel):
    key: str = Field(
        ...,
        description="Short snake_case identifier (e.g., 'email_tone', 'resume_folder', 'preferred_language').",
    )
    value: str = Field(
        ...,
        description="The preference, frequent contact note, or workflow rule to remember.",
    )
    category: str = Field(
        default="preference",
        description="Category: 'preference', 'contact', 'folder', 'workflow', or 'profile'.",
    )


class ListMemoriesArgs(BaseModel):
    category: Optional[str] = Field(
        default=None,
        description="Optional category filter ('preference', 'contact', 'folder', 'workflow').",
    )


class DeleteMemoryArgs(BaseModel):
    key: str = Field(..., description="The memory key to delete.")


class MemorySaveTool(BaseTool):
    name = "memory_save"
    description = (
        "Save or update an enduring personal preference, writing style, commonly used folder, "
        "or workflow instruction. NEVER store passwords, OTPs, or API keys."
    )
    args_schema = SaveMemoryArgs
    requires_approval = False

    def __init__(self, store: PersonalMemoryStore) -> None:
        self._store = store

    async def execute(self, args: SaveMemoryArgs, context: ToolContext) -> ToolResult:
        try:
            saved = self._store.save_memory(
                user_id=context.sender_wa_id,
                key=args.key,
                value=args.value,
                category=args.category,
            )
            return ToolResult(success=True, data=saved)
        except MemorySecurityError as exc:
            return ToolResult(success=False, error=str(exc))


class MemoryListTool(BaseTool):
    name = "memory_list"
    description = "Inspect all stored personal memories and preferences for the user."
    args_schema = ListMemoriesArgs
    requires_approval = False

    def __init__(self, store: PersonalMemoryStore) -> None:
        self._store = store

    async def execute(self, args: ListMemoriesArgs, context: ToolContext) -> ToolResult:
        items = self._store.list_memories(
            user_id=context.sender_wa_id,
            category=args.category,
        )
        return ToolResult(success=True, data={"count": len(items), "memories": items})


class MemoryDeleteTool(BaseTool):
    name = "memory_delete"
    description = "Delete a stored personal memory by its key."
    args_schema = DeleteMemoryArgs
    requires_approval = False

    def __init__(self, store: PersonalMemoryStore) -> None:
        self._store = store

    async def execute(self, args: DeleteMemoryArgs, context: ToolContext) -> ToolResult:
        deleted = self._store.delete_memory(user_id=context.sender_wa_id, key=args.key)
        if not deleted:
            return ToolResult(success=False, error=f"No memory found with key '{args.key}'.")
        return ToolResult(success=True, data={"deleted": True, "key": args.key})


def register_memory_tools(registry: ToolRegistry, store: PersonalMemoryStore) -> None:
    """Register Phase 7 personal memory tools on the shared ToolRegistry."""
    registry.register(MemorySaveTool(store))
    registry.register(MemoryListTool(store))
    registry.register(MemoryDeleteTool(store))
