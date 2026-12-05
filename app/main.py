"""FastAPI application entrypoint for SAHII (Phases 1–8)."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from app import __version__
from app.agent.conversation_store import ConversationStore, InMemoryConversationStore
from app.agent.llm_client import MultiProviderLLMClient
from app.agent.orchestrator import AgentOrchestrator
from app.agent.tool_registry import ToolRegistry, build_default_tool_registry
from app.api.routes_admin import router as admin_router
from app.api.routes_auth import router as auth_router
from app.api.routes_health import router as health_router
from app.api.routes_telegram import router as telegram_router
from app.api.routes_whatsapp import router as whatsapp_router
from app.approvals.manager import ApprovalManager
from app.core.audit import AuditLogStore
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, request_id_ctx
from app.core.rate_limit import SlidingWindowRateLimiter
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
from app.services.dedup_store import DedupStore, build_dedup_store
from app.services.message_router import MessageRouter
from app.services.telegram_bot import TelegramBotBridge
from app.services.transcription import SpeechToTextClient
from app.services.whatsapp_client import WhatsAppClient

logger = logging.getLogger(__name__)


def create_app(
    settings: Optional[Settings] = None,
    whatsapp_client: Optional[WhatsAppClient] = None,
    dedup_store: Optional[DedupStore] = None,
    llm_client: Optional[MultiProviderLLMClient] = None,
    tool_registry: Optional[ToolRegistry] = None,
    conversation_store: Optional[ConversationStore] = None,
    google_auth: Optional[GoogleOAuthManager] = None,
    gmail_client: Optional[GmailClient] = None,
    drive_client: Optional[DriveClient] = None,
    contacts_client: Optional[ContactsClient] = None,
    calendar_client: Optional[CalendarClient] = None,
    stt_client: Optional[SpeechToTextClient] = None,
    memory_store: Optional[PersonalMemoryStore] = None,
    audit_log: Optional[AuditLogStore] = None,
    telegram_bot: Optional[TelegramBotBridge] = None,
    approval_manager: Optional[ApprovalManager] = None,
) -> FastAPI:
    """Application factory supporting dependency injection for tests."""
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    wa_client = whatsapp_client or WhatsAppClient(cfg)
    dedup = dedup_store or build_dedup_store(cfg.redis_url)
    llm = llm_client or MultiProviderLLMClient(cfg)
    g_auth = google_auth or GoogleOAuthManager(cfg)
    gmail = gmail_client or GmailClient(g_auth)
    drive = drive_client or DriveClient(g_auth)
    contacts = contacts_client or ContactsClient(g_auth)
    calendar = calendar_client or CalendarClient(g_auth)
    stt = stt_client or SpeechToTextClient(cfg)
    memory = memory_store or PersonalMemoryStore(Path(cfg.memory_db_path))
    audit = audit_log or AuditLogStore(Path(cfg.memory_db_path))

    tools = tool_registry or build_default_tool_registry()
    if tool_registry is None:
        register_gmail_tools(tools, gmail)
        register_drive_tools(tools, drive)
        register_contacts_tools(tools, contacts)
        register_calendar_tools(tools, calendar)
        register_memory_tools(tools, memory)
        register_local_file_tools(tools, cfg.local_files_root)

    conversations = conversation_store or InMemoryConversationStore(
        max_messages=cfg.conversation_history_limit
    )
    approvals = approval_manager or ApprovalManager(ttl_seconds=cfg.approval_ttl_seconds)

    orchestrator = (
        AgentOrchestrator(
            settings=cfg,
            llm_client=llm,
            tool_registry=tools,
            conversation_store=conversations,
            approval_manager=approvals,
            memory_store=memory,
            audit_log=audit,
        )
        if llm.configured_providers
        else None
    )
    msg_router = MessageRouter(wa_client, orchestrator=orchestrator, stt_client=stt)
    tg_bot = telegram_bot or (
        TelegramBotBridge(settings=cfg, orchestrator=orchestrator, stt_client=stt)
        if (cfg.telegram_bot_token and orchestrator is not None)
        else None
    )
    rate_limiter = SlidingWindowRateLimiter(max_requests_per_minute=cfg.rate_limit_per_minute)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        await wa_client.close()
        if tg_bot is not None:
            await tg_bot.close()
        await llm.close()
        await stt.close()
        await gmail.close()
        await drive.close()
        await contacts.close()
        await calendar.close()
        await g_auth.close()
        await dedup.close()
        logger.info("SAHII shutdown complete")

    app = FastAPI(
        title=f"{cfg.app_name} — Personal AI Assistant",
        version=__version__,
        lifespan=lifespan,
    )

    app.state.settings = cfg
    app.state.whatsapp_client = wa_client
    app.state.telegram_bot = tg_bot
    app.state.dedup_store = dedup
    app.state.llm_client = llm
    app.state.stt_client = stt
    app.state.memory_store = memory
    app.state.audit_log = audit
    app.state.google_auth = g_auth
    app.state.gmail_client = gmail
    app.state.drive_client = drive
    app.state.contacts_client = contacts
    app.state.calendar_client = calendar
    app.state.tool_registry = tools
    app.state.conversation_store = conversations
    app.state.approval_manager = approvals
    app.state.orchestrator = orchestrator
    app.state.message_router = msg_router
    app.state.rate_limiter = rate_limiter

    @app.middleware("http")
    async def request_id_and_rate_limit(request: Request, call_next):
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = request_id_ctx.set(req_id)
        try:
            client_ip = request.client.host if request.client else "unknown"
            if request.url.path != "/health" and not rate_limiter.allow(client_ip):
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    content={"detail": "Rate limit exceeded. Please try again shortly."},
                    headers={"X-Request-ID": req_id},
                )
            response = await call_next(request)
            response.headers["X-Request-ID"] = req_id
            return response
        finally:
            request_id_ctx.reset(token)

    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(whatsapp_router)
    app.include_router(telegram_router)
    return app


app = create_app()
