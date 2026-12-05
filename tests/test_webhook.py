"""Integration tests for Phase 1 WhatsApp webhook, security, and deduplication."""

from __future__ import annotations

import hashlib
import hmac
import json
import unittest
from typing import Any, Dict, List

import httpx
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.services.dedup_store import InMemoryDedupStore
from app.services.whatsapp_client import WhatsAppClient


def _sign_payload(body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _sample_text_webhook(
    wamid: str = "wamid.HBgMOTE5ODc2NTQzMjEwFQIAERgSMQ==",
    sender: str = "919876543210",
    text: str = "Check my emails",
) -> Dict[str, Any]:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "123456789",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "contacts": [
                                {"profile": {"name": "Ishan"}, "wa_id": sender}
                            ],
                            "messages": [
                                {
                                    "from": sender,
                                    "id": wamid,
                                    "timestamp": "1733400000",
                                    "type": "text",
                                    "text": {"body": text},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


def _sample_audio_webhook(
    wamid: str = "wamid.AUDIO_001",
    sender: str = "919876543210",
) -> Dict[str, Any]:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "123456789",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "messages": [
                                {
                                    "from": sender,
                                    "id": wamid,
                                    "timestamp": "1733400005",
                                    "type": "audio",
                                    "audio": {
                                        "id": "media_voice_123",
                                        "mime_type": "audio/ogg; codecs=opus",
                                        "voice": True,
                                    },
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


class TestWhatsAppWebhook(unittest.TestCase):
    def setUp(self) -> None:
        self.recorded_requests: List[Dict[str, Any]] = []

        def mock_handler(request: httpx.Request) -> httpx.Response:
            self.recorded_requests.append(
                {
                    "method": request.method,
                    "url": str(request.url),
                    "body": json.loads(request.content.decode("utf-8")),
                }
            )
            return httpx.Response(200, json={"messages": [{"id": "wamid.OUT_1"}]})

        self.settings = Settings(
            app_name="SAHII",
            app_env="test",
            whatsapp_phone_number_id="100200300",
            whatsapp_access_token="test_token",
            whatsapp_verify_token="secret_verify_token",
            whatsapp_app_secret="meta_app_secret",
            whatsapp_verify_signature=True,
            whatsapp_allowed_numbers=["+91 98765-43210"],
        )
        mock_http = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler))
        wa_client = WhatsAppClient(self.settings, http_client=mock_http)
        self.app = create_app(
            settings=self.settings,
            whatsapp_client=wa_client,
            dedup_store=InMemoryDedupStore(),
        )
        self.client = TestClient(self.app)

    def test_health_endpoint(self) -> None:
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["service"], "SAHII")
        self.assertIn("X-Request-ID", resp.headers)

    def test_webhook_verification_success(self) -> None:
        resp = self.client.get(
            "/webhook/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "secret_verify_token",
                "hub.challenge": "99887766",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.text, "99887766")

    def test_webhook_verification_rejects_bad_token(self) -> None:
        resp = self.client.get(
            "/webhook/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "wrong_token",
                "hub.challenge": "99887766",
            },
        )
        self.assertEqual(resp.status_code, 403)

    def test_post_rejects_missing_or_invalid_signature(self) -> None:
        body = json.dumps(_sample_text_webhook()).encode("utf-8")
        resp = self.client.post(
            "/webhook/whatsapp",
            content=body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": "sha256=deadbeef"},
        )
        self.assertEqual(resp.status_code, 401)

    def test_post_processes_authorized_text_and_deduplicates_retry(self) -> None:
        payload = _sample_text_webhook(wamid="wamid.UNIQUE_1", text="Summarize my inbox")
        body = json.dumps(payload).encode("utf-8")
        sig = _sign_payload(body, self.settings.whatsapp_app_secret)

        # First delivery
        resp1 = self.client.post(
            "/webhook/whatsapp",
            content=body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
        )
        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(resp1.json()["accepted"], 1)
        # Background task should have sent mark_as_read + send_text
        self.assertEqual(len(self.recorded_requests), 2)
        self.assertEqual(self.recorded_requests[0]["body"]["status"], "read")
        self.assertIn("Summarize my inbox", self.recorded_requests[1]["body"]["text"]["body"])

        # Duplicate retry with identical wamid
        resp2 = self.client.post(
            "/webhook/whatsapp",
            content=body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
        )
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(resp2.json()["accepted"], 0)
        self.assertEqual(resp2.json()["ignored_duplicate"], 1)
        # No additional outbound API calls
        self.assertEqual(len(self.recorded_requests), 2)

    def test_post_ignores_unauthorized_sender(self) -> None:
        payload = _sample_text_webhook(wamid="wamid.UNAUTH_1", sender="15550009999")
        body = json.dumps(payload).encode("utf-8")
        sig = _sign_payload(body, self.settings.whatsapp_app_secret)

        resp = self.client.post(
            "/webhook/whatsapp",
            content=body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["accepted"], 0)
        self.assertEqual(resp.json()["ignored_unauthorized"], 1)
        self.assertEqual(len(self.recorded_requests), 0)

    def test_post_handles_voice_note_payload(self) -> None:
        payload = _sample_audio_webhook()
        body = json.dumps(payload).encode("utf-8")
        sig = _sign_payload(body, self.settings.whatsapp_app_secret)

        resp = self.client.post(
            "/webhook/whatsapp",
            content=body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["accepted"], 1)
        self.assertIn("media_voice_123", self.recorded_requests[1]["body"]["text"]["body"])


if __name__ == "__main__":
    unittest.main()
