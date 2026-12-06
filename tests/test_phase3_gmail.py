"""Tests for Phase 3: Encrypted Google OAuth, Gmail API client, and Approval Engine."""

from __future__ import annotations

import asyncio
import base64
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
from app.integrations.gmail_client import GmailClient
from app.integrations.gmail_tools import register_gmail_tools
from app.integrations.google_auth import (
    EncryptedTokenStore,
    GoogleOAuthManager,
    StoredOAuthToken,
)
from app.schemas.whatsapp import IncomingMessage, MessageType


class TestPhase3GmailAndApprovals(unittest.TestCase):
    def _make_settings(self, token_path: str) -> Settings:
        return Settings(
            app_name="SAHII",
            app_env="test",
            default_timezone="Asia/Kolkata",
            whatsapp_allowed_numbers=["919336268171"],
            llm_provider_order=["groq"],
            groq_api_key="groq_test_key",
            groq_model="openai/gpt-oss-120b",
            google_client_id="google_client_id_test",
            google_client_secret="google_client_secret_test",
            google_redirect_uri="http://localhost:8000/auth/google/callback",
            token_encryption_key=Fernet.generate_key().decode("utf-8"),
            token_store_path=token_path,
        )

    def test_encrypted_token_store_and_auto_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = Path(tmpdir) / "tokens.enc.json"
            settings = self._make_settings(str(store_path))
            store = EncryptedTokenStore(store_path, settings.token_encryption_key)

            # Save an already-expired token with a refresh token
            store.save_token(
                "919336268171",
                StoredOAuthToken(
                    access_token="expired_access_tok",
                    refresh_token="valid_refresh_tok",
                    expires_at=time.time() - 10,
                ),
            )

            # Confirm plaintext token is NOT visible on disk
            disk_text = store_path.read_text(encoding="utf-8")
            self.assertNotIn("expired_access_tok", disk_text)
            self.assertNotIn("valid_refresh_tok", disk_text)

            def token_handler(request: httpx.Request) -> httpx.Response:
                self.assertIn("oauth2.googleapis.com/token", str(request.url))
                return httpx.Response(
                    200,
                    json={"access_token": "brand_new_access_tok", "expires_in": 3600},
                )

            async def run() -> str:
                http = httpx.AsyncClient(transport=httpx.MockTransport(token_handler))
                auth = GoogleOAuthManager(settings, token_store=store, http_client=http)
                tok = await auth.get_valid_access_token("919336268171")
                await http.aclose()
                return tok

            fresh_token = asyncio.run(run())
            self.assertEqual(fresh_token, "brand_new_access_tok")

    def test_gmail_search_and_read_decodes_base64_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = Path(tmpdir) / "tokens.enc.json"
            settings = self._make_settings(str(store_path))
            store = EncryptedTokenStore(store_path, settings.token_encryption_key)
            store.save_token(
                "919336268171",
                StoredOAuthToken(
                    access_token="live_access_tok",
                    refresh_token="ref_tok",
                    expires_at=time.time() + 3600,
                ),
            )

            encoded_body = base64.urlsafe_b64encode(
                b"Hi Ishan, please submit your report by Friday."
            ).decode("utf-8")

            def gmail_handler(request: httpx.Request) -> httpx.Response:
                url = str(request.url)
                if url.endswith("/messages?maxResults=5&q=is%3Aunread"):
                    return httpx.Response(200, json={"messages": [{"id": "msg_101"}]})
                if "/messages/msg_101" in url and "format=metadata" in url:
                    return httpx.Response(
                        200,
                        json={
                            "id": "msg_101",
                            "threadId": "thr_101",
                            "snippet": "Hi Ishan, please submit...",
                            "labelIds": ["INBOX", "UNREAD"],
                            "payload": {
                                "headers": [
                                    {"name": "From", "value": "prof@iiitk.ac.in"},
                                    {"name": "Subject", "value": "Report Deadline"},
                                    {"name": "Date", "value": "Sat, 05 Dec 2026 10:00:00 +0530"},
                                ]
                            },
                        },
                    )
                if "/messages/msg_101" in url and "format=full" in url:
                    return httpx.Response(
                        200,
                        json={
                            "id": "msg_101",
                            "threadId": "thr_101",
                            "payload": {
                                "mimeType": "text/plain",
                                "headers": [
                                    {"name": "From", "value": "prof@iiitk.ac.in"},
                                    {"name": "Subject", "value": "Report Deadline"},
                                ],
                                "body": {"data": encoded_body},
                            },
                        },
                    )
                return httpx.Response(404)

            async def run():
                http = httpx.AsyncClient(transport=httpx.MockTransport(gmail_handler))
                auth = GoogleOAuthManager(settings, token_store=store, http_client=http)
                gmail = GmailClient(auth, http_client=http)
                found = await gmail.search_emails("919336268171", query="is:unread", max_results=5)
                full = await gmail.read_email("919336268171", "msg_101")
                await http.aclose()
                return found, full

            found, full = asyncio.run(run())
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["subject"], "Report Deadline")
            self.assertIn("submit your report by Friday", full["body"])

    def test_send_email_requires_explicit_yes_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = Path(tmpdir) / "tokens.enc.json"
            settings = self._make_settings(str(store_path))
            store = EncryptedTokenStore(store_path, settings.token_encryption_key)
            store.save_token(
                "919336268171",
                StoredOAuthToken(
                    access_token="live_access_tok",
                    refresh_token="ref_tok",
                    expires_at=time.time() + 3600,
                ),
            )

            sent_requests: List[Dict[str, Any]] = []

            def gmail_handler(request: httpx.Request) -> httpx.Response:
                if request.method == "POST" and "/messages/send" in str(request.url):
                    sent_requests.append(json.loads(request.content.decode("utf-8")))
                    return httpx.Response(
                        200, json={"id": "gmail_sent_777", "threadId": "thr_777"}
                    )
                return httpx.Response(404)

            def llm_handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(
                    200,
                    json={
                        "model": "openai/gpt-oss-120b",
                        "choices": [
                            {
                                "finish_reason": "tool_calls",
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": "call_send_1",
                                            "type": "function",
                                            "function": {
                                                "name": "gmail_send_email",
                                                "arguments": json.dumps(
                                                    {
                                                        "to": "xyz@qbc.com",
                                                        "subject": "Project Update",
                                                        "body": "Hi,\n\nThe project will be completed by Friday.\n\nBest regards,\nIshan",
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
                gmail_http = httpx.AsyncClient(transport=httpx.MockTransport(gmail_handler))
                llm_http = httpx.AsyncClient(transport=httpx.MockTransport(llm_handler))

                auth = GoogleOAuthManager(settings, token_store=store, http_client=gmail_http)
                gmail = GmailClient(auth, http_client=gmail_http)
                registry = build_default_tool_registry()
                register_gmail_tools(registry, gmail)

                orch = AgentOrchestrator(
                    settings=settings,
                    llm_client=MultiProviderLLMClient(settings, http_client=llm_http),
                    tool_registry=registry,
                    conversation_store=InMemoryConversationStore(),
                    approval_manager=ApprovalManager(ttl_seconds=900),
                )

                # Step 1: User asks to send email -> MUST NOT send yet, MUST show draft preview
                msg1 = IncomingMessage(
                    message_id="wamid.S1",
                    sender_wa_id="919336268171",
                    timestamp="1733400000",
                    message_type=MessageType.TEXT,
                    text="Send an email to xyz@qbc.com telling them the project will be completed by Friday.",
                )
                draft_reply = await orch.process_message(msg1)
                sent_before_confirm = len(sent_requests)

                # Step 2: User replies YES -> MUST actually send via Gmail API
                msg2 = IncomingMessage(
                    message_id="wamid.S2",
                    sender_wa_id="919336268171",
                    timestamp="1733400010",
                    message_type=MessageType.TEXT,
                    text="YES",
                )
                confirm_reply = await orch.process_message(msg2)

                await gmail_http.aclose()
                await llm_http.aclose()
                return draft_reply, sent_before_confirm, confirm_reply

            draft_reply, sent_before_confirm, confirm_reply = asyncio.run(run())
            self.assertEqual(sent_before_confirm, 0)
            self.assertIn("xyz@qbc.com", draft_reply)
            self.assertIn("Project Update", draft_reply)
            self.assertIn("YES", draft_reply)
            self.assertEqual(len(sent_requests), 1)
            self.assertIn("gmail_sent_777", confirm_reply)


if __name__ == "__main__":
    unittest.main()
