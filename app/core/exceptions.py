"""Domain-specific exception hierarchy for SAHII."""

from __future__ import annotations

from typing import Optional


class SahiiError(Exception):
    """Base exception for all SAHII application errors."""


class ConfigurationError(SahiiError):
    """Raised when a required runtime setting or credential is missing."""


class WhatsAppAPIError(SahiiError):
    """Raised when Meta's WhatsApp Cloud API returns an error response."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        response_body: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body


class WebhookSignatureError(SahiiError):
    """Raised when X-Hub-Signature-256 verification fails."""


class LLMProviderError(SahiiError):
    """Raised when an LLM provider call fails."""

    def __init__(
        self,
        message: str,
        provider: str,
        status_code: Optional[int] = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code
        self.retryable = retryable


class ToolExecutionError(SahiiError):
    """Raised when a backend tool fails validation or execution."""
