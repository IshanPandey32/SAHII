"""Pydantic schemas for normalized WhatsApp Cloud API events."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class MessageType(str, Enum):
    TEXT = "text"
    AUDIO = "audio"
    IMAGE = "image"
    DOCUMENT = "document"
    INTERACTIVE = "interactive"
    UNSUPPORTED = "unsupported"


class MediaAttachment(BaseModel):
    """Metadata for a WhatsApp media object (audio, image, PDF/document)."""

    media_id: str
    mime_type: Optional[str] = None
    sha256: Optional[str] = None
    filename: Optional[str] = None
    caption: Optional[str] = None
    voice: Optional[bool] = None


class IncomingMessage(BaseModel):
    """Normalized representation of a user message received via WhatsApp."""

    message_id: str = Field(..., description="Unique WhatsApp message ID (wamid)")
    sender_wa_id: str = Field(..., description="Sender's WhatsApp ID / phone number")
    sender_name: Optional[str] = Field(default=None)
    timestamp: str = Field(..., description="Unix timestamp string from Meta")
    message_type: MessageType
    text: Optional[str] = Field(default=None)
    media: Optional[MediaAttachment] = Field(default=None)
    reply_to_message_id: Optional[str] = Field(default=None)
    raw_payload: Dict[str, Any] = Field(default_factory=dict)


def extract_incoming_messages(payload: Dict[str, Any]) -> List[IncomingMessage]:
    """Parse a raw Meta WhatsApp Cloud API webhook payload into normalized messages.

    Safely ignores delivery/read status callbacks (which contain ``statuses``
    instead of ``messages``).
    """
    messages: List[IncomingMessage] = []

    if payload.get("object") != "whatsapp_business_account":
        return messages

    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            raw_messages = value.get("messages")
            if not raw_messages:
                continue

            contacts_by_wa_id: Dict[str, str] = {}
            for contact in value.get("contacts", []):
                wa_id = contact.get("wa_id")
                profile_name = contact.get("profile", {}).get("name")
                if wa_id and profile_name:
                    contacts_by_wa_id[wa_id] = profile_name

            for raw_msg in raw_messages:
                msg_id = raw_msg.get("id")
                sender = raw_msg.get("from")
                timestamp = str(raw_msg.get("timestamp", ""))
                if not msg_id or not sender:
                    continue

                raw_type = raw_msg.get("type", "unsupported")
                reply_to = (raw_msg.get("context") or {}).get("id")
                text_body: Optional[str] = None
                media: Optional[MediaAttachment] = None

                if raw_type == "text":
                    msg_type = MessageType.TEXT
                    text_body = (raw_msg.get("text") or {}).get("body", "")
                elif raw_type == "audio":
                    msg_type = MessageType.AUDIO
                    audio = raw_msg.get("audio") or {}
                    if audio.get("id"):
                        media = MediaAttachment(
                            media_id=audio["id"],
                            mime_type=audio.get("mime_type"),
                            sha256=audio.get("sha256"),
                            voice=audio.get("voice"),
                        )
                elif raw_type == "image":
                    msg_type = MessageType.IMAGE
                    image = raw_msg.get("image") or {}
                    if image.get("id"):
                        media = MediaAttachment(
                            media_id=image["id"],
                            mime_type=image.get("mime_type"),
                            sha256=image.get("sha256"),
                            caption=image.get("caption"),
                        )
                    text_body = image.get("caption")
                elif raw_type == "document":
                    msg_type = MessageType.DOCUMENT
                    doc = raw_msg.get("document") or {}
                    if doc.get("id"):
                        media = MediaAttachment(
                            media_id=doc["id"],
                            mime_type=doc.get("mime_type"),
                            sha256=doc.get("sha256"),
                            filename=doc.get("filename"),
                            caption=doc.get("caption"),
                        )
                    text_body = doc.get("caption")
                elif raw_type == "interactive":
                    msg_type = MessageType.INTERACTIVE
                    interactive = raw_msg.get("interactive") or {}
                    i_type = interactive.get("type")
                    if i_type == "button_reply":
                        text_body = (interactive.get("button_reply") or {}).get("title")
                    elif i_type == "list_reply":
                        text_body = (interactive.get("list_reply") or {}).get("title")
                else:
                    msg_type = MessageType.UNSUPPORTED

                messages.append(
                    IncomingMessage(
                        message_id=msg_id,
                        sender_wa_id=sender,
                        sender_name=contacts_by_wa_id.get(sender),
                        timestamp=timestamp,
                        message_type=msg_type,
                        text=text_body,
                        media=media,
                        reply_to_message_id=reply_to,
                        raw_payload=raw_msg,
                    )
                )

    return messages
