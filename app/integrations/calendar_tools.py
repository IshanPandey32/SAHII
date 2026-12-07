"""Google Calendar tools registered in SAHII's ToolRegistry."""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field

from app.agent.tool_registry import BaseTool, ToolContext, ToolRegistry, ToolResult
from app.integrations.calendar_client import CalendarAPIError, CalendarClient
from app.integrations.google_auth import GoogleAuthError


class ListEventsArgs(BaseModel):
    time_min_iso: str = Field(
        ...,
        description="Start of range in RFC3339 ISO-8601 format with timezone offset (e.g., '2026-12-08T00:00:00+05:30').",
    )
    time_max_iso: Optional[str] = Field(
        default=None,
        description="Optional end of range in RFC3339 ISO-8601 format (e.g., '2026-12-15T23:59:59+05:30').",
    )
    max_results: int = Field(default=10, description="Max events to return (1 to 30).")
    query: Optional[str] = Field(default=None, description="Optional search keyword.")


class CheckAvailabilityArgs(BaseModel):
    start_iso: str = Field(
        ...,
        description="Proposed start time in RFC3339 ISO-8601 format with offset (e.g., '2026-12-09T16:00:00+05:30').",
    )
    end_iso: str = Field(
        ...,
        description="Proposed end time in RFC3339 ISO-8601 format with offset (e.g., '2026-12-09T16:30:00+05:30').",
    )


class CreateEventArgs(BaseModel):
    summary: str = Field(..., description="Event title (e.g., 'Meeting with Aman').")
    start_iso: str = Field(
        ...,
        description="Start datetime in RFC3339 ISO-8601 format with offset (e.g., '2026-12-09T16:00:00+05:30').",
    )
    end_iso: str = Field(
        ...,
        description="End datetime in RFC3339 ISO-8601 format with offset (e.g., '2026-12-09T16:30:00+05:30').",
    )
    description: Optional[str] = Field(default=None, description="Optional agenda or notes.")
    location: Optional[str] = Field(default=None, description="Optional physical or virtual location.")
    attendees: Optional[List[str]] = Field(
        default=None, description="Optional list of participant email addresses."
    )


class RescheduleEventArgs(BaseModel):
    event_id: str = Field(..., description="Calendar event ID from calendar_list_events.")
    new_start_iso: str = Field(..., description="New start datetime in RFC3339 ISO-8601 format.")
    new_end_iso: str = Field(..., description="New end datetime in RFC3339 ISO-8601 format.")


class CancelEventArgs(BaseModel):
    event_id: str = Field(..., description="Calendar event ID to cancel/delete.")


class CalendarListEventsTool(BaseTool):
    name = "calendar_list_events"
    description = (
        "List upcoming Google Calendar events for a day, week, or custom time range. "
        "Always call get_current_datetime first if the user says 'today', 'tomorrow', or 'this week'."
    )
    args_schema = ListEventsArgs
    requires_approval = False

    def __init__(self, calendar: CalendarClient) -> None:
        self._calendar = calendar

    async def execute(self, args: ListEventsArgs, context: ToolContext) -> ToolResult:
        try:
            events = await self._calendar.list_events(
                user_id=context.sender_wa_id,
                time_min_iso=args.time_min_iso,
                time_max_iso=args.time_max_iso,
                max_results=args.max_results,
                query=args.query,
            )
            return ToolResult(success=True, data={"count": len(events), "events": events})
        except (GoogleAuthError, CalendarAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


class CalendarCheckAvailabilityTool(BaseTool):
    name = "calendar_check_availability"
    description = (
        "Check if a proposed meeting time slot is free or conflicts with existing "
        "Google Calendar events."
    )
    args_schema = CheckAvailabilityArgs
    requires_approval = False

    def __init__(self, calendar: CalendarClient) -> None:
        self._calendar = calendar

    async def execute(self, args: CheckAvailabilityArgs, context: ToolContext) -> ToolResult:
        try:
            result = await self._calendar.check_availability(
                user_id=context.sender_wa_id,
                start_iso=args.start_iso,
                end_iso=args.end_iso,
            )
            return ToolResult(success=True, data=result)
        except (GoogleAuthError, CalendarAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


class CalendarCreateEventTool(BaseTool):
    name = "calendar_create_event"
    description = (
        "Schedule a new Google Calendar event or reminder. Always requires explicit "
        "user confirmation before creating."
    )
    args_schema = CreateEventArgs
    requires_approval = True

    def __init__(self, calendar: CalendarClient) -> None:
        self._calendar = calendar

    def format_approval_preview(self, args: CreateEventArgs) -> str:
        lines = [
            f"Title: {args.summary}",
            f"Start: {args.start_iso}",
            f"End: {args.end_iso}",
        ]
        if args.location:
            lines.append(f"Location: {args.location}")
        if args.attendees:
            lines.append(f"Attendees: {', '.join(args.attendees)}")
        if args.description:
            lines.append(f"Notes: {args.description}")
        return (
            "Please confirm scheduling this Google Calendar event:\n\n"
            + "\n".join(lines)
            + "\n\nReply *YES* to create, *NO* to cancel, or tell me what to change."
        )

    async def execute(self, args: CreateEventArgs, context: ToolContext) -> ToolResult:
        try:
            created = await self._calendar.create_event(
                user_id=context.sender_wa_id,
                summary=args.summary,
                start_iso=args.start_iso,
                end_iso=args.end_iso,
                timezone_name=context.default_timezone,
                description=args.description,
                location=args.location,
                attendees=args.attendees,
            )
            return ToolResult(success=True, data=created)
        except (GoogleAuthError, CalendarAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


class CalendarRescheduleEventTool(BaseTool):
    name = "calendar_reschedule_event"
    description = "Reschedule an existing Google Calendar event to a new start and end time. Requires confirmation."
    args_schema = RescheduleEventArgs
    requires_approval = True

    def __init__(self, calendar: CalendarClient) -> None:
        self._calendar = calendar

    def format_approval_preview(self, args: RescheduleEventArgs) -> str:
        return (
            "Please confirm rescheduling this calendar event:\n\n"
            f"Event ID: {args.event_id}\n"
            f"New Start: {args.new_start_iso}\n"
            f"New End: {args.new_end_iso}\n\n"
            "Reply *YES* to reschedule or *NO* to cancel."
        )

    async def execute(self, args: RescheduleEventArgs, context: ToolContext) -> ToolResult:
        try:
            updated = await self._calendar.reschedule_event(
                user_id=context.sender_wa_id,
                event_id=args.event_id,
                new_start_iso=args.new_start_iso,
                new_end_iso=args.new_end_iso,
                timezone_name=context.default_timezone,
            )
            return ToolResult(success=True, data=updated)
        except (GoogleAuthError, CalendarAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


class CalendarCancelEventTool(BaseTool):
    name = "calendar_cancel_event"
    description = "Cancel/delete a Google Calendar event by ID. Requires confirmation."
    args_schema = CancelEventArgs
    requires_approval = True

    def __init__(self, calendar: CalendarClient) -> None:
        self._calendar = calendar

    def format_approval_preview(self, args: CancelEventArgs) -> str:
        return (
            f"Confirm cancelling Google Calendar event `{args.event_id}`?\n"
            "Reply *YES* to cancel the event or *NO* to keep it."
        )

    async def execute(self, args: CancelEventArgs, context: ToolContext) -> ToolResult:
        try:
            res = await self._calendar.cancel_event(
                user_id=context.sender_wa_id,
                event_id=args.event_id,
            )
            return ToolResult(success=True, data=res)
        except (GoogleAuthError, CalendarAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


def register_calendar_tools(registry: ToolRegistry, calendar_client: CalendarClient) -> None:
    """Register all Phase 5 Google Calendar tools on the shared ToolRegistry."""
    registry.register(CalendarListEventsTool(calendar_client))
    registry.register(CalendarCheckAvailabilityTool(calendar_client))
    registry.register(CalendarCreateEventTool(calendar_client))
    registry.register(CalendarRescheduleEventTool(calendar_client))
    registry.register(CalendarCancelEventTool(calendar_client))
