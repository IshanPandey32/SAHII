"""In-memory per-IP sliding-window API rate limiter."""

from __future__ import annotations

import time
from collections import deque
from typing import Deque, Dict


class SlidingWindowRateLimiter:
    """Tracks request timestamps per client key over a 60-second sliding window."""

    def __init__(self, max_requests_per_minute: int = 60) -> None:
        self._limit = max_requests_per_minute
        self._buckets: Dict[str, Deque[float]] = {}

    def allow(self, client_key: str) -> bool:
        if self._limit <= 0:
            return True
        now = time.monotonic()
        cutoff = now - 60.0
        bucket = self._buckets.setdefault(client_key, deque())
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= self._limit:
            return False
        bucket.append(now)
        return True
