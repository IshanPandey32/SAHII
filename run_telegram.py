"""Run SAHII on Telegram (Full Phases 1–8: Workspace + Voice + PDFs + Memory + Briefings + Audit)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.agent.conversation_store import SQLiteConversationStore
from app.agent.llm_client import MultiProviderLLMClient
from app.agent.orchestrator import AgentOrchestrator
from app.agent.tool_registry import build_default_tool_registry
from app.approvals.manager import ApprovalManager
from app.core.audit import AuditLogStore
from app.core.config import Settings
from app.core.logging import configure_logging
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
from app.services.telegram_bot import TelegramBotBridge
from app.services.transcription import SpeechToTextClient
from app.workers.scheduler import DailyBriefingScheduler


async def main() -> None:
    settings = Settings.from_env(".env")
    configure_logging(settings.log_level)

    if not settings.telegram_bot_token:
        print("TELEGRAM_BOT_TOKEN is missing in .env. Get one from @BotFather on Telegram first.")
        return

    llm = MultiProviderLLMClient(settings)
    if not llm.configured_providers:
        print("No LLM API key found in .env. Add GEMINI_API_KEY or GROQ_API_KEY first.")
        return

    db_path = Path(settings.memory_db_path)
    memory_store = PersonalMemoryStore(db_path)
    audit_log = AuditLogStore(db_path)
    conversation_store = SQLiteConversationStore(
        db_path, max_messages=settings.conversation_history_limit
    )

    google_auth = GoogleOAuthManager(settings)
    gmail = GmailClient(google_auth)
    drive = DriveClient(google_auth)
    contacts = ContactsClient(google_auth)
    calendar = CalendarClient(google_auth)
    stt = SpeechToTextClient(settings)

    registry = build_default_tool_registry()
    register_gmail_tools(registry, gmail)
    register_drive_tools(registry, drive)
    register_contacts_tools(registry, contacts)
    register_calendar_tools(registry, calendar)
    register_memory_tools(registry, memory_store)
    local_fm = register_local_file_tools(registry, settings.local_files_root)

    orchestrator = AgentOrchestrator(
        settings=settings,
        llm_client=llm,
        tool_registry=registry,
        conversation_store=conversation_store,
        approval_manager=ApprovalManager(ttl_seconds=settings.approval_ttl_seconds),
        memory_store=memory_store,
        audit_log=audit_log,
    )

    bot = TelegramBotBridge(settings=settings, orchestrator=orchestrator, stt_client=stt)
    scheduler = DailyBriefingScheduler(
        settings=settings, orchestrator=orchestrator, telegram_bot=bot
    )

    google_status = (
        "CONNECTED"
        if google_auth.is_connected(settings.primary_user_id)
        else "NOT CONNECTED (run: python connect_google.py)"
    )
    stt_status = f"ENABLED ({settings.stt_model})" if (settings.stt_api_key or settings.groq_api_key) else "DISABLED"
    local_status = f"ENABLED ({local_fm.root})" if local_fm else "DISABLED"
    briefing_status = (
        f"DAILY AT {settings.daily_briefing_time} ({settings.default_timezone})"
        if settings.daily_briefing_time
        else "ON-DEMAND (/briefing)"
    )

    print("SAHII Telegram Bot is LIVE (Phase 8 Complete)!")
    print(f"LLM providers: {llm.configured_providers}")
    print(f"Google Workspace (Gmail/Drive/Contacts/Calendar): {google_status}")
    print(f"Voice Notes (Whisper): {stt_status}")
    print(f"Local Files Sandbox: {local_status}")
    print(f"Memory & Audit DB: {db_path}")
    print(f"Daily Briefing: {briefing_status}")
    print("Commands: /briefing, /memories, /reset (press Ctrl+C to stop)...")

    scheduler_task = asyncio.create_task(scheduler.run_forever())
    try:
        await bot.run_forever()
    finally:
        scheduler_task.cancel()
        await asyncio.gather(scheduler_task, return_exceptions=True)
        await bot.close()
        await stt.close()
        await gmail.close()
        await drive.close()
        await contacts.close()
        await calendar.close()
        await google_auth.close()
        await llm.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nSAHII Telegram Bot stopped.")
