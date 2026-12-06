"""Google OAuth 2.0 manager with Fernet-encrypted token persistence and auto-refresh."""

from __future__ import annotations

import json
import logging
import secrets
import time
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel

from app.core.config import Settings
from app.core.exceptions import ConfigurationError, SahiiError

logger = logging.getLogger(__name__)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

DEFAULT_GOOGLE_SCOPES = [
    # Phase 3: Gmail
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.modify",
    # Phase 4: Google Drive & Contacts
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/contacts",
    # Phase 5: Google Calendar
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
]


class GoogleAuthError(SahiiError):
    """Raised when Google OAuth authorization or token refresh fails."""


class StoredOAuthToken(BaseModel):
    access_token: str
    refresh_token: Optional[str] = None
    expires_at: float
    scope: str = ""
    token_type: str = "Bearer"


class EncryptedTokenStore:
    """Stores per-user OAuth tokens encrypted at rest using Fernet (AES-128-CBC + HMAC)."""

    def __init__(self, store_path: Path, encryption_key: Optional[str] = None) -> None:
        self._store_path = store_path
        self._store_path.parent.mkdir(parents=True, exist_ok=True)
        self._fernet = self._init_fernet(encryption_key)

    def _init_fernet(self, encryption_key: Optional[str]) -> Fernet:
        if encryption_key:
            return Fernet(encryption_key.encode("utf-8"))

        key_path = self._store_path.with_suffix(".key")
        if key_path.is_file():
            key_bytes = key_path.read_bytes().strip()
        else:
            key_bytes = Fernet.generate_key()
            key_path.write_bytes(key_bytes)
        return Fernet(key_bytes)

    def _load_all(self) -> Dict[str, str]:
        if not self._store_path.is_file():
            return {}
        try:
            return json.loads(self._store_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}

    def _save_all(self, data: Dict[str, str]) -> None:
        self._store_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def save_token(self, user_id: str, token: StoredOAuthToken) -> None:
        all_tokens = self._load_all()
        raw_json = (
            token.model_dump_json()
            if hasattr(token, "model_dump_json")
            else token.json()
        )
        encrypted = self._fernet.encrypt(raw_json.encode("utf-8")).decode("utf-8")
        all_tokens[user_id] = encrypted
        self._save_all(all_tokens)

    def get_token(self, user_id: str) -> Optional[StoredOAuthToken]:
        all_tokens = self._load_all()
        encrypted = all_tokens.get(user_id)
        if not encrypted:
            return None
        try:
            decrypted = self._fernet.decrypt(encrypted.encode("utf-8")).decode("utf-8")
            return StoredOAuthToken(**json.loads(decrypted))
        except (InvalidToken, json.JSONDecodeError) as exc:
            logger.error("Failed to decrypt stored token for user %s: %s", user_id, exc)
            return None

    def delete_token(self, user_id: str) -> None:
        all_tokens = self._load_all()
        if user_id in all_tokens:
            del all_tokens[user_id]
            self._save_all(all_tokens)


class GoogleOAuthManager:
    """Manages Google OAuth 2.0 consent URLs, code exchange, and token refresh."""

    def __init__(
        self,
        settings: Settings,
        token_store: Optional[EncryptedTokenStore] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        scopes: Optional[List[str]] = None,
    ) -> None:
        self._settings = settings
        self._scopes = scopes or DEFAULT_GOOGLE_SCOPES
        self._store = token_store or EncryptedTokenStore(
            store_path=Path(settings.token_store_path),
            encryption_key=settings.token_encryption_key or None,
        )
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=15.0)
        self._pending_states: Dict[str, str] = {}

    def _ensure_oauth_config(self) -> None:
        if not self._settings.google_client_id or not self._settings.google_client_secret:
            raise ConfigurationError(
                "GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be set in .env to use Google services."
            )

    def build_authorization_url(
        self,
        user_id: str,
        redirect_uri: Optional[str] = None,
    ) -> str:
        """Generate a Google OAuth 2.0 authorization URL with CSRF state protection."""
        self._ensure_oauth_config()
        state = secrets.token_urlsafe(24)
        self._pending_states[state] = user_id
        params = {
            "client_id": self._settings.google_client_id,
            "redirect_uri": redirect_uri or self._settings.google_redirect_uri,
            "response_type": "code",
            "scope": " ".join(self._scopes),
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
        return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"

    def resolve_state(self, state: str) -> Optional[str]:
        return self._pending_states.pop(state, None)

    async def exchange_code(
        self,
        user_id: str,
        code: str,
        redirect_uri: Optional[str] = None,
    ) -> StoredOAuthToken:
        """Exchange authorization code for access + refresh tokens and persist encrypted."""
        self._ensure_oauth_config()
        resp = await self._client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": self._settings.google_client_id,
                "client_secret": self._settings.google_client_secret,
                "redirect_uri": redirect_uri or self._settings.google_redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        if resp.status_code >= 400:
            raise GoogleAuthError(f"Google token exchange failed ({resp.status_code}): {resp.text}")

        data = resp.json()
        token = StoredOAuthToken(
            access_token=data["access_token"],
            refresh_token=data.get("refresh_token"),
            expires_at=time.time() + float(data.get("expires_in", 3600)) - 60.0,
            scope=data.get("scope", ""),
            token_type=data.get("token_type", "Bearer"),
        )
        self._store.save_token(user_id, token)
        logger.info("Stored encrypted Google OAuth token for user %s", user_id)
        return token

    async def get_valid_access_token(self, user_id: str) -> str:
        """Return a fresh Google access token, automatically refreshing if expired."""
        token = self._store.get_token(user_id)
        if token is None:
            raise GoogleAuthError(
                "Google account is not connected yet. Run 'python connect_google.py' "
                "or visit /auth/google/start to authorize Google Workspace."
            )

        if time.time() < token.expires_at:
            return token.access_token

        if not token.refresh_token:
            raise GoogleAuthError(
                "Google access token expired and no refresh token is stored. Please re-authorize."
            )

        self._ensure_oauth_config()
        resp = await self._client.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": self._settings.google_client_id,
                "client_secret": self._settings.google_client_secret,
                "refresh_token": token.refresh_token,
                "grant_type": "refresh_token",
            },
        )
        if resp.status_code >= 400:
            raise GoogleAuthError(
                f"Failed to refresh Google access token ({resp.status_code}): {resp.text}"
            )

        data = resp.json()
        refreshed = StoredOAuthToken(
            access_token=data["access_token"],
            refresh_token=token.refresh_token,
            expires_at=time.time() + float(data.get("expires_in", 3600)) - 60.0,
            scope=data.get("scope", token.scope),
            token_type=data.get("token_type", "Bearer"),
        )
        self._store.save_token(user_id, refreshed)
        return refreshed.access_token

    def is_connected(self, user_id: str) -> bool:
        return self._store.get_token(user_id) is not None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
