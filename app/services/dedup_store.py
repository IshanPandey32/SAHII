"""Message deduplication store to safely ignore Meta webhook retries."""

from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from typing import Dict, Optional

logger = logging.getLogger(__name__)


class DedupStore(ABC):
    """Abstract interface for atomic message-ID deduplication."""

    @abstractmethod
    async def mark_if_new(self, message_id: str, ttl_seconds: int) -> bool:
        """Record ``message_id`` if unseen.

        Returns ``True`` if this is the first time the message is seen, or
        ``False`` if it is a duplicate delivery.
        """

    async def close(self) -> None:
        """Release underlying connections if any."""


class InMemoryDedupStore(DedupStore):
    """Process-local TTL deduplication store for single-instance dev/testing."""

    def __init__(self) -> None:
        self._seen: Dict[str, float] = {}
        self._lock = asyncio.Lock()

    def _evict_expired(self, now: float) -> None:
        expired = [k for k, exp in self._seen.items() if exp <= now]
        for key in expired:
            self._seen.pop(key, None)

    async def mark_if_new(self, message_id: str, ttl_seconds: int) -> bool:
        now = time.monotonic()
        async with self._lock:
            self._evict_expired(now)
            if message_id in self._seen:
                return False
            self._seen[message_id] = now + ttl_seconds
            return True


class RedisDedupStore(DedupStore):
    """Redis-backed atomic deduplication using ``SET key 1 NX EX ttl``."""

    def __init__(self, redis_url: str, key_prefix: str = "sahii:wamid:") -> None:
        try:
            import redis.asyncio as aioredis  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "redis package is required when REDIS_URL is configured."
            ) from exc

        self._client = aioredis.from_url(redis_url, decode_responses=True)
        self._prefix = key_prefix

    async def mark_if_new(self, message_id: str, ttl_seconds: int) -> bool:
        key = f"{self._prefix}{message_id}"
        created = await self._client.set(key, "1", nx=True, ex=ttl_seconds)
        return bool(created)

    async def close(self) -> None:
        await self._client.aclose()


def build_dedup_store(redis_url: Optional[str]) -> DedupStore:
    """Instantiate RedisDedupStore if REDIS_URL is set, else InMemoryDedupStore."""
    if redis_url:
        try:
            store = RedisDedupStore(redis_url)
            logger.info("Initialized Redis deduplication store")
            return store
        except Exception as exc:  # pragma: no cover - fallback safety
            logger.warning(
                "Failed to initialize Redis dedup store; falling back to in-memory: %s",
                exc,
            )
    logger.info("Initialized in-memory deduplication store")
    return InMemoryDedupStore()
