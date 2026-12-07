"""Telegram Bot webhook endpoint for 24/7 cloud deployment (Render / Koyeb / Fly.io)."""

from __future__ import annotations

import hmac
import logging

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, status

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhook", tags=["telegram"])


@router.post("/telegram", status_code=status.HTTP_200_OK)
async def receive_telegram_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
) -> dict:
    """Receive Telegram Bot webhook updates with secret-token header verification."""
    settings = request.app.state.settings
    telegram_bot = request.app.state.telegram_bot

    if telegram_bot is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telegram bot is not configured (set TELEGRAM_BOT_TOKEN in .env).",
        )

    expected_secret = settings.telegram_webhook_secret
    if expected_secret:
        provided = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not provided or not hmac.compare_digest(provided, expected_secret):
            logger.warning("Rejected Telegram webhook with invalid secret token")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Telegram webhook secret.",
            )

    update = await request.json()
    background_tasks.add_task(telegram_bot.handle_update, update)
    return {"ok": True}
