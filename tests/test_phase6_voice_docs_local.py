"""Tests for Phase 6: Whisper voice transcription, PDF/TXT extraction, and sandboxed local files."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

import httpx

from app.agent.conversation_store import InMemoryConversationStore
from app.agent.llm_client import MultiProviderLLMClient
from app.agent.orchestrator import AgentOrchestrator
from app.agent.tool_registry import build_default_tool_registry
from app.core.config import Settings
from app.integrations.local_files import LocalFileSecurityError, SandboxedFileManager
from app.services.document_processor import extract_text_from_bytes
from app.services.telegram_bot import TelegramBotBridge
from app.services.transcription import SpeechToTextClient


class TestPhase6VoiceDocsLocal(unittest.TestCase):
    def _make_settings(self) -> Settings:
        return Settings(
            app_name="SAHII",
            app_env="test",
            default_timezone="Asia/Kolkata",
            whatsapp_allowed_numbers=["919336268171"],
            telegram_bot_token="123456:TEST_BOT_TOKEN",
            telegram_allowed_user_ids=["1194872351"],
            llm_provider_order=["gemini"],
            gemini_api_key="gemini_test_key",
            groq_api_key="groq_free_key",
            stt_model="whisper-large-v3-turbo",
        )

    def test_telegram_voice_note_transcribes_and_routes_to_llm(self) -> None:
        settings = self._make_settings()
        tg_sent: List[Dict[str, Any]] = []
        llm_prompts: List[str] = []

        def tg_handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "/getFile" in url:
                return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/v1.oga"}})
            if "/file/bot" in url:
                return httpx.Response(200, content=b"FAKE_OGG_OPUS_BYTES")
            if url.endswith("/sendMessage"):
                tg_sent.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "result": {}})

        def stt_handler(request: httpx.Request) -> httpx.Response:
            self.assertIn("/audio/transcriptions", str(request.url))
            return httpx.Response(200, json={"text": "Remind me to submit DSP assignment tomorrow"})

        def llm_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            llm_prompts.append(body["messages"][-1]["content"])
            return httpx.Response(
                200,
                json={
                    "model": "gemini-2.5-flash",
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "Got it—I can schedule that DSP reminder for tomorrow!",
                            },
                        }
                    ],
                },
            )

        async def run():
            tg_http = httpx.AsyncClient(transport=httpx.MockTransport(tg_handler))
            stt_http = httpx.AsyncClient(transport=httpx.MockTransport(stt_handler))
            llm_http = httpx.AsyncClient(transport=httpx.MockTransport(llm_handler))

            stt = SpeechToTextClient(settings, http_client=stt_http)
            orch = AgentOrchestrator(
                settings=settings,
                llm_client=MultiProviderLLMClient(settings, http_client=llm_http),
                tool_registry=build_default_tool_registry(),
                conversation_store=InMemoryConversationStore(),
            )
            bot = TelegramBotBridge(
                settings=settings, orchestrator=orch, stt_client=stt, http_client=tg_http
            )
            handled = await bot.handle_update(
                {
                    "update_id": 100,
                    "message": {
                        "message_id": 50,
                        "date": 1733600000,
                        "chat": {"id": 1194872351},
                        "from": {"id": 1194872351, "first_name": "Ishan"},
                        "voice": {"file_id": "voice_abc", "mime_type": "audio/ogg"},
                    },
                }
            )
            await tg_http.aclose()
            await stt_http.aclose()
            await llm_http.aclose()
            return handled

        handled = asyncio.run(run())
        self.assertTrue(handled)
        self.assertEqual(llm_prompts[0], "Remind me to submit DSP assignment tomorrow")
        self.assertIn("Heard:", tg_sent[0]["text"])
        self.assertIn("DSP reminder", tg_sent[1]["text"])

    def test_document_extraction_and_sandboxed_local_files_block_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "SAHII_Files"
            fm = SandboxedFileManager(root)

            note_file = root / "notes" / "dsp.txt"
            note_file.parent.mkdir(parents=True, exist_ok=True)
            note_file.write_text("Nyquist sampling theorem: fs >= 2 * fmax", encoding="utf-8")

            found = fm.search_files("dsp")
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["path"], "notes/dsp.txt")

            read_res = fm.read_file("notes/dsp.txt")
            self.assertIn("Nyquist sampling theorem", read_res["content"])

            # Path traversal outside root MUST be blocked
            with self.assertRaises(LocalFileSecurityError):
                fm.resolve_safe("../../Windows/System32/cmd.exe")

            # Plain bytes extraction works cleanly
            extracted = extract_text_from_bytes(b"Hello SAHII PDF/TXT", filename="sample.txt")
            self.assertEqual(extracted, "Hello SAHII PDF/TXT")


if __name__ == "__main__":
    unittest.main()
