"""In-memory TTL approval manager for sensitive actions (sending emails, etc.)."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Dict, Optional

from pydantic import BaseModel, Field


class PendingApproval(BaseModel):
    """Represents a validated mutating action awaiting explicit user confirmation."""

    approval_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    user_id: str
    tool_name: str
    arguments: Dict[str, Any]
    preview_text: str
    expires_at: float


class ApprovalManager:
    """Stores one active pending approval per user with automatic TTL expiry."""

    def __init__(self, ttl_seconds: int = 900) -> None:
        self._ttl_seconds = ttl_seconds
        self._pending: Dict[str, PendingApproval] = {}
        self._lock = asyncio.Lock()

    async def create(
        self,
        user_id: str,
        tool_name: str,
        arguments: Dict[str, Any],
        preview_text: str,
    ) -> PendingApproval:
        approval = PendingApproval(
            user_id=user_id,
            tool_name=tool_name,
            arguments=arguments,
            preview_text=preview_text,
            expires_at=time.monotonic() + self._ttl_seconds,
        )
        async with self._lock:
            self._pending[user_id] = approval
        return approval

    async def get(self, user_id: str) -> Optional[PendingApproval]:
        now = time.monotonic()
        async with self._lock:
            item = self._pending.get(user_id)
            if item is None:
                return None
            if item.expires_at <= now:
                self._pending.pop(user_id, None)
                return None
            return item

    async def pop(self, user_id: str) -> Optional[PendingApproval]:
        now = time.monotonic()
        async with self._lock:
            item = self._pending.pop(user_id, None)
            if item is None or item.expires_at <= now:
                return None
            return item
