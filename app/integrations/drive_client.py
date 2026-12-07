"""Async Google Drive REST API v3 client backed by Google OAuth 2.0."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx

from app.core.exceptions import SahiiError
from app.integrations.google_auth import GoogleOAuthManager
from app.services.document_processor import (
    DocumentProcessingError,
    extract_text_from_bytes,
)

DRIVE_BASE_URL = "https://www.googleapis.com/drive/v3"

GOOGLE_EXPORT_MIME_MAP = {
    "application/vnd.google-apps.document": "text/plain",
    "application/vnd.google-apps.spreadsheet": "text/csv",
    "application/vnd.google-apps.presentation": "text/plain",
}


class DriveAPIError(SahiiError):
    """Raised when Google Drive API returns an error response."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class DriveClient:
    """Real async wrapper around Google Drive REST API v3."""

    def __init__(
        self,
        auth_manager: GoogleOAuthManager,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._auth = auth_manager
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=25.0)

    async def _request(
        self,
        user_id: str,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> httpx.Response:
        access_token = await self._auth.get_valid_access_token(user_id)
        url = f"{DRIVE_BASE_URL}{path}"
        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            resp = await self._client.request(
                method, url, headers=headers, params=params, json=json_body
            )
        except httpx.HTTPError as exc:
            raise DriveAPIError(f"Network error calling Google Drive API: {exc}") from exc

        if resp.status_code >= 400:
            raise DriveAPIError(
                f"Google Drive API error ({resp.status_code}): {resp.text[:300]}",
                status_code=resp.status_code,
            )
        return resp

    async def search_files(
        self,
        user_id: str,
        query: str = "",
        max_results: int = 10,
    ) -> List[Dict[str, Any]]:
        """Search non-trashed Drive files by name or fullText."""
        capped = max(1, min(max_results, 25))
        safe_q = query.replace("'", "\\'").strip()
        if safe_q:
            drive_q = (
                f"trashed = false and (name contains '{safe_q}' or fullText contains '{safe_q}')"
            )
        else:
            drive_q = "trashed = false"

        resp = await self._request(
            user_id,
            "GET",
            "/files",
            params={
                "q": drive_q,
                "pageSize": capped,
                "orderBy": "modifiedTime desc",
                "fields": "files(id,name,mimeType,modifiedTime,size,webViewLink)",
            },
        )
        return resp.json().get("files") or []

    async def read_file_text(
        self,
        user_id: str,
        file_id: str,
        max_chars: int = 8000,
    ) -> Dict[str, Any]:
        """Read text from a Google Doc/Sheet/Slide, PDF, DOCX, or text file in Drive."""
        meta_resp = await self._request(
            user_id,
            "GET",
            f"/files/{file_id}",
            params={"fields": "id,name,mimeType,size,webViewLink"},
        )
        meta = meta_resp.json()
        mime_type = meta.get("mimeType", "")
        name = meta.get("name", "")

        if mime_type in GOOGLE_EXPORT_MIME_MAP:
            export_mime = GOOGLE_EXPORT_MIME_MAP[mime_type]
            content_resp = await self._request(
                user_id,
                "GET",
                f"/files/{file_id}/export",
                params={"mimeType": export_mime},
            )
            text = content_resp.text
            if len(text) > max_chars:
                text = text[:max_chars] + "\n...[truncated]"
        else:
            content_resp = await self._request(
                user_id,
                "GET",
                f"/files/{file_id}",
                params={"alt": "media"},
            )
            try:
                text = extract_text_from_bytes(
                    data=content_resp.content,
                    filename=name,
                    mime_type=mime_type,
                    max_chars=max_chars,
                )
            except DocumentProcessingError as exc:
                return {
                    "id": meta.get("id", file_id),
                    "name": name,
                    "mimeType": mime_type,
                    "webViewLink": meta.get("webViewLink"),
                    "content": None,
                    "note": str(exc),
                }

        return {
            "id": meta.get("id", file_id),
            "name": name,
            "mimeType": mime_type,
            "webViewLink": meta.get("webViewLink"),
            "content": text,
        }

    async def rename_file(self, user_id: str, file_id: str, new_name: str) -> Dict[str, Any]:
        """Rename an existing file or folder in Google Drive."""
        resp = await self._request(
            user_id,
            "PATCH",
            f"/files/{file_id}",
            params={"fields": "id,name,webViewLink"},
            json_body={"name": new_name},
        )
        return resp.json()

    async def share_file(
        self,
        user_id: str,
        file_id: str,
        email: str,
        role: str = "reader",
    ) -> Dict[str, Any]:
        """Share a Google Drive file with an email address (reader/commenter/writer)."""
        valid_role = role if role in {"reader", "commenter", "writer"} else "reader"
        resp = await self._request(
            user_id,
            "POST",
            f"/files/{file_id}/permissions",
            json_body={
                "type": "user",
                "role": valid_role,
                "emailAddress": email,
            },
        )
        data = resp.json()
        return {
            "shared": True,
            "file_id": file_id,
            "email": email,
            "role": valid_role,
            "permission_id": data.get("id"),
        }

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
