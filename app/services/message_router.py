"""Incoming message router — dispatches WhatsApp text, voice notes, and documents to the Agent."""

from __future__ import annotations

import logging
from typing import Optional

from app.agent.orchestrator import AgentOrchestrator
from app.core.exceptions import ConfigurationError, WhatsAppAPIError
from app.schemas.whatsapp import IncomingMessage, MessageType
from app.services.document_processor import (
    DocumentProcessingError,
    extract_text_from_bytes,
)
from app.services.transcription import SpeechToTextClient, TranscriptionError
from app.services.whatsapp_client import WhatsAppClient

logger = logging.getLogger(__name__)


class MessageRouter:
    """Routes verified, deduplicated WhatsApp messages to SAHII's AgentOrchestrator."""

    def __init__(
        self,
        whatsapp_client: WhatsAppClient,
        orchestrator: Optional[AgentOrchestrator] = None,
        stt_client: Optional[SpeechToTextClient] = None,
    ) -> None:
        self._whatsapp = whatsapp_client
        self._orchestrator = orchestrator
        self._stt = stt_client

    async def handle_message(self, message: IncomingMessage) -> None:
        logger.info(
            "Routing incoming message",
            extra={
                "extra_data": {
                    "message_id": message.message_id,
                    "sender_wa_id": message.sender_wa_id,
                    "message_type": message.message_type.value,
                    "has_media": message.media is not None,
                }
            },
        )

        try:
            await self._whatsapp.mark_as_read(message.message_id)
        except (ConfigurationError, WhatsAppAPIError) as exc:
            logger.warning("Could not mark message %s as read: %s", message.message_id, exc)

        if message.message_type in (MessageType.TEXT, MessageType.INTERACTIVE):
            reply_text = (
                await self._orchestrator.process_message(message)
                if self._orchestrator is not None
                else self._build_fallback_ack(message)
            )
        elif message.message_type == MessageType.AUDIO and message.media:
            if self._orchestrator is not None and self._stt is not None:
                try:
                    audio_bytes = await self._whatsapp.download_media(message.media.media_id)
                    transcript = await self._stt.transcribe(
                        audio_bytes=audio_bytes,
                        filename="voice.ogg",
                        mime_type=message.media.mime_type or "audio/ogg",
                    )
                    transcribed_msg = message.copy(update={"text": transcript, "message_type": MessageType.TEXT})
                    reply_text = await self._orchestrator.process_message(transcribed_msg)
                except (WhatsAppAPIError, ConfigurationError, TranscriptionError) as exc:
                    reply_text = f"Couldn't transcribe your voice note: {exc}"
            else:
                reply_text = (
                    f"Received your voice note (media_id: {message.media.media_id}). "
                    "Configure GROQ_API_KEY in .env to enable Whisper transcription."
                )
        elif message.message_type == MessageType.DOCUMENT and message.media:
            if self._orchestrator is not None:
                try:
                    doc_bytes = await self._whatsapp.download_media(message.media.media_id)
                    extracted = extract_text_from_bytes(
                        data=doc_bytes,
                        filename=message.media.filename,
                        mime_type=message.media.mime_type,
                    )
                    prompt = (
                        f"{message.text or 'Please summarize this document.'}\n\n"
                        f"[Attached document: {message.media.filename or 'document'}]\n"
                        f"{extracted}"
                    )
                    doc_msg = message.copy(update={"text": prompt, "message_type": MessageType.TEXT})
                    reply_text = await self._orchestrator.process_message(doc_msg)
                except (WhatsAppAPIError, DocumentProcessingError) as exc:
                    reply_text = f"Couldn't read your document: {exc}"
            else:
                reply_text = f"Received your document ({message.media.filename or 'document'})."
        else:
            reply_text = (
                f"Received a '{message.message_type.value}' message, which is not supported yet."
            )

        try:
            await self._whatsapp.send_text(
                to_wa_id=message.sender_wa_id,
                body=reply_text,
                reply_to_message_id=message.message_id,
            )
        except (ConfigurationError, WhatsAppAPIError) as exc:
            logger.error(
                "Failed to send WhatsApp reply for message %s: %s",
                message.message_id,
                exc,
            )

    @staticmethod
    def _build_fallback_ack(message: IncomingMessage) -> str:
        preview = (message.text or "").strip()
        return (
            f"SAHII webhook active. Received your text message:\n"
            f"\"{preview}\"\n\n"
            "Configure a free LLM API key in .env to enable AI responses."
        )
