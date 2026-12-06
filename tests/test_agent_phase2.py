"""Unit and integration tests for Phase 2: Multi-provider failover, tool calling, and memory."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import unittest
from typing import Any, Dict, List

import httpx
from fastapi.testclient import TestClient

from app.agent.conversation_store import InMemoryConversationStore
from app.agent.llm_client import MultiProviderLLMClient
from app.agent.orchestrator import AgentOrchestrator
from app.agent.tool_registry import build_default_tool_registry
from app.core.config import Settings
from app.main import create_app
from app.schemas.whatsapp import IncomingMessage, MessageType
from app.services.dedup_store import InMemoryDedupStore
from app.services.whatsapp_client import WhatsAppClient


def _sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class TestPhase2Agent(unittest.TestCase):
    def _make_settings(self) -> Settings:
        return Settings(
            app_name="SAHII",
            app_env="test",
            default_timezone="Asia/Kolkata",
            whatsapp_phone_number_id="100200",
            whatsapp_access_token="wa_tok",
            whatsapp_verify_token="verify_tok",
            whatsapp_app_secret="meta_secret",
            whatsapp_verify_signature=True,
            whatsapp_allowed_numbers=["919876543210"],
            llm_provider_order=["groq", "gemini", "openrouter"],
            groq_api_key="groq_free_key",
            gemini_api_key="gemini_free_key",
            openrouter_api_key="or_free_key",
        )

    def test_automatic_failover_from_groq_429_to_gemini(self) -> None:
        called_urls: List[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            called_urls.append(str(request.url))
            if "api.groq.com" in str(request.url):
                return httpx.Response(429, json={"error": {"message": "Rate limit exceeded"}})
            if "generativelanguage.googleapis.com" in str(request.url):
                return httpx.Response(
                    200,
                    json={
                        "model": "gemini-2.5-flash",
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {
                                    "role": "assistant",
                                    "content": "Answered via Gemini free fallback!",
                                },
                            }
                        ],
                    },
                )
            return httpx.Response(500)

        async def run():
            http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            client = MultiProviderLLMClient(self._make_settings(), http_client=http)
            resp = await client.chat([{"role": "user", "content": "Hello"}])
            await http.aclose()
            return resp

        result = asyncio.run(run())
        self.assertEqual(result.provider, "gemini")
        self.assertEqual(result.content, "Answered via Gemini free fallback!")
        self.assertEqual(len(called_urls), 2)
        self.assertIn("api.groq.com", called_urls[0])
        self.assertIn("generativelanguage.googleapis.com", called_urls[1])

    def test_orchestrator_executes_tool_call_and_remembers_context(self) -> None:
        call_count = {"n": 0}
        seen_message_batches: List[List[Dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen_message_batches.append(body["messages"])
            call_count["n"] += 1

            # Turn 1, Step 1: LLM asks to call get_current_datetime
            if call_count["n"] == 1:
                return httpx.Response(
                    200,
                    json={
                        "model": "llama-3.3-70b-versatile",
                        "choices": [
                            {
                                "finish_reason": "tool_calls",
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": "call_dt_1",
                                            "type": "function",
                                            "function": {
                                                "name": "get_current_datetime",
                                                "arguments": json.dumps(
                                                    {"timezone_name": "Asia/Kolkata"}
                                                ),
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                )

            # Turn 1, Step 2: LLM receives real tool output and replies
            if call_count["n"] == 2:
                tool_msgs = [m for m in body["messages"] if m["role"] == "tool"]
                self.assertEqual(len(tool_msgs), 1)
                tool_payload = json.loads(tool_msgs[0]["content"])
                self.assertTrue(tool_payload["success"])
                self.assertEqual(tool_payload["data"]["timezone"], "Asia/Kolkata")
                return httpx.Response(
                    200,
                    json={
                        "model": "llama-3.3-70b-versatile",
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {
                                    "role": "assistant",
                                    "content": f"Today is {tool_payload['data']['weekday']} ({tool_payload['data']['date']}).",
                                },
                            }
                        ],
                    },
                )

            # Turn 2: Follow-up should see Turn 1 in history
            return httpx.Response(
                200,
                json={
                    "model": "llama-3.3-70b-versatile",
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "Got it, continuing from our previous message.",
                            },
                        }
                    ],
                },
            )

        async def run():
            http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            settings = self._make_settings()
            llm = MultiProviderLLMClient(settings, http_client=http)
            store = InMemoryConversationStore(max_messages=10)
            orch = AgentOrchestrator(
                settings=settings,
                llm_client=llm,
                tool_registry=build_default_tool_registry(),
                conversation_store=store,
            )

            msg1 = IncomingMessage(
                message_id="wamid.1",
                sender_wa_id="919876543210",
                timestamp="1733400000",
                message_type=MessageType.TEXT,
                text="What day is it today?",
            )
            reply1 = await orch.process_message(msg1)

            msg2 = IncomingMessage(
                message_id="wamid.2",
                sender_wa_id="919876543210",
                timestamp="1733400010",
                message_type=MessageType.TEXT,
                text="Thanks, remember that.",
            )
            reply2 = await orch.process_message(msg2)

            reset_msg = IncomingMessage(
                message_id="wamid.3",
                sender_wa_id="919876543210",
                timestamp="1733400020",
                message_type=MessageType.TEXT,
                text="/reset",
            )
            reset_reply = await orch.process_message(reset_msg)
            history_after_reset = await store.get_history("919876543210")

            await http.aclose()
            return reply1, reply2, reset_reply, history_after_reset

        reply1, reply2, reset_reply, history_after_reset = asyncio.run(run())
        self.assertIn("Today is", reply1)
        self.assertIn("continuing", reply2)
        self.assertIn("cleared", reset_reply.lower())
        self.assertEqual(history_after_reset, [])
        # Turn 2 received system + Turn 1 user + Turn 1 assistant + Turn 2 user = 4 messages
        self.assertEqual(len(seen_message_batches[2]), 4)

    def test_end_to_end_webhook_to_llm_to_whatsapp(self) -> None:
        wa_outbound: List[Dict[str, Any]] = []

        def wa_handler(request: httpx.Request) -> httpx.Response:
            wa_outbound.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"messages": [{"id": "wamid.REPLY"}]})

        def llm_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "model": "llama-3.3-70b-versatile",
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "Here is a polite email draft requesting an extension.",
                            },
                        }
                    ],
                },
            )

        settings = self._make_settings()
        wa_client = WhatsAppClient(
            settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(wa_handler))
        )
        llm_client = MultiProviderLLMClient(
            settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(llm_handler))
        )
        app = create_app(
            settings=settings,
            whatsapp_client=wa_client,
            dedup_store=InMemoryDedupStore(),
            llm_client=llm_client,
        )
        client = TestClient(app)

        payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "id": "1",
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "messaging_product": "whatsapp",
                                "messages": [
                                    {
                                        "from": "919876543210",
                                        "id": "wamid.E2E_1",
                                        "timestamp": "1733400100",
                                        "type": "text",
                                        "text": {
                                            "body": "Write a formal email requesting an assignment extension"
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                }
            ],
        }
        body = json.dumps(payload).encode("utf-8")
        resp = client.post(
            "/webhook/whatsapp",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": _sign(body, settings.whatsapp_app_secret),
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["accepted"], 1)
        self.assertEqual(len(wa_outbound), 2)
        self.assertIn("polite email draft", wa_outbound[1]["text"]["body"])


if __name__ == "__main__":
    unittest.main()
