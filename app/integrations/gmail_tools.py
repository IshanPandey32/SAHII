"""Gmail tools registered in SAHII's ToolRegistry (read-only + approval-gated)."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from app.agent.tool_registry import BaseTool, ToolContext, ToolRegistry, ToolResult
from app.integrations.gmail_client import GmailAPIError, GmailClient
from app.integrations.google_auth import GoogleAuthError


class SearchEmailsArgs(BaseModel):
    query: str = Field(
        default="in:inbox",
        description=(
            "Gmail search query (e.g., 'is:unread', 'from:professor', "
            "'subject:assignment', 'newer_than:2d')."
        ),
    )
    max_results: int = Field(
        default=5,
        description="Maximum number of emails to return (1 to 15).",
    )


class ReadEmailArgs(BaseModel):
    message_id: str = Field(..., description="The Gmail message ID returned by gmail_search_emails.")


class SendEmailArgs(BaseModel):
    to: str = Field(..., description="Recipient email address (e.g., xyz@example.com).")
    subject: str = Field(..., description="Clear, concise email subject line.")
    body: str = Field(..., description="Complete, ready-to-send email body.")
    cc: Optional[str] = Field(default=None, description="Optional CC email address(es).")


class ReplyEmailArgs(BaseModel):
    message_id: str = Field(..., description="Gmail message ID of the email to reply to.")
    body: str = Field(..., description="Complete reply body.")


class ArchiveEmailArgs(BaseModel):
    message_id: str = Field(..., description="Gmail message ID to archive.")


class GmailSearchEmailsTool(BaseTool):
    name = "gmail_search_emails"
    description = (
        "Search or list emails in the user's Gmail inbox (e.g., unread emails, "
        "emails from a specific person, or emails matching a topic)."
    )
    args_schema = SearchEmailsArgs
    requires_approval = False

    def __init__(self, gmail: GmailClient) -> None:
        self._gmail = gmail

    async def execute(self, args: SearchEmailsArgs, context: ToolContext) -> ToolResult:
        try:
            emails = await self._gmail.search_emails(
                user_id=context.sender_wa_id,
                query=args.query,
                max_results=args.max_results,
            )
            return ToolResult(success=True, data={"count": len(emails), "emails": emails})
        except (GoogleAuthError, GmailAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


class GmailReadEmailTool(BaseTool):
    name = "gmail_read_email"
    description = "Read the full content and headers of a specific Gmail message by ID."
    args_schema = ReadEmailArgs
    requires_approval = False

    def __init__(self, gmail: GmailClient) -> None:
        self._gmail = gmail

    async def execute(self, args: ReadEmailArgs, context: ToolContext) -> ToolResult:
        try:
            email = await self._gmail.read_email(
                user_id=context.sender_wa_id,
                message_id=args.message_id,
            )
            return ToolResult(success=True, data=email)
        except (GoogleAuthError, GmailAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


class GmailSendEmailTool(BaseTool):
    name = "gmail_send_email"
    description = (
        "Prepare and send a new email via Gmail. Always requires explicit user "
        "confirmation before actually sending."
    )
    args_schema = SendEmailArgs
    requires_approval = True

    def __init__(self, gmail: GmailClient) -> None:
        self._gmail = gmail

    def format_approval_preview(self, args: SendEmailArgs) -> str:
        cc_line = f"\nCC: {args.cc}" if args.cc else ""
        return (
            "Please review this email draft before I send it:\n\n"
            f"To: {args.to}{cc_line}\n"
            f"Subject: {args.subject}\n\n"
            f"{args.body}\n\n"
            "Reply *YES* to send, *NO* to cancel, or tell me what to change."
        )

    async def execute(self, args: SendEmailArgs, context: ToolContext) -> ToolResult:
        try:
            sent = await self._gmail.send_email(
                user_id=context.sender_wa_id,
                to=args.to,
                subject=args.subject,
                body=args.body,
                cc=args.cc,
            )
            return ToolResult(success=True, data=sent)
        except (GoogleAuthError, GmailAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


class GmailReplyEmailTool(BaseTool):
    name = "gmail_reply_email"
    description = (
        "Reply to an existing Gmail message in the same thread. Always requires "
        "explicit user confirmation before sending."
    )
    args_schema = ReplyEmailArgs
    requires_approval = True

    def __init__(self, gmail: GmailClient) -> None:
        self._gmail = gmail

    def format_approval_preview(self, args: ReplyEmailArgs) -> str:
        return (
            "Please review this email reply before I send it:\n\n"
            f"Replying to message ID: {args.message_id}\n\n"
            f"{args.body}\n\n"
            "Reply *YES* to send, *NO* to cancel, or tell me what to change."
        )

    async def execute(self, args: ReplyEmailArgs, context: ToolContext) -> ToolResult:
        try:
            original = await self._gmail.read_email(
                user_id=context.sender_wa_id,
                message_id=args.message_id,
            )
            subject = original["subject"]
            if not subject.lower().startswith("re:"):
                subject = f"Re: {subject}"

            sent = await self._gmail.send_email(
                user_id=context.sender_wa_id,
                to=original["from"],
                subject=subject,
                body=args.body,
                thread_id=original.get("thread_id"),
                in_reply_to=original.get("message_id_header") or None,
            )
            return ToolResult(success=True, data=sent)
        except (GoogleAuthError, GmailAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


class GmailArchiveEmailTool(BaseTool):
    name = "gmail_archive_email"
    description = "Archive a Gmail message (removes it from Inbox). Requires confirmation."
    args_schema = ArchiveEmailArgs
    requires_approval = True

    def __init__(self, gmail: GmailClient) -> None:
        self._gmail = gmail

    def format_approval_preview(self, args: ArchiveEmailArgs) -> str:
        return (
            f"Confirm archiving Gmail message `{args.message_id}`?\n"
            "Reply *YES* to archive or *NO* to cancel."
        )

    async def execute(self, args: ArchiveEmailArgs, context: ToolContext) -> ToolResult:
        try:
            res = await self._gmail.archive_email(
                user_id=context.sender_wa_id,
                message_id=args.message_id,
            )
            return ToolResult(success=True, data=res)
        except (GoogleAuthError, GmailAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


def register_gmail_tools(registry: ToolRegistry, gmail_client: GmailClient) -> None:
    """Register all Phase 3 Gmail tools on the shared ToolRegistry."""
    registry.register(GmailSearchEmailsTool(gmail_client))
    registry.register(GmailReadEmailTool(gmail_client))
    registry.register(GmailSendEmailTool(gmail_client))
    registry.register(GmailReplyEmailTool(gmail_client))
    registry.register(GmailArchiveEmailTool(gmail_client))
