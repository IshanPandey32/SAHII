"""Interactive local terminal chat for testing SAHII (Phases 1–7)."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from app.agent.conversation_store import SQLiteConversationStore
from app.agent.llm_client import MultiProviderLLMClient
from app.agent.orchestrator import AgentOrchestrator
from app.agent.tool_registry import build_default_tool_registry
from app.approvals.manager import ApprovalManager
from app.core.config import Settings
from app.integrations.calendar_client import CalendarClient
from app.integrations.calendar_tools import register_calendar_tools
from app.integrations.contacts_client import ContactsClient
from app.integrations.contacts_tools import register_contacts_tools
from app.integrations.drive_client import DriveClient
from app.integrations.drive_tools import register_drive_tools
from app.integrations.gmail_client import GmailClient
from app.integrations.gmail_tools import register_gmail_tools
from app.integrations.google_auth import GoogleOAuthManager
from app.integrations.local_files import register_local_file_tools
from app.memory.store import PersonalMemoryStore
from app.memory.tools import register_memory_tools
from app.schemas.whatsapp import IncomingMessage, MessageType


async def main() -> None:
    settings = Settings.from_env(".env")
    llm = MultiProviderLLMClient(settings)
    if not llm.configured_providers:
        print("No LLM API key found in .env. Add GEMINI_API_KEY or GROQ_API_KEY first.")
        return

    user_id = settings.primary_user_id
    db_path = Path(settings.memory_db_path)
    memory_store = PersonalMemoryStore(db_path)
    conv_store = SQLiteConversationStore(db_path, max_messages=settings.conversation_history_limit)

    google_auth = GoogleOAuthManager(settings)
    gmail_client = GmailClient(google_auth)
    drive_client = DriveClient(google_auth)
    contacts_client = ContactsClient(google_auth)
    calendar_client = CalendarClient(google_auth)

    registry = build_default_tool_registry()
    register_gmail_tools(registry, gmail_client)
    register_drive_tools(registry, drive_client)
    register_contacts_tools(registry, contacts_client)
    register_calendar_tools(registry, calendar_client)
    register_memory_tools(registry, memory_store)
    register_local_file_tools(registry, settings.local_files_root)

    orch = AgentOrchestrator(
        settings=settings,
        llm_client=llm,
        tool_registry=registry,
        conversation_store=conv_store,
        approval_manager=ApprovalManager(ttl_seconds=settings.approval_ttl_seconds),
        memory_store=memory_store,
    )

    print(f"SAHII local chat ready (Phase 7)! User ID: {user_id}")
    print(f"Active LLM providers: {llm.configured_providers}")
    print("Commands: /briefing, /memories, /reset, exit\n")

    try:
        while True:
            user_input = input("You: ").strip()
            if not user_input:
                continue
            if user_input.lower() in {"exit", "quit"}:
                break

            msg = IncomingMessage(
                message_id=f"local.{int(time.time() * 1000)}",
                sender_wa_id=user_id,
                sender_name="You",
                timestamp=str(int(time.time())),
                message_type=MessageType.TEXT,
                text=user_input,
            )
            reply = await orch.process_message(msg)
            print(f"\nSAHII: {reply}\n")
    finally:
        await gmail_client.close()
        await drive_client.close()
        await contacts_client.close()
        await calendar_client.close()
        await google_auth.close()
        await llm.close()


if __name__ == "__main__":
    asyncio.run(main())
