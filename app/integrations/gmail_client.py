"""Async Gmail REST API v1 client backed by Google OAuth 2.0."""

from __future__ import annotations

import base64
import re
from email.message import EmailMessage
from typing import Any, Dict, List, Optional

import httpx

from app.core.exceptions import SahiiError
from app.integrations.google_auth import GoogleOAuthManager

GMAIL_BASE_URL = "https://gmail.googleapis.com/gmail/v1/users/me"


class GmailAPIError(SahiiError):
    """Raised when Gmail API returns an error response."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _extract_header(headers: List[Dict[str, str]], name: str) -> str:
    target = name.lower()
    for hdr in headers:
        if hdr.get("name", "").lower() == target:
            return hdr.get("value", "")
    return ""


def _decode_base64url(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("utf-8")).decode("utf-8", errors="replace")


def _extract_body_text(payload: Dict[str, Any]) -> str:
    """Recursively extract plain text (or stripped HTML fallback) from a Gmail message payload."""
    mime_type = payload.get("mimeType", "")
    body_data = (payload.get("body") or {}).get("data")

    if mime_type == "text/plain" and body_data:
        return _decode_base64url(body_data).strip()

    parts = payload.get("parts") or []
    html_fallback = ""
    for part in parts:
        part_mime = part.get("mimeType", "")
        if part_mime == "text/plain":
            text = _extract_body_text(part)
            if text:
                return text
        elif part_mime.startswith("multipart/"):
            text = _extract_body_text(part)
            if text:
                return text
        elif part_mime == "text/html" and not html_fallback:
            raw_html_data = (part.get("body") or {}).get("data")
            if raw_html_data:
                html_fallback = re.sub(r"<[^>]+>", " ", _decode_base64url(raw_html_data))
                html_fallback = re.sub(r"\s+", " ", html_fallback).strip()

    if body_data and mime_type == "text/html":
        cleaned = re.sub(r"<[^>]+>", " ", _decode_base64url(body_data))
        return re.sub(r"\s+", " ", cleaned).strip()

    return html_fallback


class GmailClient:
    """Real async wrapper around Gmail REST API v1."""

    def __init__(
        self,
        auth_manager: GoogleOAuthManager,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._auth = auth_manager
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=20.0)

    async def _request(
        self,
        user_id: str,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        access_token = await self._auth.get_valid_access_token(user_id)
        url = f"{GMAIL_BASE_URL}{path}"
        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            resp = await self._client.request(
                method, url, headers=headers, params=params, json=json_body
            )
        except httpx.HTTPError as exc:
            raise GmailAPIError(f"Network error calling Gmail API: {exc}") from exc

        if resp.status_code >= 400:
            raise GmailAPIError(
                f"Gmail API error ({resp.status_code}): {resp.text[:300]}",
                status_code=resp.status_code,
            )
        return resp.json() if resp.content else {}

    async def search_emails(
        self,
        user_id: str,
        query: str = "",
        max_results: int = 5,
    ) -> List[Dict[str, Any]]:
        """Search Gmail messages using Gmail search syntax and return metadata summaries."""
        capped = max(1, min(max_results, 15))
        params: Dict[str, Any] = {"maxResults": capped}
        if query.strip():
            params["q"] = query.strip()

        listing = await self._request(user_id, "GET", "/messages", params=params)
        refs = listing.get("messages") or []
        results: List[Dict[str, Any]] = []

        for ref in refs:
            msg_id = ref["id"]
            detail = await self._request(
                user_id,
                "GET",
                f"/messages/{msg_id}",
                params={
                    "format": "metadata",
                    "metadataHeaders": ["From", "To", "Subject", "Date"],
                },
            )
            headers = (detail.get("payload") or {}).get("headers") or []
            results.append(
                {
                    "id": msg_id,
                    "thread_id": detail.get("threadId"),
                    "from": _extract_header(headers, "From"),
                    "to": _extract_header(headers, "To"),
                    "subject": _extract_header(headers, "Subject") or "(No Subject)",
                    "date": _extract_header(headers, "Date"),
                    "snippet": detail.get("snippet", ""),
                    "labels": detail.get("labelIds") or [],
                }
            )
        return results

    async def read_email(
        self,
        user_id: str,
        message_id: str,
        max_body_chars: int = 4000,
    ) -> Dict[str, Any]:
        """Fetch full text and headers for a specific Gmail message."""
        detail = await self._request(
            user_id, "GET", f"/messages/{message_id}", params={"format": "full"}
        )
        payload = detail.get("payload") or {}
        headers = payload.get("headers") or []
        body_text = _extract_body_text(payload)
        if len(body_text) > max_body_chars:
            body_text = body_text[:max_body_chars] + "\n...[truncated]"

        return {
            "id": detail.get("id", message_id),
            "thread_id": detail.get("threadId"),
            "message_id_header": _extract_header(headers, "Message-ID"),
            "from": _extract_header(headers, "From"),
            "to": _extract_header(headers, "To"),
            "subject": _extract_header(headers, "Subject") or "(No Subject)",
            "date": _extract_header(headers, "Date"),
            "body": body_text or detail.get("snippet", ""),
            "labels": detail.get("labelIds") or [],
        }

    async def send_email(
        self,
        user_id: str,
        to: str,
        subject: str,
        body: str,
        cc: Optional[str] = None,
        thread_id: Optional[str] = None,
        in_reply_to: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Send an email (or threaded reply) via Gmail API."""
        msg = EmailMessage()
        msg["To"] = to
        msg["Subject"] = subject
        if cc:
            msg["Cc"] = cc
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = in_reply_to
        msg.set_content(body)

        raw_encoded = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
        payload: Dict[str, Any] = {"raw": raw_encoded}
        if thread_id:
            payload["threadId"] = thread_id

        sent = await self._request(user_id, "POST", "/messages/send", json_body=payload)
        return {
            "sent": True,
            "message_id": sent.get("id"),
            "thread_id": sent.get("threadId"),
            "to": to,
            "subject": subject,
        }

    async def archive_email(self, user_id: str, message_id: str) -> Dict[str, Any]:
        """Archive a Gmail message by removing the INBOX label."""
        updated = await self._request(
            user_id,
            "POST",
            f"/messages/{message_id}/modify",
            json_body={"removeLabelIds": ["INBOX"]},
        )
        return {
            "archived": True,
            "message_id": updated.get("id", message_id),
            "labels": updated.get("labelIds") or [],
        }

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
