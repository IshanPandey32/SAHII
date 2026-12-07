"""Async Telegram Bot API bridge with voice-note transcription and PDF/DOCX reading."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

import httpx

from app.agent.orchestrator import AgentOrchestrator
from app.core.config import Settings
from app.core.exceptions import ConfigurationError, SahiiError
from app.schemas.whatsapp import IncomingMessage, MessageType
from app.services.document_processor import (
    DocumentProcessingError,
    extract_text_from_bytes,
)
from app.services.transcription import SpeechToTextClient, TranscriptionError

logger = logging.getLogger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org"
TELEGRAM_MAX_MESSAGE_LEN = 4000


class TelegramAPIError(SahiiError):
    """Raised when Telegram Bot API returns an error."""


class TelegramBotBridge:
    """Connects a Telegram bot directly to SAHII (text, voice notes, and PDFs/DOCX)."""

    def __init__(
        self,
        settings: Settings,
        orchestrator: AgentOrchestrator,
        stt_client: Optional[SpeechToTextClient] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._settings = settings
        self._orchestrator = orchestrator
        self._stt = stt_client
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=40.0)
        self._offset: Optional[int] = None

    def _ensure_token(self) -> str:
        if not self._settings.telegram_bot_token:
            raise ConfigurationError("TELEGRAM_BOT_TOKEN is not set in .env.")
        return self._settings.telegram_bot_token

    def _api_url(self, method: str) -> str:
        return f"{TELEGRAM_API_BASE}/bot{self._ensure_token()}/{method}"

    async def download_file(self, file_id: str) -> bytes:
        """Resolve a Telegram file_id via getFile and download the binary bytes."""
        resp = await self._client.get(
            self._api_url("getFile"), params={"file_id": file_id}
        )
        if resp.status_code >= 400:
            raise TelegramAPIError(f"Telegram getFile failed ({resp.status_code}): {resp.text}")
        file_path = (resp.json().get("result") or {}).get("file_path")
        if not file_path:
            raise TelegramAPIError("Telegram getFile response missing file_path.")

        file_url = f"{TELEGRAM_API_BASE}/file/bot{self._ensure_token()}/{file_path}"
        dl = await self._client.get(file_url)
        if dl.status_code >= 400:
            raise TelegramAPIError(f"Telegram file download failed ({dl.status_code}).")
        return dl.content

    async def send_typing(self, chat_id: int) -> None:
        try:
            await self._client.post(
                self._api_url("sendChatAction"),
                json={"chat_id": chat_id, "action": "typing"},
            )
        except httpx.HTTPError:
            return

    async def send_message(self, chat_id: int, text: str) -> Dict[str, Any]:
        chunks = [
            text[i : i + TELEGRAM_MAX_MESSAGE_LEN]
            for i in range(0, max(1, len(text)), TELEGRAM_MAX_MESSAGE_LEN)
        ]
        last_resp: Dict[str, Any] = {}
        for chunk in chunks:
            resp = await self._client.post(
                self._api_url("sendMessage"),
                json={"chat_id": chat_id, "text": chunk},
            )
            if resp.status_code >= 400:
                raise TelegramAPIError(
                    f"Telegram sendMessage failed ({resp.status_code}): {resp.text}"
                )
            last_resp = resp.json()
        return last_resp

    def is_user_allowed(self, telegram_user_id: int) -> bool:
        allowed = {uid.strip() for uid in self._settings.telegram_allowed_user_ids if uid.strip()}
        if not allowed:
            return False
        return str(telegram_user_id) in allowed

    async def handle_update(self, update: Dict[str, Any]) -> bool:
        """Process a single Telegram update (text, voice/audio note, or document)."""
        msg = update.get("message")
        if not msg:
            return False

        chat = msg.get("chat") or {}
        sender = msg.get("from") or {}
        chat_id = chat.get("id")
        tg_user_id = sender.get("id")
        if chat_id is None or tg_user_id is None:
            return False

        if not self.is_user_allowed(int(tg_user_id)):
            logger.warning("Ignored Telegram message from unauthorized user_id=%s", tg_user_id)
            if not self._settings.telegram_allowed_user_ids:
                await self.send_message(
                    chat_id,
                    f"SAHII is locked (allowlist empty). Add your Telegram User ID to .env:\n"
                    f"TELEGRAM_ALLOWED_USER_IDS={tg_user_id}\n\n"
                    "Then restart 'python run_telegram.py'.",
                )
            return False

        text = (msg.get("text") or "").strip()
        voice = msg.get("voice") or msg.get("audio")
        document = msg.get("document")
        caption = (msg.get("caption") or "").strip()

        await self.send_typing(chat_id)

        # 1. Voice / audio note -> transcribe with Groq Whisper -> pass to Agent
        if voice and voice.get("file_id"):
            if self._stt is None:
                await self.send_message(
                    chat_id,
                    "Voice transcription isn't configured yet. Set GROQ_API_KEY in .env.",
                )
                return True
            try:
                audio_bytes = await self.download_file(voice["file_id"])
                mime = voice.get("mime_type") or "audio/ogg"
                filename = voice.get("file_name") or "voice.ogg"
                transcript = await self._stt.transcribe(
                    audio_bytes=audio_bytes, filename=filename, mime_type=mime
                )
                text = transcript
                await self.send_message(chat_id, f"Heard: \"{transcript}\"")
                await self.send_typing(chat_id)
            except (TelegramAPIError, ConfigurationError, TranscriptionError) as exc:
                await self.send_message(chat_id, f"Couldn't transcribe voice note: {exc}")
                return True

        # 2. PDF / DOCX / TXT upload -> extract text -> pass to Agent with caption
        elif document and document.get("file_id"):
            filename = document.get("file_name") or "document"
            mime = document.get("mime_type") or ""
            try:
                doc_bytes = await self.download_file(document["file_id"])
                extracted = extract_text_from_bytes(
                    data=doc_bytes, filename=filename, mime_type=mime
                )
                instruction = caption or "Please summarize this document and highlight key points."
                text = (
                    f"{instruction}\n\n"
                    f"[Attached document: {filename}]\n"
                    f"{extracted}"
                )
            except (TelegramAPIError, DocumentProcessingError) as exc:
                await self.send_message(chat_id, f"Couldn't read '{filename}': {exc}")
                return True

        if not text:
            await self.send_message(
                chat_id,
                "Please send a text message, voice note, or PDF/DOCX/TXT document.",
            )
            return True

        incoming = IncomingMessage(
            message_id=f"tg.{msg.get('message_id', '')}",
            sender_wa_id=self._settings.primary_user_id,
            sender_name=sender.get("first_name"),
            timestamp=str(msg.get("date", "")),
            message_type=MessageType.TEXT,
            text=text,
        )
        reply = await self._orchestrator.process_message(incoming)
        await self.send_message(chat_id, reply)
        return True

    async def poll_once(self, timeout: int = 25) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {"timeout": timeout}
        if self._offset is not None:
            params["offset"] = self._offset
        resp = await self._client.get(self._api_url("getUpdates"), params=params)
        if resp.status_code >= 400:
            raise TelegramAPIError(f"Telegram getUpdates failed ({resp.status_code}): {resp.text}")
        updates = resp.json().get("result") or []
        for upd in updates:
            upd_id = upd.get("update_id")
            if upd_id is not None:
                self._offset = int(upd_id) + 1
            await self.handle_update(upd)
        return updates

    async def run_forever(self) -> None:
        self._ensure_token()
        logger.info("SAHII Telegram Bot started (long-polling active)")
        while True:
            try:
                await self.poll_once(timeout=25)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Telegram polling error: %s", exc)
                await asyncio.sleep(3)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
