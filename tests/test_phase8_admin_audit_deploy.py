"""Tests for Phase 8: Admin Dashboard auth, Audit Logs, Rate Limiting, and Telegram Cloud Webhook."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

import httpx
from fastapi.testclient import TestClient

from app.agent.llm_client import MultiProviderLLMClient
from app.core.audit import AuditLogStore
from app.core.config import Settings
from app.main import create_app
from app.memory.store import PersonalMemoryStore
from app.services.dedup_store import InMemoryDedupStore
from app.services.telegram_bot import TelegramBotBridge


class TestPhase8AdminAuditDeploy(unittest.TestCase):
    def test_admin_dashboard_auth_memory_and_audit_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "sahii.db"
            mem = PersonalMemoryStore(db_path)
            mem.save_memory("919336268171", "email_tone", "Concise")
            audit = AuditLogStore(db_path)
            audit.record("919336268171", "gmail_search_emails", "success", "Found 3 emails")

            settings = Settings(
                whatsapp_allowed_numbers=["919336268171"],
                admin_dashboard_token="super_secret_admin_123",
                memory_db_path=str(db_path),
                token_store_path=str(Path(tmpdir) / "tokens.enc.json"),
                rate_limit_per_minute=100,
            )
            app = create_app(
                settings=settings,
                dedup_store=InMemoryDedupStore(),
                memory_store=mem,
                audit_log=audit,
            )
            client = TestClient(app)

            # Without token -> 401
            self.assertEqual(client.get("/admin").status_code, 401)
            self.assertEqual(client.get("/admin/api/overview").status_code, 401)

            # With valid token -> 200 HTML dashboard containing memory & audit entry
            html_resp = client.get("/admin", params={"token": "super_secret_admin_123"})
            self.assertEqual(html_resp.status_code, 200)
            self.assertIn("SAHII Admin Dashboard", html_resp.text)
            self.assertIn("email_tone", html_resp.text)
            self.assertIn("gmail_search_emails", html_resp.text)

            # JSON overview + memory delete via Bearer header
            hdr = {"Authorization": "Bearer super_secret_admin_123"}
            ov = client.get("/admin/api/overview", headers=hdr)
            self.assertEqual(ov.status_code, 200)
            self.assertEqual(ov.json()["audit_stats"]["total"], 1)

            del_resp = client.delete("/admin/api/memories/email_tone", headers=hdr)
            self.assertEqual(del_resp.status_code, 200)
            self.assertEqual(mem.list_memories("919336268171"), [])

    def test_telegram_cloud_webhook_verifies_secret_and_dispatches(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tg_sent: List[Dict[str, Any]] = []

            def tg_handler(request: httpx.Request) -> httpx.Response:
                if request.url.path.endswith("/sendMessage"):
                    tg_sent.append(json.loads(request.content.decode("utf-8")))
                return httpx.Response(200, json={"ok": True, "result": {}})

            def llm_handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(
                    200,
                    json={
                        "model": "gemini-2.5-flash",
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {"role": "assistant", "content": "24/7 Cloud Reply!"},
                            }
                        ],
                    },
                )

            settings = Settings(
                whatsapp_allowed_numbers=["919336268171"],
                telegram_bot_token="123:TOK",
                telegram_allowed_user_ids=["1194872351"],
                telegram_webhook_secret="tg_secret_xyz",
                llm_provider_order=["gemini"],
                gemini_api_key="gem_key",
                memory_db_path=str(Path(tmpdir) / "sahii.db"),
                token_store_path=str(Path(tmpdir) / "tokens.enc.json"),
                rate_limit_per_minute=100,
            )
            llm_client = MultiProviderLLMClient(
                settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(llm_handler))
            )
            app = create_app(
                settings=settings,
                dedup_store=InMemoryDedupStore(),
                llm_client=llm_client,
            )
            # Replace telegram_bot HTTP transport with mock transport
            app.state.telegram_bot = TelegramBotBridge(
                settings=settings,
                orchestrator=app.state.orchestrator,
                http_client=httpx.AsyncClient(transport=httpx.MockTransport(tg_handler)),
            )
            client = TestClient(app)

            update = {
                "update_id": 500,
                "message": {
                    "message_id": 77,
                    "date": 1733600000,
                    "chat": {"id": 1194872351},
                    "from": {"id": 1194872351, "first_name": "Ishan"},
                    "text": "Are you online 24/7?",
                },
            }

            # Wrong secret -> 401
            bad = client.post(
                "/webhook/telegram",
                json=update,
                headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
            )
            self.assertEqual(bad.status_code, 401)

            # Correct secret -> 200 and sends reply
            good = client.post(
                "/webhook/telegram",
                json=update,
                headers={"X-Telegram-Bot-Api-Secret-Token": "tg_secret_xyz"},
            )
            self.assertEqual(good.status_code, 200)
            self.assertEqual(len(tg_sent), 1)
            self.assertEqual(tg_sent[0]["text"], "24/7 Cloud Reply!")

    def test_rate_limiter_returns_429_when_exceeded(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = Settings(
                admin_dashboard_token="tok",
                memory_db_path=str(Path(tmpdir) / "sahii.db"),
                token_store_path=str(Path(tmpdir) / "tokens.enc.json"),
                rate_limit_per_minute=2,
            )
            app = create_app(settings=settings, dedup_store=InMemoryDedupStore())
            client = TestClient(app)

            self.assertEqual(client.get("/admin/api/overview", params={"token": "tok"}).status_code, 200)
            self.assertEqual(client.get("/admin/api/overview", params={"token": "tok"}).status_code, 200)
            self.assertEqual(client.get("/admin/api/overview", params={"token": "tok"}).status_code, 429)


if __name__ == "__main__":
    unittest.main()
