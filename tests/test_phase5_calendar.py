"""Tests for Phase 5: Google Calendar availability, scheduling, and approval engine."""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List

import httpx
from cryptography.fernet import Fernet

from app.agent.conversation_store import InMemoryConversationStore
from app.agent.llm_client import MultiProviderLLMClient
from app.agent.orchestrator import AgentOrchestrator
from app.agent.tool_registry import build_default_tool_registry
from app.approvals.manager import ApprovalManager
from app.core.config import Settings
from app.integrations.calendar_client import CalendarClient
from app.integrations.calendar_tools import register_calendar_tools
from app.integrations.google_auth import (
    EncryptedTokenStore,
    GoogleOAuthManager,
    StoredOAuthToken,
)
from app.schemas.whatsapp import IncomingMessage, MessageType


class TestPhase5Calendar(unittest.TestCase):
    def _make_settings(self, token_path: str) -> Settings:
        return Settings(
            app_name="SAHII",
            app_env="test",
            default_timezone="Asia/Kolkata",
            whatsapp_allowed_numbers=["919336268171"],
            llm_provider_order=["gemini"],
            gemini_api_key="gemini_test_key",
            google_client_id="gid",
            google_client_secret="gsec",
            token_encryption_key=Fernet.generate_key().decode("utf-8"),
            token_store_path=token_path,
        )

    def _seed_token(self, settings: Settings) -> EncryptedTokenStore:
        store = EncryptedTokenStore(Path(settings.token_store_path), settings.token_encryption_key)
        store.save_token(
            "919336268171",
            StoredOAuthToken(
                access_token="live_cal_tok",
                refresh_token="ref_tok",
                expires_at=time.time() + 3600,
            ),
        )
        return store

    def test_check_availability_detects_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = self._make_settings(str(Path(tmpdir) / "tokens.enc.json"))
            store = self._seed_token(settings)

            def cal_handler(request: httpx.Request) -> httpx.Response:
                self.assertIn("/calendars/primary/events", str(request.url))
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "id": "evt_1",
                                "summary": "DSP Lab Review",
                                "start": {"dateTime": "2026-12-09T16:00:00+05:30"},
                                "end": {"dateTime": "2026-12-09T17:00:00+05:30"},
                            }
                        ]
                    },
                )

            async def run():
                http = httpx.AsyncClient(transport=httpx.MockTransport(cal_handler))
                auth = GoogleOAuthManager(settings, token_store=store, http_client=http)
                cal = CalendarClient(auth, http_client=http)
                avail = await cal.check_availability(
                    "919336268171",
                    "2026-12-09T16:00:00+05:30",
                    "2026-12-09T16:30:00+05:30",
                )
                await http.aclose()
                return avail

            avail = asyncio.run(run())
            self.assertFalse(avail["available"])
            self.assertEqual(avail["conflict_count"], 1)
            self.assertEqual(avail["conflicts"][0]["summary"], "DSP Lab Review")

    def test_create_event_requires_explicit_yes_approval(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = self._make_settings(str(Path(tmpdir) / "tokens.enc.json"))
            store = self._seed_token(settings)
            created_events: List[Dict[str, Any]] = []

            def cal_handler(request: httpx.Request) -> httpx.Response:
                if request.method == "POST" and "/calendars/primary/events" in str(request.url):
                    body = json.loads(request.content.decode("utf-8"))
                    created_events.append(body)
                    return httpx.Response(
                        200,
                        json={
                            "id": "evt_created_42",
                            "summary": body["summary"],
                            "start": body["start"],
                            "end": body["end"],
                            "htmlLink": "https://calendar.google.com/event?eid=42",
                        },
                    )
                return httpx.Response(404)

            def llm_handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(
                    200,
                    json={
                        "model": "gemini-2.5-flash",
                        "choices": [
                            {
                                "finish_reason": "tool_calls",
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": "call_cal_1",
                                            "type": "function",
                                            "function": {
                                                "name": "calendar_create_event",
                                                "arguments": json.dumps(
                                                    {
                                                        "summary": "Meeting with Aman",
                                                        "start_iso": "2026-12-09T16:00:00+05:30",
                                                        "end_iso": "2026-12-09T16:30:00+05:30",
                                                        "attendees": ["aman@example.com"],
                                                    }
                                                ),
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                )

            async def run():
                cal_http = httpx.AsyncClient(transport=httpx.MockTransport(cal_handler))
                llm_http = httpx.AsyncClient(transport=httpx.MockTransport(llm_handler))
                auth = GoogleOAuthManager(settings, token_store=store, http_client=cal_http)
                cal = CalendarClient(auth, http_client=cal_http)

                registry = build_default_tool_registry()
                register_calendar_tools(registry, cal)
                orch = AgentOrchestrator(
                    settings=settings,
                    llm_client=MultiProviderLLMClient(settings, http_client=llm_http),
                    tool_registry=registry,
                    conversation_store=InMemoryConversationStore(),
                    approval_manager=ApprovalManager(),
                )

                preview = await orch.process_message(
                    IncomingMessage(
                        message_id="c1",
                        sender_wa_id="919336268171",
                        timestamp="1",
                        message_type=MessageType.TEXT,
                        text="Schedule a meeting with Aman tomorrow at 4 PM for 30 minutes",
                    )
                )
                before_yes = len(created_events)

                confirmed = await orch.process_message(
                    IncomingMessage(
                        message_id="c2",
                        sender_wa_id="919336268171",
                        timestamp="2",
                        message_type=MessageType.TEXT,
                        text="YES",
                    )
                )
                await cal_http.aclose()
                await llm_http.aclose()
                return preview, before_yes, confirmed

            preview, before_yes, confirmed = asyncio.run(run())
            self.assertEqual(before_yes, 0)
            self.assertIn("Meeting with Aman", preview)
            self.assertIn("aman@example.com", preview)
            self.assertEqual(len(created_events), 1)
            self.assertIn("Calendar event scheduled!", confirmed)


if __name__ == "__main__":
    unittest.main()
