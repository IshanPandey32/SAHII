"""WhatsApp Cloud API webhook verification and event ingestion routes."""

from __future__ import annotations

import json
import logging
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, Response, status

from app.core.security import is_sender_allowed, verify_meta_signature
from app.schemas.whatsapp import extract_incoming_messages

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhook", tags=["whatsapp"])


@router.get("/whatsapp")
async def verify_whatsapp_webhook(
    request: Request,
    hub_mode: Optional[str] = Query(default=None, alias="hub.mode"),
    hub_verify_token: Optional[str] = Query(default=None, alias="hub.verify_token"),
    hub_challenge: Optional[str] = Query(default=None, alias="hub.challenge"),
) -> Response:
    """Handle Meta's one-time webhook verification handshake (GET)."""
    settings = request.app.state.settings

    if (
        hub_mode == "subscribe"
        and settings.whatsapp_verify_token
        and hub_verify_token == settings.whatsapp_verify_token
        and hub_challenge is not None
    ):
        logger.info("WhatsApp webhook verified successfully")
        return Response(content=hub_challenge, media_type="text/plain")

    logger.warning("WhatsApp webhook verification failed (mode=%s)", hub_mode)
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Webhook verification failed.",
    )


@router.post("/whatsapp", status_code=status.HTTP_200_OK)
async def receive_whatsapp_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
) -> dict:
    """Receive WhatsApp Cloud API events, verify signature, deduplicate, and dispatch."""
    settings = request.app.state.settings
    dedup_store = request.app.state.dedup_store
    message_router = request.app.state.message_router

    raw_body = await request.body()

    if settings.whatsapp_verify_signature:
        sig_header = request.headers.get("X-Hub-Signature-256")
        if not verify_meta_signature(raw_body, sig_header, settings.whatsapp_app_secret):
            logger.warning("Rejected webhook with invalid X-Hub-Signature-256")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid webhook signature.",
            )

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed JSON payload.",
        ) from exc

    # Surface any asynchronous Meta delivery failures clearly in logs
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for st in change.get("value", {}).get("statuses", []):
                if st.get("status") == "failed" or st.get("errors"):
                    logger.error("WhatsApp delivery status error: %s", st)

    incoming_messages = extract_incoming_messages(payload)
    accepted = 0
    ignored_unauthorized = 0
    ignored_duplicate = 0

    for msg in incoming_messages:
        if not is_sender_allowed(msg.sender_wa_id, settings.whatsapp_allowed_numbers):
            ignored_unauthorized += 1
            logger.warning(
                "Ignored message from unauthorized sender",
                extra={
                    "extra_data": {
                        "sender_wa_id": msg.sender_wa_id,
                        "message_id": msg.message_id,
                    }
                },
            )
            continue

        is_new = await dedup_store.mark_if_new(
            msg.message_id, ttl_seconds=settings.dedup_ttl_seconds
        )
        if not is_new:
            ignored_duplicate += 1
            logger.info(
                "Skipped duplicate WhatsApp message",
                extra={"extra_data": {"message_id": msg.message_id}},
            )
            continue

        background_tasks.add_task(message_router.handle_message, msg)
        accepted += 1

    return {
        "status": "received",
        "accepted": accepted,
        "ignored_duplicate": ignored_duplicate,
        "ignored_unauthorized": ignored_unauthorized,
    }
