"""Per-user conversation history stores (in-memory and persistent SQLite)."""

from __future__ import annotations

import asyncio
import sqlite3
from abc import ABC, abstractmethod
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List


class ConversationStore(ABC):
    """Abstract store for maintaining multi-turn chat history per user."""

    @abstractmethod
    async def get_history(self, user_id: str) -> List[Dict[str, Any]]:
        """Return recent messages in OpenAI chat format (role + content)."""

    @abstractmethod
    async def append_messages(self, user_id: str, messages: List[Dict[str, Any]]) -> None:
        """Append one or more messages to the user's conversation history."""

    @abstractmethod
    async def clear(self, user_id: str) -> None:
        """Reset conversation history for the given user."""


class InMemoryConversationStore(ConversationStore):
    """Sliding-window in-memory conversation store (used in tests)."""

    def __init__(self, max_messages: int = 20) -> None:
        self._max_messages = max_messages
        self._histories: Dict[str, Deque[Dict[str, Any]]] = {}
        self._lock = asyncio.Lock()

    async def get_history(self, user_id: str) -> List[Dict[str, Any]]:
        async with self._lock:
            return list(self._histories.get(user_id, []))

    async def append_messages(self, user_id: str, messages: List[Dict[str, Any]]) -> None:
        async with self._lock:
            buf = self._histories.get(user_id)
            if buf is None:
                buf = deque(maxlen=self._max_messages)
                self._histories[user_id] = buf
            for msg in messages:
                buf.append(msg)

    async def clear(self, user_id: str) -> None:
        async with self._lock:
            self._histories.pop(user_id, None)


class SQLiteConversationStore(ConversationStore):
    """SQLite-backed sliding-window conversation store that survives restarts."""

    def __init__(self, db_path: Path, max_messages: int = 20) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._max_messages = max_messages
        self._lock = asyncio.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS conversation_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    async def get_history(self, user_id: str) -> List[Dict[str, Any]]:
        async with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT role, content FROM (
                        SELECT id, role, content
                        FROM conversation_turns
                        WHERE user_id = ?
                        ORDER BY id DESC
                        LIMIT ?
                    ) ORDER BY id ASC
                    """,
                    (user_id, self._max_messages),
                ).fetchall()
            return [{"role": r["role"], "content": r["content"]} for r in rows]

    async def append_messages(self, user_id: str, messages: List[Dict[str, Any]]) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        async with self._lock:
            with self._connect() as conn:
                conn.executemany(
                    """
                    INSERT INTO conversation_turns (user_id, role, content, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    [
                        (user_id, str(m.get("role", "user")), str(m.get("content", "")), now_iso)
                        for m in messages
                    ],
                )
                conn.commit()

    async def clear(self, user_id: str) -> None:
        async with self._lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM conversation_turns WHERE user_id = ?", (user_id,))
                conn.commit()
