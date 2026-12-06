"""Agent orchestrator: LLM reasoning, multi-step workflows, approvals, memory, and audit logging."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from app.agent.conversation_store import ConversationStore
from app.agent.llm_client import MultiProviderLLMClient
from app.agent.tool_registry import ToolContext, ToolRegistry, model_to_json
from app.approvals.manager import ApprovalManager
from app.core.audit import AuditLogStore
from app.core.config import Settings
from app.core.exceptions import ConfigurationError, LLMProviderError
from app.memory.store import PersonalMemoryStore
from app.schemas.whatsapp import IncomingMessage

logger = logging.getLogger(__name__)

APPROVE_WORDS = {"yes", "y", "confirm", "send", "approve", "ok", "okay", "do it", "go ahead"}
CANCEL_WORDS = {"no", "n", "cancel", "stop", "abort", "discard", "dont send", "don't send"}

SYSTEM_PROMPT = """You are SAHII, a smart, concise, reliable personal AI assistant communicating over Telegram or WhatsApp.

Core rules:
1. Understand natural language instructions and conversational follow-ups naturally.
2. Use your registered tools for Gmail, Google Drive, Google Contacts, Google Calendar, Sandboxed Local Files (if enabled), and Personal Memory (`memory_save`, `memory_list`, `memory_delete`).
3. Multi-step workflows:
   - For "Prepare me for my next meeting", call `get_current_datetime` -> `calendar_list_events` -> search related emails (`gmail_search_emails`) and Drive files (`drive_search_files`) for the topic/participants, then deliver a crisp prep brief.
   - For "Find my resume and email it to X", search Drive, verify the contact email if needed, and prepare the email with `gmail_send_email`.
4. Whenever the user mentions relative dates or times ('today', 'tomorrow at 4 PM', 'Monday at 10 AM'), call `get_current_datetime` FIRST.
5. For sensitive actions (sending/replying to emails, sharing/renaming Drive files, creating contacts, creating/rescheduling/cancelling calendar events, moving local files), call the tool directly—the backend will automatically show a preview and ask for explicit YES/NO confirmation before executing.
6. When the user states an enduring preference (writing style, commonly used folder, preferred language, workflow rule), save it with `memory_save`. NEVER store passwords, OTPs, or API tokens.
7. NEVER claim an action was completed unless a tool explicitly returned success=true.
8. Format responses cleanly for mobile chat: concise, readable, no bloated filler.
"""


class AgentOrchestrator:
    """Coordinates LLM reasoning, multi-step tool calling, approvals, memory, and audit logging."""

    def __init__(
        self,
        settings: Settings,
        llm_client: MultiProviderLLMClient,
        tool_registry: ToolRegistry,
        conversation_store: ConversationStore,
        approval_manager: Optional[ApprovalManager] = None,
        memory_store: Optional[PersonalMemoryStore] = None,
        audit_log: Optional[AuditLogStore] = None,
    ) -> None:
        self._settings = settings
        self._llm = llm_client
        self._tools = tool_registry
        self._conversations = conversation_store
        self._approvals = approval_manager or ApprovalManager(
            ttl_seconds=settings.approval_ttl_seconds
        )
        self._memory = memory_store
        self._audit = audit_log

    def _log_audit(self, user_id: str, action: str, status: str, detail: str = "") -> None:
        if self._audit is not None:
            self._audit.record(user_id=user_id, action=action, status=status, detail=detail)

    async def process_message(self, message: IncomingMessage) -> str:
        """Process a user's text message and return the assistant's reply."""
        user_text = (message.text or "").strip()
        if not user_text:
            return "I received an empty message. How can I help?"

        low = user_text.lower()
        if low in {"/reset", "/clear"}:
            await self._conversations.clear(message.sender_wa_id)
            await self._approvals.pop(message.sender_wa_id)
            return "Conversation context and any pending drafts cleared. What would you like to work on?"

        if low == "/memories":
            if self._memory is None:
                return "Personal memory is not enabled."
            items = self._memory.list_memories(message.sender_wa_id)
            if not items:
                return "No personal memories saved yet. Tell me something like: 'Remember I prefer concise formal emails.'"
            lines = ["Saved SAHII Memories:"]
            for it in items:
                lines.append(f"- [{it['category']}] {it['key']}: {it['value']}")
            lines.append("\nSay 'Forget <key>' to remove any item.")
            return "\n".join(lines)

        if low == "/briefing":
            user_text = (
                "Give me my Daily Briefing: check today's date, today's Google Calendar events, "
                "and important unread emails from the last 24 hours, then summarize cleanly."
            )

        tool_context = ToolContext(
            sender_wa_id=message.sender_wa_id,
            sender_name=message.sender_name,
            default_timezone=self._settings.default_timezone,
        )

        # 1. Check if the user is approving or cancelling a pending sensitive action
        pending = await self._approvals.get(message.sender_wa_id)
        normalized = user_text.lower().strip(" .!?")
        if pending is not None:
            if normalized in APPROVE_WORDS:
                approved_item = await self._approvals.pop(message.sender_wa_id)
                if approved_item is not None:
                    result = await self._tools.execute_tool(
                        name=approved_item.tool_name,
                        raw_arguments=approved_item.arguments,
                        context=tool_context,
                        approved=True,
                    )
                    if result.success:
                        self._log_audit(
                            message.sender_wa_id,
                            approved_item.tool_name,
                            "success",
                            "User confirmed and executed",
                        )
                        reply = self._format_approved_success(approved_item.tool_name, result.data)
                    else:
                        self._log_audit(
                            message.sender_wa_id,
                            approved_item.tool_name,
                            "failed",
                            str(result.error or ""),
                        )
                        reply = f"I couldn't complete `{approved_item.tool_name}`: {result.error}"
                    await self._conversations.append_messages(
                        message.sender_wa_id,
                        [
                            {"role": "user", "content": user_text},
                            {"role": "assistant", "content": reply},
                        ],
                    )
                    return reply

            if normalized in CANCEL_WORDS:
                cancelled = await self._approvals.pop(message.sender_wa_id)
                if cancelled is not None:
                    self._log_audit(
                        message.sender_wa_id,
                        cancelled.tool_name,
                        "cancelled",
                        "User cancelled pending action",
                    )
                reply = "Cancelled—nothing was sent or modified."
                await self._conversations.append_messages(
                    message.sender_wa_id,
                    [
                        {"role": "user", "content": user_text},
                        {"role": "assistant", "content": reply},
                    ],
                )
                return reply

        # 2. Build system prompt with injected persistent personal memories
        system_content = SYSTEM_PROMPT
        if self._memory is not None:
            mem_block = self._memory.format_for_prompt(message.sender_wa_id)
            if mem_block:
                system_content = f"{SYSTEM_PROMPT}\n\n{mem_block}"

        history = await self._conversations.get_history(message.sender_wa_id)
        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": system_content},
            *history,
            {"role": "user", "content": user_text},
        ]
        openai_tools = self._tools.to_openai_tools() or None

        final_reply = ""
        for step in range(self._settings.llm_max_tool_iterations):
            try:
                llm_response = await self._llm.chat(messages=messages, tools=openai_tools)
            except ConfigurationError as exc:
                logger.warning("LLM not configured: %s", exc)
                return (
                    "SAHII is connected, but no free LLM API key is configured yet. "
                    "Add GEMINI_API_KEY, GROQ_API_KEY, or OPENROUTER_API_KEY in your .env file."
                )
            except LLMProviderError as exc:
                logger.error("All LLM providers failed: %s", exc)
                return (
                    "I couldn't reach any configured LLM provider right now (rate limit or network error). "
                    "Please try again in a moment."
                )

            if not llm_response.tool_calls:
                final_reply = (llm_response.content or "").strip()
                break

            assistant_tool_msg: Dict[str, Any] = {
                "role": "assistant",
                "content": llm_response.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments),
                        },
                    }
                    for tc in llm_response.tool_calls
                ],
            }
            messages.append(assistant_tool_msg)

            approval_reply: Optional[str] = None
            for tc in llm_response.tool_calls:
                logger.info(
                    "Executing tool call",
                    extra={
                        "extra_data": {
                            "step": step + 1,
                            "tool_name": tc.name,
                            "sender_wa_id": message.sender_wa_id,
                        }
                    },
                )
                result = await self._tools.execute_tool(
                    name=tc.name,
                    raw_arguments=tc.arguments,
                    context=tool_context,
                    approved=False,
                )

                if result.requires_approval and isinstance(result.data, dict):
                    preview = result.approval_preview or "Reply YES to confirm or NO to cancel."
                    await self._approvals.create(
                        user_id=message.sender_wa_id,
                        tool_name=result.data["tool"],
                        arguments=result.data["arguments"],
                        preview_text=preview,
                    )
                    self._log_audit(
                        message.sender_wa_id,
                        tc.name,
                        "pending_approval",
                        "Awaiting user YES/NO confirmation",
                    )
                    approval_reply = preview
                    break

                self._log_audit(
                    message.sender_wa_id,
                    tc.name,
                    "success" if result.success else "failed",
                    "" if result.success else str(result.error or ""),
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": model_to_json(result),
                    }
                )

            if approval_reply is not None:
                final_reply = approval_reply
                break
        else:
            final_reply = (
                "I reached the maximum number of tool steps for this request. "
                "Please rephrase or break it into a smaller step."
            )

        if not final_reply:
            final_reply = "I processed your request, but didn't generate a response. Please try again."

        await self._conversations.append_messages(
            message.sender_wa_id,
            [
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": final_reply},
            ],
        )
        return final_reply

    @staticmethod
    def _format_approved_success(tool_name: str, data: Any) -> str:
        if tool_name in {"gmail_send_email", "gmail_reply_email"} and isinstance(data, dict):
            return (
                f"Email sent successfully!\n"
                f"To: {data.get('to')}\n"
                f"Subject: {data.get('subject')}\n"
                f"Gmail Message ID: {data.get('message_id')}"
            )
        if tool_name == "gmail_archive_email" and isinstance(data, dict):
            return f"Email archived successfully (Message ID: {data.get('message_id')})."
        if tool_name == "drive_rename_file" and isinstance(data, dict):
            return f"Drive file renamed to '{data.get('name')}'."
        if tool_name == "drive_share_file" and isinstance(data, dict):
            return f"Drive file shared with {data.get('email')} ({data.get('role')})."
        if tool_name == "contacts_create" and isinstance(data, dict):
            return f"Contact '{data.get('name')}' saved to Google Contacts."
        if tool_name == "calendar_create_event" and isinstance(data, dict):
            link = f"\nLink: {data.get('html_link')}" if data.get("html_link") else ""
            return (
                f"Calendar event scheduled!\n"
                f"Title: {data.get('summary')}\n"
                f"Start: {data.get('start')}\n"
                f"End: {data.get('end')}{link}"
            )
        if tool_name == "calendar_reschedule_event" and isinstance(data, dict):
            return (
                f"Calendar event rescheduled!\n"
                f"Title: {data.get('summary')}\n"
                f"New Start: {data.get('start')}\n"
                f"New End: {data.get('end')}"
            )
        if tool_name == "calendar_cancel_event" and isinstance(data, dict):
            return f"Calendar event cancelled (Event ID: {data.get('event_id')})."
        if tool_name == "local_create_folder" and isinstance(data, dict):
            return f"Local folder created: `{data.get('path')}`."
        if tool_name == "local_move_file" and isinstance(data, dict):
            return f"Moved `{data.get('from')}` -> `{data.get('to')}`."
        return f"Action `{tool_name}` completed successfully."
