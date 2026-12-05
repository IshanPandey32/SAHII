"""Unit tests for the async WhatsApp Cloud API client."""

from __future__ import annotations

import asyncio
import json
import unittest

import httpx

from app.core.config import Settings
from app.core.exceptions import ConfigurationError, WhatsAppAPIError
from app.services.whatsapp_client import WhatsAppClient


class TestWhatsAppClient(unittest.TestCase):
    def _make_settings(self, token: str = "tok_123", phone_id: str = "999111") -> Settings:
        return Settings(
            whatsapp_api_version="v21.0",
            whatsapp_phone_number_id=phone_id,
            whatsapp_access_token=token,
        )

    def test_send_text_formats_meta_payload(self) -> None:
        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["auth"] = request.headers.get("Authorization")
            captured["json"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={"messages": [{"id": "wamid.SENT"}]})

        async def run() -> None:
            http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            client = WhatsAppClient(self._make_settings(), http_client=http)
            result = await client.send_text("919876543210", "Hello SAHII", reply_to_message_id="wamid.IN")
            self.assertEqual(result["messages"][0]["id"], "wamid.SENT")
            await http.aclose()

        asyncio.run(run())
        self.assertEqual(captured["url"], "https://graph.facebook.com/v21.0/999111/messages")
        self.assertEqual(captured["auth"], "Bearer tok_123")
        self.assertEqual(captured["json"]["context"]["message_id"], "wamid.IN")

    def test_download_media_fetches_url_then_bytes(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/media_42"):
                return httpx.Response(200, json={"url": "https://cdn.example.test/file.ogg"})
            if str(request.url) == "https://cdn.example.test/file.ogg":
                return httpx.Response(200, content=b"OGG_AUDIO_BYTES")
            return httpx.Response(404)

        async def run() -> bytes:
            http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            client = WhatsAppClient(self._make_settings(), http_client=http)
            data = await client.download_media("media_42")
            await http.aclose()
            return data

        self.assertEqual(asyncio.run(run()), b"OGG_AUDIO_BYTES")

    def test_missing_credentials_raises_configuration_error(self) -> None:
        async def run() -> None:
            client = WhatsAppClient(self._make_settings(token=""))
            try:
                await client.send_text("919876543210", "Hi")
            finally:
                await client.close()

        with self.assertRaises(ConfigurationError):
            asyncio.run(run())

    def test_api_400_raises_whatsapp_api_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={"error": {"message": "Invalid recipient"}})

        async def run() -> None:
            http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            client = WhatsAppClient(self._make_settings(), http_client=http)
            try:
                await client.send_text("bad", "Hi")
            finally:
                await http.aclose()

        with self.assertRaises(WhatsAppAPIError) as ctx:
            asyncio.run(run())
        self.assertEqual(ctx.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()
