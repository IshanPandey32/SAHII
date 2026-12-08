"""Automated Daily Morning Briefing scheduler for Telegram."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Callable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.agent.orchestrator import AgentOrchestrator
from app.core.config import Settings
from app.schemas.whatsapp import IncomingMessage, MessageType
from app.services.telegram_bot import TelegramBotBridge

logger = logging.getLogger(__name__)

DAILY_BRIEFING_PROMPT = (
    "Generate my concise Daily Morning Briefing:\n"
    "1. Call get_current_datetime to get today's exact date.\n"
    "2. Check today's Google Calendar events (calendar_list_events).\n"
    "3. Check important unread emails from the last 24 hours (gmail_search_emails with 'is:unread newer_than:1d').\n"
    "4. Summarize today's schedule, important emails, and any upcoming deadlines cleanly in bullet points."
)


class DailyBriefingScheduler:
    """Sends an automated morning briefing on Telegram once per day at DAILY_BRIEFING_TIME."""

    def __init__(
        self,
        settings: Settings,
        orchestrator: AgentOrchestrator,
        telegram_bot: TelegramBotBridge,
        now_provider: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._settings = settings
        self._orchestrator = orchestrator
        self._bot = telegram_bot
        self._now_provider = now_provider
        self._last_sent_date: Optional[str] = None

    def _current_local_time(self) -> datetime:
        if self._now_provider is not None:
            return self._now_provider()
        try:
            tz = ZoneInfo(self._settings.default_timezone)
        except ZoneInfoNotFoundError:
            tz = timezone.utc
        return datetime.now(tz)

    def _target_hhmm(self) -> Optional[str]:
        raw = (self._settings.daily_briefing_time or "").strip()
        if not raw or ":" not in raw:
            return None
        parts = raw.split(":", 1)
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            return f"{int(parts[0]):02d}:{int(parts[1]):02d}"
        return None

    async def send_briefing_now(self, chat_id: int) -> str:
        """Execute the multi-tool morning briefing immediately and send it to Telegram."""
        msg = IncomingMessage(
            message_id=f"briefing.{int(time.time())}",
            sender_wa_id=self._settings.primary_user_id,
            sender_name="Scheduler",
            timestamp=str(int(time.time())),
            message_type=MessageType.TEXT,
            text=DAILY_BRIEFING_PROMPT,
        )
        reply = await self._orchestrator.process_message(msg)
        await self._bot.send_message(chat_id, f"Good morning! Here's your SAHII Daily Briefing:\n\n{reply}")
        return reply

    async def tick_once(self) -> bool:
        """Check whether it's time to send today's briefing. Returns True if sent."""
        target = self._target_hhmm()
        if not target or not self._settings.telegram_allowed_user_ids:
            return False

        now = self._current_local_time()
        today_str = now.strftime("%Y-%m-%d")
        current_hhmm = now.strftime("%H:%M")

        if self._last_sent_date == today_str:
            return False
        if current_hhmm != target:
            return False

        chat_id = int(self._settings.telegram_allowed_user_ids[0])
        self._last_sent_date = today_str
        logger.info("Triggering scheduled daily briefing for chat_id=%s at %s", chat_id, current_hhmm)
        await self.send_briefing_now(chat_id)
        return True

    async def run_forever(self, poll_interval_seconds: int = 30) -> None:
        target = self._target_hhmm()
        if not target:
            logger.info("Daily briefing scheduler disabled (set DAILY_BRIEFING_TIME=08:30 in .env to enable)")
            return
        logger.info(
            "Daily briefing scheduler active (daily at %s %s)",
            target,
            self._settings.default_timezone,
        )
        while True:
            try:
                await self.tick_once()
                await asyncio.sleep(poll_interval_seconds)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Daily briefing scheduler error: %s", exc)
                await asyncio.sleep(poll_interval_seconds)
