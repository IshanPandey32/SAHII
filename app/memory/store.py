"""SQLite-backed persistent personal memory store with secret-filtering."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from app.core.exceptions import SahiiError

SECRET_PATTERNS = [
    re.compile(
        r"(?:^|[\s_\-])(password|passwd|pin\s*code|cvv|otp|access_token|refresh_token|client_secret|api_key)(?:$|[\s_\-])",
        re.I,
    ),
    re.compile(r"(gsk_[A-Za-z0-9]{15,}|AIza[A-Za-z0-9_\-]{20,}|sk-[A-Za-z0-9]{20,})"),
]


class MemorySecurityError(SahiiError):
    """Raised when an attempt is made to store credentials or secrets in memory."""


class PersonalMemoryStore:
    """Persists user preferences, frequent contacts, and workflow rules in SQLite."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS personal_memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    mem_key TEXT NOT NULL,
                    mem_value TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, mem_key)
                )
                """
            )
            conn.commit()

    @staticmethod
    def _reject_if_secret(text: str) -> None:
        for pattern in SECRET_PATTERNS:
            if pattern.search(text):
                raise MemorySecurityError(
                    "Refused to store sensitive credentials, passwords, or API tokens in personal memory."
                )

    def save_memory(
        self,
        user_id: str,
        key: str,
        value: str,
        category: str = "preference",
    ) -> Dict[str, str]:
        clean_key = key.strip().lower().replace(" ", "_")
        clean_val = value.strip()
        clean_cat = category.strip().lower() or "preference"

        self._reject_if_secret(clean_key)
        self._reject_if_secret(clean_val)

        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO personal_memories (user_id, category, mem_key, mem_value, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id, mem_key) DO UPDATE SET
                    category = excluded.category,
                    mem_value = excluded.mem_value,
                    updated_at = excluded.updated_at
                """,
                (user_id, clean_cat, clean_key, clean_val, now_iso),
            )
            conn.commit()
        return {
            "key": clean_key,
            "category": clean_cat,
            "value": clean_val,
            "updated_at": now_iso,
        }

    def list_memories(self, user_id: str, category: Optional[str] = None) -> List[Dict[str, str]]:
        with self._connect() as conn:
            if category:
                rows = conn.execute(
                    """
                    SELECT id, category, mem_key, mem_value, updated_at
                    FROM personal_memories
                    WHERE user_id = ? AND category = ?
                    ORDER BY updated_at DESC
                    """,
                    (user_id, category.strip().lower()),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, category, mem_key, mem_value, updated_at
                    FROM personal_memories
                    WHERE user_id = ?
                    ORDER BY updated_at DESC
                    """,
                    (user_id,),
                ).fetchall()
        return [
            {
                "id": str(r["id"]),
                "category": r["category"],
                "key": r["mem_key"],
                "value": r["mem_value"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    def delete_memory(self, user_id: str, key: str) -> bool:
        clean_key = key.strip().lower().replace(" ", "_")
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM personal_memories WHERE user_id = ? AND mem_key = ?",
                (user_id, clean_key),
            )
            conn.commit()
            return cur.rowcount > 0

    def format_for_prompt(self, user_id: str, limit: int = 25) -> str:
        """Render stored personal memories as a compact block for the LLM system prompt."""
        items = self.list_memories(user_id)[:limit]
        if not items:
            return ""
        lines = ["Stored personal memories for this user:"]
        for item in items:
            lines.append(f"- [{item['category']}] {item['key']}: {item['value']}")
        return "\n".join(lines)
