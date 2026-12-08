"""Tests for Phase 7: Persistent Personal Memory, secret filtering, and Daily Briefing scheduler."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import httpx

from app.agent.conversation_store import SQLiteConversationStore
from app.agent.llm_client import MultiProviderLLMClient
from app.agent.orchestrator import AgentOrchestrator
from app.agent.tool_registry import build_default_tool_registry
from app.core.config import Settings
from app.memory.store import MemorySecurityError, PersonalMemoryStore
from app.memory.tools import register_memory_tools
from app.schemas.whatsapp import IncomingMessage, MessageType
from app.services.telegram_bot import TelegramBotBridge
from app.workers.scheduler import DailyBriefingScheduler


class TestPhase7MemoryAndScheduler(unittest.TestCase):
    def test_memory_crud_and_secret_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = PersonalMemoryStore(Path(tmpdir) / "mem.db")

            saved = store.save_memory("u1", "email_tone", "Concise and formal", category="preference")
            self.assertEqual(saved["key"], "email_tone")

            # Update existing key
            store.save_memory("u1", "email_tone", "Warm and concise", category="preference")
            items = store.list_memories("u1")
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["value"], "Warm and concise")

            # Secret guard MUST block passwords & API keys
            with self.assertRaises(MemorySecurityError):
                store.save_memory("u1", "gmail_password", "my_secret_123")
            with self.assertRaises(MemorySecurityError):
                store.save_memory("u1", "groq", "gsk_1234567890abcdefghij")

            # Delete works
            self.assertTrue(store.delete_memory("u1", "email_tone"))
            self.assertEqual(store.list_memories("u1"), [])

    def test_memory_injected_into_prompt_and_sqlite_conversation_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "sahii.db"
            mem = PersonalMemoryStore(db_path)
            mem.save_memory("919336268171", "email_tone", "Always keep emails under 5 lines")

            seen_system_prompts: List[str] = []

            def llm_handler(request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content.decode("utf-8"))
                seen_system_prompts.append(body["messages"][0]["content"])
                return httpx.Response(
                    200,
                    json={
                        "model": "gemini-2.5-flash",
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {"role": "assistant", "content": "Short reply!"},
                            }
                        ],
                    },
                )

            settings = Settings(
                whatsapp_allowed_numbers=["919336268171"],
                llm_provider_order=["gemini"],
                gemini_api_key="gem_key",
            )

            async def run():
                http = httpx.AsyncClient(transport=httpx.MockTransport(llm_handler))
                conv = SQLiteConversationStore(db_path, max_messages=10)
                registry = build_default_tool_registry()
                register_memory_tools(registry, mem)
                orch = AgentOrchestrator(
                    settings=settings,
                    llm_client=MultiProviderLLMClient(settings, http_client=http),
                    tool_registry=registry,
                    conversation_store=conv,
                    memory_store=mem,
                )
                await orch.process_message(
                    IncomingMessage(
                        message_id="m1",
                        sender_wa_id="919336268171",
                        timestamp="1",
                        message_type=MessageType.TEXT,
                        text="Draft an email",
                    )
                )
                # Re-open SQLiteConversationStore to confirm persistence across restarts
                reopened = SQLiteConversationStore(db_path, max_messages=10)
                history = await reopened.get_history("919336268171")
                await http.aclose()
                return history

            history = asyncio.run(run())
            self.assertIn("Always keep emails under 5 lines", seen_system_prompts[0])
            self.assertEqual(len(history), 2)
            self.assertEqual(history[0]["content"], "Draft an email")

    def test_daily_briefing_scheduler_triggers_once_at_configured_time(self) -> None:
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
                            "message": {
                                "role": "assistant",
                                "content": "- 10:00 AM: DSP Lecture\n- 1 unread email from Prof",
                            },
                        }
                    ],
                },
            )

        settings = Settings(
            default_timezone="Asia/Kolkata",
            whatsapp_allowed_numbers=["919336268171"],
            telegram_bot_token="123:TOK",
            telegram_allowed_user_ids=["1194872351"],
            llm_provider_order=["gemini"],
            gemini_api_key="gem_key",
            daily_briefing_time="08:30",
        )
        fixed_morning = datetime(2026, 12, 9, 8, 30, tzinfo=ZoneInfo("Asia/Kolkata"))

        async def run():
            tg_http = httpx.AsyncClient(transport=httpx.MockTransport(tg_handler))
            llm_http = httpx.AsyncClient(transport=httpx.MockTransport(llm_handler))
            with tempfile.TemporaryDirectory() as tmpdir:
                conv = SQLiteConversationStore(Path(tmpdir) / "b.db")
                orch = AgentOrchestrator(
                    settings=settings,
                    llm_client=MultiProviderLLMClient(settings, http_client=llm_http),
                    tool_registry=build_default_tool_registry(),
                    conversation_store=conv,
                )
                bot = TelegramBotBridge(settings=settings, orchestrator=orch, http_client=tg_http)
                sched = DailyBriefingScheduler(
                    settings=settings,
                    orchestrator=orch,
                    telegram_bot=bot,
                    now_provider=lambda: fixed_morning,
                )
                first = await sched.tick_once()
                second = await sched.tick_once()  # Same day -> must NOT double-send
            await tg_http.aclose()
            await llm_http.aclose()
            return first, second

        first, second = asyncio.run(run())
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(len(tg_sent), 1)
        self.assertIn("Daily Briefing", tg_sent[0]["text"])


if __name__ == "__main__":
    unittest.main()
