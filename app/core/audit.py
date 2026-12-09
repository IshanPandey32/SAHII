"""SQLite-backed audit log store for tracking SAHII tool executions and approvals."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List


class AuditLogStore:
    """Persists security and activity audit records in SQLite."""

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
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    status TEXT NOT NULL,
                    detail TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def record(
        self,
        user_id: str,
        action: str,
        status: str,
        detail: str = "",
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (timestamp, user_id, action, status, detail)
                VALUES (?, ?, ?, ?, ?)
                """,
                (now_iso, user_id, action, status, detail[:500]),
            )
            conn.commit()

    def list_recent(self, limit: int = 50) -> List[Dict[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, timestamp, user_id, action, status, detail
                FROM audit_logs
                ORDER BY id DESC
                LIMIT ?
                """,
                (max(1, min(limit, 200)),),
            ).fetchall()
        return [
            {
                "id": str(r["id"]),
                "timestamp": r["timestamp"],
                "user_id": r["user_id"],
                "action": r["action"],
                "status": r["status"],
                "detail": r["detail"],
            }
            for r in rows
        ]

    def summary_stats(self) -> Dict[str, int]:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
            succeeded = conn.execute(
                "SELECT COUNT(*) FROM audit_logs WHERE status = 'success'"
            ).fetchone()[0]
            failed = conn.execute(
                "SELECT COUNT(*) FROM audit_logs WHERE status = 'failed'"
            ).fetchone()[0]
            cancelled = conn.execute(
                "SELECT COUNT(*) FROM audit_logs WHERE status = 'cancelled'"
            ).fetchone()[0]
        return {
            "total": int(total),
            "success": int(succeeded),
            "failed": int(failed),
            "cancelled": int(cancelled),
        }
