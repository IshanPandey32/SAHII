"""Permission-controlled, sandboxed local file management tools."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, Field

from app.agent.tool_registry import BaseTool, ToolContext, ToolRegistry, ToolResult
from app.core.exceptions import SahiiError
from app.services.document_processor import DocumentProcessingError, extract_text_from_file


class LocalFileSecurityError(SahiiError):
    """Raised when a path escapes the configured LOCAL_FILES_ROOT sandbox."""


class SandboxedFileManager:
    """Restricts all local file operations strictly inside ``root_dir``."""

    def __init__(self, root_dir: Path) -> None:
        self._root = root_dir.resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self) -> Path:
        return self._root

    def resolve_safe(self, relative_path: str) -> Path:
        """Resolve a user-supplied relative path and block any directory traversal."""
        cleaned = relative_path.strip().lstrip("/\\")
        candidate = (self._root / cleaned).resolve()
        try:
            candidate.relative_to(self._root)
        except ValueError as exc:
            raise LocalFileSecurityError(
                f"Access denied: path '{relative_path}' is outside the allowed folder."
            ) from exc
        return candidate

    def search_files(self, query: str = "", max_results: int = 20) -> List[dict]:
        needle = query.strip().lower()
        matches: List[dict] = []
        for path in sorted(self._root.rglob("*")):
            if path.is_dir():
                continue
            rel = str(path.relative_to(self._root)).replace("\\", "/")
            if not needle or needle in rel.lower():
                matches.append(
                    {
                        "path": rel,
                        "name": path.name,
                        "size_bytes": path.stat().st_size,
                    }
                )
                if len(matches) >= max_results:
                    break
        return matches

    def read_file(self, relative_path: str, max_chars: int = 8000) -> dict:
        target = self.resolve_safe(relative_path)
        text = extract_text_from_file(target, max_chars=max_chars)
        return {
            "path": str(target.relative_to(self._root)).replace("\\", "/"),
            "name": target.name,
            "content": text,
        }

    def create_folder(self, relative_path: str) -> dict:
        target = self.resolve_safe(relative_path)
        target.mkdir(parents=True, exist_ok=True)
        return {"created": True, "path": str(target.relative_to(self._root)).replace("\\", "/")}

    def rename_or_move(self, src_relative: str, dst_relative: str) -> dict:
        src = self.resolve_safe(src_relative)
        dst = self.resolve_safe(dst_relative)
        if not src.exists():
            raise FileNotFoundError(f"Source file not found: {src_relative}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return {
            "moved": True,
            "from": str(src.relative_to(self._root)).replace("\\", "/"),
            "to": str(dst.relative_to(self._root)).replace("\\", "/"),
        }


class LocalSearchArgs(BaseModel):
    query: str = Field(
        default="",
        description="Optional filename or folder keyword to filter local files. Leave empty to list all.",
    )
    max_results: int = Field(default=20, description="Max files to return.")


class LocalReadArgs(BaseModel):
    path: str = Field(..., description="Relative file path returned by local_search_files.")


class LocalCreateFolderArgs(BaseModel):
    path: str = Field(..., description="Relative folder path to create.")


class LocalMoveArgs(BaseModel):
    source_path: str = Field(..., description="Current relative file path.")
    destination_path: str = Field(..., description="New relative file path or name.")


class LocalSearchFilesTool(BaseTool):
    name = "local_search_files"
    description = "Search files inside the user's explicitly authorized local SAHII folder."
    args_schema = LocalSearchArgs
    requires_approval = False

    def __init__(self, fm: SandboxedFileManager) -> None:
        self._fm = fm

    async def execute(self, args: LocalSearchArgs, context: ToolContext) -> ToolResult:
        try:
            files = self._fm.search_files(query=args.query, max_results=args.max_results)
            return ToolResult(success=True, data={"count": len(files), "files": files})
        except SahiiError as exc:
            return ToolResult(success=False, error=str(exc))


class LocalReadFileTool(BaseTool):
    name = "local_read_file"
    description = "Read and extract text from a local PDF, DOCX, TXT, MD, CSV, or JSON file inside the authorized folder."
    args_schema = LocalReadArgs
    requires_approval = False

    def __init__(self, fm: SandboxedFileManager) -> None:
        self._fm = fm

    async def execute(self, args: LocalReadArgs, context: ToolContext) -> ToolResult:
        try:
            data = self._fm.read_file(args.path)
            return ToolResult(success=True, data=data)
        except (LocalFileSecurityError, DocumentProcessingError, OSError) as exc:
            return ToolResult(success=False, error=str(exc))


class LocalCreateFolderTool(BaseTool):
    name = "local_create_folder"
    description = "Create a new folder inside the authorized local directory. Requires confirmation."
    args_schema = LocalCreateFolderArgs
    requires_approval = True

    def __init__(self, fm: SandboxedFileManager) -> None:
        self._fm = fm

    def format_approval_preview(self, args: LocalCreateFolderArgs) -> str:
        return (
            f"Confirm creating local folder `{args.path}`?\n"
            "Reply *YES* to create or *NO* to cancel."
        )

    async def execute(self, args: LocalCreateFolderArgs, context: ToolContext) -> ToolResult:
        try:
            return ToolResult(success=True, data=self._fm.create_folder(args.path))
        except (LocalFileSecurityError, OSError) as exc:
            return ToolResult(success=False, error=str(exc))


class LocalMoveFileTool(BaseTool):
    name = "local_move_file"
    description = "Rename or move a file inside the authorized local directory. Requires confirmation."
    args_schema = LocalMoveArgs
    requires_approval = True

    def __init__(self, fm: SandboxedFileManager) -> None:
        self._fm = fm

    def format_approval_preview(self, args: LocalMoveArgs) -> str:
        return (
            f"Confirm moving/renaming local file:\n"
            f"From: `{args.source_path}`\n"
            f"To: `{args.destination_path}`\n\n"
            "Reply *YES* to confirm or *NO* to cancel."
        )

    async def execute(self, args: LocalMoveArgs, context: ToolContext) -> ToolResult:
        try:
            return ToolResult(
                success=True,
                data=self._fm.rename_or_move(args.source_path, args.destination_path),
            )
        except (LocalFileSecurityError, FileNotFoundError, OSError) as exc:
            return ToolResult(success=False, error=str(exc))


def register_local_file_tools(
    registry: ToolRegistry,
    local_root: Optional[str],
) -> Optional[SandboxedFileManager]:
    """Register sandboxed local file tools ONLY when LOCAL_FILES_ROOT is explicitly set."""
    if not local_root or not local_root.strip():
        return None
    fm = SandboxedFileManager(Path(local_root.strip()))
    registry.register(LocalSearchFilesTool(fm))
    registry.register(LocalReadFileTool(fm))
    registry.register(LocalCreateFolderTool(fm))
    registry.register(LocalMoveFileTool(fm))
    return fm
