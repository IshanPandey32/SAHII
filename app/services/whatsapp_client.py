"""Async client for Meta's official WhatsApp Cloud API."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import httpx

from app.core.config import Settings
from app.core.exceptions import ConfigurationError, WhatsAppAPIError

logger = logging.getLogger(__name__)


class WhatsAppClient:
    """Thin, typed wrapper around Meta's WhatsApp Cloud API (Graph API)."""

    def __init__(
        self,
        settings: Settings,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._settings = settings
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=settings.whatsapp_request_timeout_seconds
        )

    def _ensure_credentials(self) -> None:
        if not self._settings.whatsapp_access_token:
            raise ConfigurationError("WHATSAPP_ACCESS_TOKEN is not configured.")
        if not self._settings.whatsapp_phone_number_id:
            raise ConfigurationError("WHATSAPP_PHONE_NUMBER_ID is not configured.")

    @property
    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._settings.whatsapp_access_token}",
            "Content-Type": "application/json",
        }

    @property
    def _messages_url(self) -> str:
        return (
            f"{self._settings.whatsapp_base_url}/"
            f"{self._settings.whatsapp_phone_number_id}/messages"
        )

    async def _post_message(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        self._ensure_credentials()
        try:
            response = await self._client.post(
                self._messages_url,
                headers=self._headers,
                json=payload,
            )
        except httpx.HTTPError as exc:
            raise WhatsAppAPIError(f"Network error calling WhatsApp API: {exc}") from exc

        if response.status_code >= 400:
            raise WhatsAppAPIError(
                message=f"WhatsApp API error ({response.status_code})",
                status_code=response.status_code,
                response_body=response.text,
            )

        return response.json()

    async def send_text(
        self,
        to_wa_id: str,
        body: str,
        reply_to_message_id: Optional[str] = None,
        preview_url: bool = False,
    ) -> Dict[str, Any]:
        """Send a plain text message to a WhatsApp recipient."""
        payload: Dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_wa_id,
            "type": "text",
            "text": {
                "preview_url": preview_url,
                "body": body,
            },
        }
        if reply_to_message_id:
            payload["context"] = {"message_id": reply_to_message_id}

        return await self._post_message(payload)

    async def send_document(
        self,
        to_wa_id: str,
        document_url: str,
        filename: str,
        caption: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Send a document attachment via public/signed URL."""
        doc_obj: Dict[str, Any] = {
            "link": document_url,
            "filename": filename,
        }
        if caption:
            doc_obj["caption"] = caption

        payload: Dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_wa_id,
            "type": "document",
            "document": doc_obj,
        }
        return await self._post_message(payload)

    async def mark_as_read(self, message_id: str) -> Dict[str, Any]:
        """Send read receipt (blue ticks) for an incoming WhatsApp message."""
        payload = {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": message_id,
        }
        return await self._post_message(payload)

    async def get_media_url(self, media_id: str) -> str:
        """Resolve a WhatsApp media ID to its temporary download URL."""
        self._ensure_credentials()
        url = f"{self._settings.whatsapp_base_url}/{media_id}"
        try:
            response = await self._client.get(url, headers=self._headers)
        except httpx.HTTPError as exc:
            raise WhatsAppAPIError(f"Failed to resolve media {media_id}: {exc}") from exc

        if response.status_code >= 400:
            raise WhatsAppAPIError(
                message=f"Media lookup failed ({response.status_code})",
                status_code=response.status_code,
                response_body=response.text,
            )

        data = response.json()
        media_url = data.get("url")
        if not media_url:
            raise WhatsAppAPIError(f"Media lookup response missing 'url' for {media_id}")
        return media_url

    async def download_media(self, media_id: str) -> bytes:
        """Download binary bytes for a voice note, image, or document from Meta."""
        media_url = await self.get_media_url(media_id)
        try:
            response = await self._client.get(
                media_url,
                headers={"Authorization": f"Bearer {self._settings.whatsapp_access_token}"},
            )
        except httpx.HTTPError as exc:
            raise WhatsAppAPIError(f"Failed to download media {media_id}: {exc}") from exc

        if response.status_code >= 400:
            raise WhatsAppAPIError(
                message=f"Media download failed ({response.status_code})",
                status_code=response.status_code,
                response_body=response.text,
            )
        return response.content

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
