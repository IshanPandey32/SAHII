"""Google Drive tools registered in SAHII's ToolRegistry."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.agent.tool_registry import BaseTool, ToolContext, ToolRegistry, ToolResult
from app.integrations.drive_client import DriveAPIError, DriveClient
from app.integrations.google_auth import GoogleAuthError


class SearchDriveArgs(BaseModel):
    query: str = Field(
        default="",
        description="Keywords, file name, or topic to search for in Google Drive (e.g., 'resume', 'DSP notes'). Leave empty to list recent files.",
    )
    max_results: int = Field(default=10, description="Maximum files to return (1 to 25).")


class ReadDriveFileArgs(BaseModel):
    file_id: str = Field(..., description="Google Drive file ID returned by drive_search_files.")


class RenameDriveFileArgs(BaseModel):
    file_id: str = Field(..., description="Google Drive file ID to rename.")
    new_name: str = Field(..., description="New filename.")


class ShareDriveFileArgs(BaseModel):
    file_id: str = Field(..., description="Google Drive file ID to share.")
    email: str = Field(..., description="Recipient email address to share with.")
    role: str = Field(
        default="reader",
        description="Permission role: 'reader', 'commenter', or 'writer'.",
    )


class DriveSearchFilesTool(BaseTool):
    name = "drive_search_files"
    description = (
        "Search or list files in the user's Google Drive by name or content "
        "(e.g., find resume, semester notes, PDFs, or recent documents)."
    )
    args_schema = SearchDriveArgs
    requires_approval = False

    def __init__(self, drive: DriveClient) -> None:
        self._drive = drive

    async def execute(self, args: SearchDriveArgs, context: ToolContext) -> ToolResult:
        try:
            files = await self._drive.search_files(
                user_id=context.sender_wa_id,
                query=args.query,
                max_results=args.max_results,
            )
            return ToolResult(success=True, data={"count": len(files), "files": files})
        except (GoogleAuthError, DriveAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


class DriveReadFileTool(BaseTool):
    name = "drive_read_file"
    description = (
        "Read text content from a Google Doc, Sheet, Slide, or text file in Google Drive "
        "so you can summarize or answer questions about it."
    )
    args_schema = ReadDriveFileArgs
    requires_approval = False

    def __init__(self, drive: DriveClient) -> None:
        self._drive = drive

    async def execute(self, args: ReadDriveFileArgs, context: ToolContext) -> ToolResult:
        try:
            data = await self._drive.read_file_text(
                user_id=context.sender_wa_id,
                file_id=args.file_id,
            )
            return ToolResult(success=True, data=data)
        except (GoogleAuthError, DriveAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


class DriveRenameFileTool(BaseTool):
    name = "drive_rename_file"
    description = "Rename a file in Google Drive. Requires user confirmation."
    args_schema = RenameDriveFileArgs
    requires_approval = True

    def __init__(self, drive: DriveClient) -> None:
        self._drive = drive

    def format_approval_preview(self, args: RenameDriveFileArgs) -> str:
        return (
            f"Confirm renaming Drive file `{args.file_id}` to **{args.new_name}**?\n"
            "Reply *YES* to rename or *NO* to cancel."
        )

    async def execute(self, args: RenameDriveFileArgs, context: ToolContext) -> ToolResult:
        try:
            data = await self._drive.rename_file(
                user_id=context.sender_wa_id,
                file_id=args.file_id,
                new_name=args.new_name,
            )
            return ToolResult(success=True, data=data)
        except (GoogleAuthError, DriveAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


class DriveShareFileTool(BaseTool):
    name = "drive_share_file"
    description = (
        "Share a Google Drive file externally with someone by email. "
        "Always requires explicit user confirmation before sharing."
    )
    args_schema = ShareDriveFileArgs
    requires_approval = True

    def __init__(self, drive: DriveClient) -> None:
        self._drive = drive

    def format_approval_preview(self, args: ShareDriveFileArgs) -> str:
        return (
            "Please confirm sharing this Google Drive file:\n\n"
            f"File ID: {args.file_id}\n"
            f"Share with: {args.email}\n"
            f"Access level: {args.role}\n\n"
            "Reply *YES* to share or *NO* to cancel."
        )

    async def execute(self, args: ShareDriveFileArgs, context: ToolContext) -> ToolResult:
        try:
            data = await self._drive.share_file(
                user_id=context.sender_wa_id,
                file_id=args.file_id,
                email=args.email,
                role=args.role,
            )
            return ToolResult(success=True, data=data)
        except (GoogleAuthError, DriveAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


def register_drive_tools(registry: ToolRegistry, drive_client: DriveClient) -> None:
    """Register all Phase 4 Google Drive tools on the shared ToolRegistry."""
    registry.register(DriveSearchFilesTool(drive_client))
    registry.register(DriveReadFileTool(drive_client))
    registry.register(DriveRenameFileTool(drive_client))
    registry.register(DriveShareFileTool(drive_client))
