"""Async speech-to-text transcription client (Groq free Whisper / OpenAI-compatible)."""

from __future__ import annotations

import logging
from typing import Optional

import httpx

from app.core.config import Settings
from app.core.exceptions import ConfigurationError, SahiiError

logger = logging.getLogger(__name__)


class TranscriptionError(SahiiError):
    """Raised when speech-to-text transcription fails."""


class SpeechToTextClient:
    """Transcribes voice notes using Groq's free Whisper API (or OpenAI-compatible STT)."""

    def __init__(
        self,
        settings: Settings,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._settings = settings
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=45.0)

    def _resolve_credentials(self) -> tuple[str, str, str]:
        api_key = self._settings.stt_api_key or self._settings.groq_api_key
        if not api_key:
            raise ConfigurationError(
                "No STT API key configured. Set GROQ_API_KEY (free Whisper) or STT_API_KEY in .env."
            )
        base_url = (self._settings.stt_base_url or self._settings.groq_base_url).rstrip("/")
        model = self._settings.stt_model
        return base_url, api_key, model

    async def transcribe(
        self,
        audio_bytes: bytes,
        filename: str = "voice.ogg",
        mime_type: str = "audio/ogg",
        language: Optional[str] = None,
    ) -> str:
        """Convert audio bytes (OGG/Opus, MP3, WAV, M4A) into text."""
        base_url, api_key, model = self._resolve_credentials()
        url = f"{base_url}/audio/transcriptions"

        data = {"model": model, "response_format": "json"}
        if language:
            data["language"] = language

        try:
            resp = await self._client.post(
                url,
                headers={"Authorization": f"Bearer {api_key}"},
                data=data,
                files={"file": (filename, audio_bytes, mime_type)},
            )
        except httpx.HTTPError as exc:
            raise TranscriptionError(f"Network error during transcription: {exc}") from exc

        if resp.status_code >= 400:
            raise TranscriptionError(
                f"STT API error ({resp.status_code}): {resp.text[:300]}"
            )

        payload = resp.json()
        text = (payload.get("text") or "").strip()
        if not text:
            raise TranscriptionError("Transcription returned empty text.")
        logger.info("Transcribed audio (%d bytes) -> %d chars", len(audio_bytes), len(text))
        return text

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
