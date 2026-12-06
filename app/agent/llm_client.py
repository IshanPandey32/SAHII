"""Multi-provider OpenAI-compatible LLM client with automatic free-tier failover."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

import httpx
from pydantic import BaseModel, Field

from app.core.config import LLMProviderSpec, Settings
from app.core.exceptions import ConfigurationError, LLMProviderError

logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}


class ToolCall(BaseModel):
    """Normalized tool/function call emitted by an LLM."""

    id: str
    name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)


class LLMResponse(BaseModel):
    """Normalized response from any configured LLM provider."""

    provider: str
    model: str
    content: Optional[str] = None
    tool_calls: List[ToolCall] = Field(default_factory=list)
    finish_reason: Optional[str] = None


class MultiProviderLLMClient:
    """Calls OpenAI-compatible /chat/completions endpoints with automatic failover.

    Supports Groq, Google Gemini API (OpenAI-compatible endpoint), OpenRouter
    (:free models), local Ollama, or any custom OpenAI-compatible endpoint.
    If the primary provider hits a rate limit (HTTP 429) or transient server
    error, it automatically fails over to the next configured provider.
    """

    def __init__(
        self,
        settings: Settings,
        providers: Optional[List[LLMProviderSpec]] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._settings = settings
        self._providers = (
            providers if providers is not None else settings.build_llm_provider_chain()
        )
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=settings.llm_timeout_seconds
        )

    @property
    def configured_providers(self) -> List[str]:
        return [p.name for p in self._providers]

    async def chat(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> LLMResponse:
        """Send a chat completion request across the configured provider chain."""
        if not self._providers:
            raise ConfigurationError(
                "No LLM providers are configured. Set at least one of GROQ_API_KEY, "
                "GEMINI_API_KEY, OPENROUTER_API_KEY, OLLAMA_MODEL, or CUSTOM_LLM_* in .env."
            )

        errors: List[str] = []
        for spec in self._providers:
            try:
                response = await self._call_single_provider(spec, messages, tools)
                logger.info(
                    "LLM completion succeeded",
                    extra={
                        "extra_data": {
                            "provider": spec.name,
                            "model": spec.model,
                            "tool_calls": len(response.tool_calls),
                        }
                    },
                )
                return response
            except LLMProviderError as exc:
                errors.append(f"{spec.name}: {exc}")
                logger.warning(
                    "LLM provider failed; trying next fallback if available",
                    extra={
                        "extra_data": {
                            "provider": spec.name,
                            "status_code": exc.status_code,
                            "retryable": exc.retryable,
                            "error": str(exc),
                        }
                    },
                )
                if not exc.retryable and len(self._providers) == 1:
                    raise

        raise LLMProviderError(
            message=f"All configured LLM providers failed: {' | '.join(errors)}",
            provider="multi",
            retryable=False,
        )

    async def _call_single_provider(
        self,
        spec: LLMProviderSpec,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> LLMResponse:
        url = f"{spec.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {spec.api_key}",
            "Content-Type": "application/json",
            **spec.extra_headers,
        }
        payload: Dict[str, Any] = {
            "model": spec.model,
            "messages": messages,
            "temperature": self._settings.llm_temperature,
            "max_tokens": self._settings.llm_max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        try:
            resp = await self._client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise LLMProviderError(
                message=f"Network error: {exc}",
                provider=spec.name,
                retryable=True,
            ) from exc

        if resp.status_code >= 400:
            retryable = resp.status_code in RETRYABLE_STATUS_CODES
            snippet = resp.text[:300]
            raise LLMProviderError(
                message=f"HTTP {resp.status_code}: {snippet}",
                provider=spec.name,
                status_code=resp.status_code,
                retryable=retryable,
            )

        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise LLMProviderError(
                message="Provider returned empty choices list",
                provider=spec.name,
                retryable=True,
            )

        choice = choices[0]
        message = choice.get("message") or {}
        raw_tool_calls = message.get("tool_calls") or []
        parsed_tool_calls: List[ToolCall] = []

        for tc in raw_tool_calls:
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments", "{}")
            if isinstance(raw_args, str):
                try:
                    args_dict = json.loads(raw_args) if raw_args.strip() else {}
                except json.JSONDecodeError:
                    args_dict = {"_raw": raw_args}
            elif isinstance(raw_args, dict):
                args_dict = raw_args
            else:
                args_dict = {}

            parsed_tool_calls.append(
                ToolCall(
                    id=tc.get("id", f"call_{len(parsed_tool_calls)}"),
                    name=fn.get("name", ""),
                    arguments=args_dict,
                )
            )

        return LLMResponse(
            provider=spec.name,
            model=data.get("model") or spec.model,
            content=message.get("content"),
            tool_calls=parsed_tool_calls,
            finish_reason=choice.get("finish_reason"),
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
