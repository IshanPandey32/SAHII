"""Tests for Phase 4: Google Drive, Google Contacts, and Telegram Bot bridge."""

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
from app.integrations.contacts_client import ContactsClient
from app.integrations.contacts_tools import register_contacts_tools
from app.integrations.drive_client import DriveClient
from app.integrations.drive_tools import register_drive_tools
from app.integrations.google_auth import (
    EncryptedTokenStore,
    GoogleOAuthManager,
    StoredOAuthToken,
)
from app.schemas.whatsapp import IncomingMessage, MessageType
from app.services.telegram_bot import TelegramBotBridge


class TestPhase4DriveContactsTelegram(unittest.TestCase):
    def _make_settings(self, token_path: str) -> Settings:
        return Settings(
            app_name="SAHII",
            app_env="test",
            default_timezone="Asia/Kolkata",
            whatsapp_allowed_numbers=["919336268171"],
            telegram_bot_token="123456:TEST_BOT_TOKEN",
            telegram_allowed_user_ids=["555111222"],
            llm_provider_order=["gemini"],
            gemini_api_key="gemini_test_key",
            google_client_id="gid",
            google_client_secret="gsec",
            token_encryption_key=Fernet.generate_key().decode("utf-8"),
            token_store_path=token_path,
        )

    def _seed_google_token(self, settings: Settings) -> EncryptedTokenStore:
        store = EncryptedTokenStore(Path(settings.token_store_path), settings.token_encryption_key)
        store.save_token(
            "919336268171",
            StoredOAuthToken(
                access_token="live_google_tok",
                refresh_token="ref_tok",
                expires_at=time.time() + 3600,
            ),
        )
        return store

    def test_drive_search_read_and_share_requires_approval(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = self._make_settings(str(Path(tmpdir) / "tokens.enc.json"))
            store = self._seed_google_token(settings)
            share_calls: List[Dict[str, Any]] = []

            def drive_handler(request: httpx.Request) -> httpx.Response:
                url = str(request.url)
                if request.method == "GET" and url.startswith("https://www.googleapis.com/drive/v3/files?"):
                    return httpx.Response(
                        200,
                        json={
                            "files": [
                                {
                                    "id": "file_resume_1",
                                    "name": "Ishan_Resume_2026.gdoc",
                                    "mimeType": "application/vnd.google-apps.document",
                                    "webViewLink": "https://docs.google.com/document/d/file_resume_1",
                                }
                            ]
                        },
                    )
                if request.method == "GET" and "/files/file_resume_1/export" in url:
                    return httpx.Response(200, text="Ishan Pandey - IIITDM Kurnool - ECE")
                if request.method == "GET" and "/files/file_resume_1?" in url:
                    return httpx.Response(
                        200,
                        json={
                            "id": "file_resume_1",
                            "name": "Ishan_Resume_2026.gdoc",
                            "mimeType": "application/vnd.google-apps.document",
                            "webViewLink": "https://docs.google.com/document/d/file_resume_1",
                        },
                    )
                if request.method == "POST" and "/files/file_resume_1/permissions" in url:
                    share_calls.append(json.loads(request.content.decode("utf-8")))
                    return httpx.Response(200, json={"id": "perm_99"})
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
                                            "id": "call_share_1",
                                            "type": "function",
                                            "function": {
                                                "name": "drive_share_file",
                                                "arguments": json.dumps(
                                                    {
                                                        "file_id": "file_resume_1",
                                                        "email": "hr@company.com",
                                                        "role": "reader",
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
                drive_http = httpx.AsyncClient(transport=httpx.MockTransport(drive_handler))
                llm_http = httpx.AsyncClient(transport=httpx.MockTransport(llm_handler))
                auth = GoogleOAuthManager(settings, token_store=store, http_client=drive_http)
                drive = DriveClient(auth, http_client=drive_http)

                files = await drive.search_files("919336268171", query="resume")
                doc = await drive.read_file_text("919336268171", "file_resume_1")

                registry = build_default_tool_registry()
                register_drive_tools(registry, drive)
                orch = AgentOrchestrator(
                    settings=settings,
                    llm_client=MultiProviderLLMClient(settings, http_client=llm_http),
                    tool_registry=registry,
                    conversation_store=InMemoryConversationStore(),
                    approval_manager=ApprovalManager(),
                )

                preview = await orch.process_message(
                    IncomingMessage(
                        message_id="m1",
                        sender_wa_id="919336268171",
                        timestamp="1",
                        message_type=MessageType.TEXT,
                        text="Share my resume with hr@company.com",
                    )
                )
                before_yes = len(share_calls)

                confirmed = await orch.process_message(
                    IncomingMessage(
                        message_id="m2",
                        sender_wa_id="919336268171",
                        timestamp="2",
                        message_type=MessageType.TEXT,
                        text="YES",
                    )
                )
                await drive_http.aclose()
                await llm_http.aclose()
                return files, doc, preview, before_yes, confirmed

            files, doc, preview, before_yes, confirmed = asyncio.run(run())
            self.assertEqual(files[0]["name"], "Ishan_Resume_2026.gdoc")
            self.assertIn("IIITDM Kurnool", doc["content"])
            self.assertEqual(before_yes, 0)
            self.assertIn("hr@company.com", preview)
            self.assertEqual(len(share_calls), 1)
            self.assertIn("shared with hr@company.com", confirmed)

    def test_contacts_search_returns_phone_and_email(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = self._make_settings(str(Path(tmpdir) / "tokens.enc.json"))
            store = self._seed_google_token(settings)

            def people_handler(request: httpx.Request) -> httpx.Response:
                self.assertIn("people:searchContacts", str(request.url))
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "person": {
                                    "resourceName": "people/c123",
                                    "names": [{"displayName": "Rahul Verma"}],
                                    "emailAddresses": [{"value": "rahul@example.com"}],
                                    "phoneNumbers": [{"value": "+91 9876543210"}],
                                }
                            }
                        ]
                    },
                )

            async def run():
                http = httpx.AsyncClient(transport=httpx.MockTransport(people_handler))
                auth = GoogleOAuthManager(settings, token_store=store, http_client=http)
                contacts = ContactsClient(auth, http_client=http)
                found = await contacts.search_contacts("919336268171", "Rahul")
                await http.aclose()
                return found

            found = asyncio.run(run())
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["name"], "Rahul Verma")
            self.assertEqual(found[0]["phones"], ["+91 9876543210"])

    def test_telegram_bridge_enforces_allowlist_and_replies(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = self._make_settings(str(Path(tmpdir) / "tokens.enc.json"))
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
                                    "content": "Hello from SAHII on Telegram!",
                                },
                            }
                        ],
                    },
                )

            async def run():
                tg_http = httpx.AsyncClient(transport=httpx.MockTransport(tg_handler))
                llm_http = httpx.AsyncClient(transport=httpx.MockTransport(llm_handler))
                orch = AgentOrchestrator(
                    settings=settings,
                    llm_client=MultiProviderLLMClient(settings, http_client=llm_http),
                    tool_registry=build_default_tool_registry(),
                    conversation_store=InMemoryConversationStore(),
                )
                bot = TelegramBotBridge(settings=settings, orchestrator=orch, http_client=tg_http)

                # Unauthorized Telegram user -> ignored
                handled_unauth = await bot.handle_update(
                    {
                        "update_id": 1,
                        "message": {
                            "message_id": 10,
                            "date": 1733600000,
                            "chat": {"id": 999999},
                            "from": {"id": 999999, "first_name": "Stranger"},
                            "text": "Hi",
                        },
                    }
                )
                # Authorized owner -> replies
                handled_auth = await bot.handle_update(
                    {
                        "update_id": 2,
                        "message": {
                            "message_id": 11,
                            "date": 1733600005,
                            "chat": {"id": 555111222},
                            "from": {"id": 555111222, "first_name": "Ishan"},
                            "text": "Hey SAHII",
                        },
                    }
                )
                await tg_http.aclose()
                await llm_http.aclose()
                return handled_unauth, handled_auth

            handled_unauth, handled_auth = asyncio.run(run())
            self.assertFalse(handled_unauth)
            self.assertTrue(handled_auth)
            self.assertEqual(len(tg_sent), 1)
            self.assertEqual(tg_sent[0]["text"], "Hello from SAHII on Telegram!")


if __name__ == "__main__":
    unittest.main()
