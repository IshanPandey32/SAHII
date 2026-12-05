"""Application configuration loaded from environment variables and optional .env file."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

from pydantic import BaseModel, Field


def _load_dotenv_file(env_path: Path) -> None:
    """Minimal .env loader (sets variables only if not already present in os.environ)."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _parse_csv(raw: str) -> List[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


class LLMProviderSpec(BaseModel):
    """Connection specification for a single OpenAI-compatible LLM provider."""

    name: str
    base_url: str
    api_key: str
    model: str
    extra_headers: Dict[str, str] = Field(default_factory=dict)


class Settings(BaseModel):
    """Centralized, typed configuration for SAHII."""

    # Application
    app_name: str = Field(default="SAHII")
    app_env: str = Field(default="development")
    log_level: str = Field(default="INFO")
    host: str = Field(default="0.0.0.0")
    port: int = Field(default=8000)
    default_timezone: str = Field(default="Asia/Kolkata")

    # WhatsApp Cloud API (Meta)
    whatsapp_api_version: str = Field(default="v21.0")
    whatsapp_phone_number_id: str = Field(default="")
    whatsapp_access_token: str = Field(default="")
    whatsapp_verify_token: str = Field(default="")
    whatsapp_app_secret: str = Field(default="")
    whatsapp_verify_signature: bool = Field(default=True)
    whatsapp_allowed_numbers: List[str] = Field(default_factory=list)
    whatsapp_request_timeout_seconds: float = Field(default=15.0)

    # Telegram Bot API
    telegram_bot_token: str = Field(default="")
    telegram_allowed_user_ids: List[str] = Field(default_factory=list)
    telegram_webhook_secret: str = Field(default="")

    # Infrastructure
    redis_url: Optional[str] = Field(default=None)
    database_url: Optional[str] = Field(default=None)
    dedup_ttl_seconds: int = Field(default=86400)

    # Phase 2: Multi-provider free-tier LLM configuration
    llm_provider_order: List[str] = Field(
        default_factory=lambda: ["gemini", "groq", "openrouter"]
    )
    llm_temperature: float = Field(default=0.2)
    llm_max_tokens: int = Field(default=1024)
    llm_timeout_seconds: float = Field(default=30.0)
    llm_max_tool_iterations: int = Field(default=6)
    conversation_history_limit: int = Field(default=20)

    groq_api_key: str = Field(default="")
    groq_base_url: str = Field(default="https://api.groq.com/openai/v1")
    groq_model: str = Field(default="openai/gpt-oss-120b")

    gemini_api_key: str = Field(default="")
    gemini_base_url: str = Field(
        default="https://generativelanguage.googleapis.com/v1beta/openai"
    )
    gemini_model: str = Field(default="gemini-2.5-flash")

    openrouter_api_key: str = Field(default="")
    openrouter_base_url: str = Field(default="https://openrouter.ai/api/v1")
    openrouter_model: str = Field(default="openrouter/free")

    ollama_base_url: str = Field(default="http://localhost:11434/v1")
    ollama_model: str = Field(default="llama3.1:8b")
    custom_llm_base_url: str = Field(default="")
    custom_llm_api_key: str = Field(default="")
    custom_llm_model: str = Field(default="")

    # Phase 3–5: Google OAuth 2.0 & Approval Engine
    google_client_id: str = Field(default="")
    google_client_secret: str = Field(default="")
    google_redirect_uri: str = Field(
        default="http://localhost:8000/auth/google/callback"
    )
    token_encryption_key: str = Field(default="")
    token_store_path: str = Field(default="data/tokens.enc.json")
    approval_ttl_seconds: int = Field(default=900)

    # Phase 6: Voice Transcription & Sandboxed Local Files
    stt_base_url: str = Field(default="")
    stt_api_key: str = Field(default="")
    stt_model: str = Field(default="whisper-large-v3-turbo")
    local_files_root: str = Field(default="")

    # Phase 7: Persistent Memory & Automated Daily Briefing
    memory_db_path: str = Field(default="data/sahii_memory.db")
    daily_briefing_time: str = Field(default="")

    # Phase 8: Security Hardening & Admin Dashboard
    admin_dashboard_token: str = Field(default="")
    rate_limit_per_minute: int = Field(default=60)

    @property
    def whatsapp_base_url(self) -> str:
        return f"https://graph.facebook.com/{self.whatsapp_api_version}"

    @property
    def primary_user_id(self) -> str:
        if self.whatsapp_allowed_numbers:
            return "".join(ch for ch in self.whatsapp_allowed_numbers[0] if ch.isdigit())
        return "local_user"

    def build_llm_provider_chain(self) -> List[LLMProviderSpec]:
        specs: List[LLMProviderSpec] = []
        for raw_name in self.llm_provider_order:
            name = raw_name.strip().lower()
            if name == "groq" and self.groq_api_key:
                specs.append(
                    LLMProviderSpec(
                        name="groq",
                        base_url=self.groq_base_url.rstrip("/"),
                        api_key=self.groq_api_key,
                        model=self.groq_model,
                    )
                )
            elif name == "gemini" and self.gemini_api_key:
                specs.append(
                    LLMProviderSpec(
                        name="gemini",
                        base_url=self.gemini_base_url.rstrip("/"),
                        api_key=self.gemini_api_key,
                        model=self.gemini_model,
                    )
                )
            elif name == "openrouter" and self.openrouter_api_key:
                specs.append(
                    LLMProviderSpec(
                        name="openrouter",
                        base_url=self.openrouter_base_url.rstrip("/"),
                        api_key=self.openrouter_api_key,
                        model=self.openrouter_model,
                        extra_headers={
                            "HTTP-Referer": "https://github.com/sahii-assistant",
                            "X-Title": self.app_name,
                        },
                    )
                )
            elif name == "ollama" and self.ollama_base_url and self.ollama_model:
                specs.append(
                    LLMProviderSpec(
                        name="ollama",
                        base_url=self.ollama_base_url.rstrip("/"),
                        api_key="ollama",
                        model=self.ollama_model,
                    )
                )
            elif (
                name == "custom"
                and self.custom_llm_base_url
                and self.custom_llm_api_key
                and self.custom_llm_model
            ):
                specs.append(
                    LLMProviderSpec(
                        name="custom",
                        base_url=self.custom_llm_base_url.rstrip("/"),
                        api_key=self.custom_llm_api_key,
                        model=self.custom_llm_model,
                    )
                )
        return specs

    @classmethod
    def from_env(cls, env_file: Optional[str] = ".env") -> "Settings":
        if env_file:
            _load_dotenv_file(Path(env_file))

        def _bool(name: str, default: bool) -> bool:
            val = os.getenv(name)
            if val is None:
                return default
            return val.strip().lower() in {"1", "true", "yes", "on"}

        provider_order_raw = os.getenv("LLM_PROVIDER_ORDER", "gemini,groq,openrouter")

        return cls(
            app_name=os.getenv("APP_NAME", "SAHII"),
            app_env=os.getenv("APP_ENV", "development"),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            host=os.getenv("HOST", "0.0.0.0"),
            port=int(os.getenv("PORT", "8000")),
            default_timezone=os.getenv("DEFAULT_TIMEZONE", "Asia/Kolkata"),
            whatsapp_api_version=os.getenv("WHATSAPP_API_VERSION", "v21.0"),
            whatsapp_phone_number_id=os.getenv("WHATSAPP_PHONE_NUMBER_ID", ""),
            whatsapp_access_token=os.getenv("WHATSAPP_ACCESS_TOKEN", ""),
            whatsapp_verify_token=os.getenv("WHATSAPP_VERIFY_TOKEN", ""),
            whatsapp_app_secret=os.getenv("WHATSAPP_APP_SECRET", ""),
            whatsapp_verify_signature=_bool("WHATSAPP_VERIFY_SIGNATURE", True),
            whatsapp_allowed_numbers=_parse_csv(os.getenv("WHATSAPP_ALLOWED_NUMBERS", "")),
            whatsapp_request_timeout_seconds=float(
                os.getenv("WHATSAPP_REQUEST_TIMEOUT_SECONDS", "15.0")
            ),
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
            telegram_allowed_user_ids=_parse_csv(os.getenv("TELEGRAM_ALLOWED_USER_IDS", "")),
            telegram_webhook_secret=os.getenv("TELEGRAM_WEBHOOK_SECRET", ""),
            redis_url=os.getenv("REDIS_URL") or None,
            database_url=os.getenv("DATABASE_URL") or None,
            dedup_ttl_seconds=int(os.getenv("DEDUP_TTL_SECONDS", "86400")),
            llm_provider_order=_parse_csv(provider_order_raw) or ["gemini", "groq", "openrouter"],
            llm_temperature=float(os.getenv("LLM_TEMPERATURE", "0.2")),
            llm_max_tokens=int(os.getenv("LLM_MAX_TOKENS", "1024")),
            llm_timeout_seconds=float(os.getenv("LLM_TIMEOUT_SECONDS", "30.0")),
            llm_max_tool_iterations=int(os.getenv("LLM_MAX_TOOL_ITERATIONS", "6")),
            conversation_history_limit=int(os.getenv("CONVERSATION_HISTORY_LIMIT", "20")),
            groq_api_key=os.getenv("GROQ_API_KEY", ""),
            groq_base_url=os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
            groq_model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
            gemini_api_key=os.getenv("GEMINI_API_KEY", ""),
            gemini_base_url=os.getenv(
                "GEMINI_BASE_URL",
                "https://generativelanguage.googleapis.com/v1beta/openai",
            ),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
            openrouter_api_key=os.getenv("OPENROUTER_API_KEY", ""),
            openrouter_base_url=os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
            openrouter_model=os.getenv("OPENROUTER_MODEL", "openrouter/free"),
            ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
            ollama_model=os.getenv("OLLAMA_MODEL", "llama3.1:8b"),
            custom_llm_base_url=os.getenv("CUSTOM_LLM_BASE_URL", ""),
            custom_llm_api_key=os.getenv("CUSTOM_LLM_API_KEY", ""),
            custom_llm_model=os.getenv("CUSTOM_LLM_MODEL", ""),
            google_client_id=os.getenv("GOOGLE_CLIENT_ID", ""),
            google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET", ""),
            google_redirect_uri=os.getenv(
                "GOOGLE_REDIRECT_URI", "http://localhost:8000/auth/google/callback"
            ),
            token_encryption_key=os.getenv("TOKEN_ENCRYPTION_KEY", ""),
            token_store_path=os.getenv("TOKEN_STORE_PATH", "data/tokens.enc.json"),
            approval_ttl_seconds=int(os.getenv("APPROVAL_TTL_SECONDS", "900")),
            stt_base_url=os.getenv("STT_BASE_URL", ""),
            stt_api_key=os.getenv("STT_API_KEY", ""),
            stt_model=os.getenv("STT_MODEL", "whisper-large-v3-turbo"),
            local_files_root=os.getenv("LOCAL_FILES_ROOT", ""),
            memory_db_path=os.getenv("MEMORY_DB_PATH", "data/sahii_memory.db"),
            daily_briefing_time=os.getenv("DAILY_BRIEFING_TIME", ""),
            admin_dashboard_token=os.getenv("ADMIN_DASHBOARD_TOKEN", ""),
            rate_limit_per_minute=int(os.getenv("RATE_LIMIT_PER_MINUTE", "60")),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings.from_env()
