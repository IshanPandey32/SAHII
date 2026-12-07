"""Async Google Calendar REST API v3 client backed by Google OAuth 2.0."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx

from app.core.exceptions import SahiiError
from app.integrations.google_auth import GoogleOAuthManager

CALENDAR_BASE_URL = "https://www.googleapis.com/calendar/v3"


class CalendarAPIError(SahiiError):
    """Raised when Google Calendar API returns an error response."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _format_event(ev: Dict[str, Any]) -> Dict[str, Any]:
    start = ev.get("start") or {}
    end = ev.get("end") or {}
    attendees = [
        a.get("email") for a in (ev.get("attendees") or []) if a.get("email")
    ]
    return {
        "id": ev.get("id"),
        "summary": ev.get("summary") or "(Untitled Event)",
        "start": start.get("dateTime") or start.get("date"),
        "end": end.get("dateTime") or end.get("date"),
        "location": ev.get("location") or "",
        "description": ev.get("description") or "",
        "attendees": attendees,
        "html_link": ev.get("htmlLink") or "",
        "status": ev.get("status") or "",
    }


class CalendarClient:
    """Real async wrapper around Google Calendar REST API v3."""

    def __init__(
        self,
        auth_manager: GoogleOAuthManager,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._auth = auth_manager
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=20.0)

    async def _request(
        self,
        user_id: str,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        access_token = await self._auth.get_valid_access_token(user_id)
        url = f"{CALENDAR_BASE_URL}{path}"
        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            resp = await self._client.request(
                method, url, headers=headers, params=params, json=json_body
            )
        except httpx.HTTPError as exc:
            raise CalendarAPIError(f"Network error calling Google Calendar API: {exc}") from exc

        if resp.status_code >= 400:
            raise CalendarAPIError(
                f"Google Calendar API error ({resp.status_code}): {resp.text[:300]}",
                status_code=resp.status_code,
            )
        if resp.status_code == 204 or not resp.content:
            return {}
        return resp.json()

    async def list_events(
        self,
        user_id: str,
        time_min_iso: str,
        time_max_iso: Optional[str] = None,
        max_results: int = 15,
        query: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """List upcoming or range-bounded calendar events sorted by start time."""
        params: Dict[str, Any] = {
            "timeMin": time_min_iso,
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": max(1, min(max_results, 30)),
        }
        if time_max_iso:
            params["timeMax"] = time_max_iso
        if query and query.strip():
            params["q"] = query.strip()

        data = await self._request(
            user_id, "GET", "/calendars/primary/events", params=params
        )
        return [_format_event(ev) for ev in (data.get("items") or [])]

    async def check_availability(
        self,
        user_id: str,
        start_iso: str,
        end_iso: str,
    ) -> Dict[str, Any]:
        """Check whether a time slot has any conflicting events on the primary calendar."""
        conflicts = await self.list_events(
            user_id=user_id,
            time_min_iso=start_iso,
            time_max_iso=end_iso,
            max_results=10,
        )
        return {
            "available": len(conflicts) == 0,
            "conflict_count": len(conflicts),
            "conflicts": conflicts,
        }

    async def create_event(
        self,
        user_id: str,
        summary: str,
        start_iso: str,
        end_iso: str,
        timezone_name: str = "Asia/Kolkata",
        description: Optional[str] = None,
        location: Optional[str] = None,
        attendees: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Create a new Google Calendar event."""
        body: Dict[str, Any] = {
            "summary": summary,
            "start": {"dateTime": start_iso, "timeZone": timezone_name},
            "end": {"dateTime": end_iso, "timeZone": timezone_name},
        }
        if description:
            body["description"] = description
        if location:
            body["location"] = location
        if attendees:
            body["attendees"] = [{"email": addr.strip()} for addr in attendees if addr.strip()]

        params = {"sendUpdates": "all"} if attendees else None
        created = await self._request(
            user_id, "POST", "/calendars/primary/events", params=params, json_body=body
        )
        return _format_event(created)

    async def reschedule_event(
        self,
        user_id: str,
        event_id: str,
        new_start_iso: str,
        new_end_iso: str,
        timezone_name: str = "Asia/Kolkata",
    ) -> Dict[str, Any]:
        """Reschedule an existing Google Calendar event."""
        updated = await self._request(
            user_id,
            "PATCH",
            f"/calendars/primary/events/{event_id}",
            params={"sendUpdates": "all"},
            json_body={
                "start": {"dateTime": new_start_iso, "timeZone": timezone_name},
                "end": {"dateTime": new_end_iso, "timeZone": timezone_name},
            },
        )
        return _format_event(updated)

    async def cancel_event(self, user_id: str, event_id: str) -> Dict[str, Any]:
        """Delete/cancel an existing Google Calendar event."""
        await self._request(
            user_id,
            "DELETE",
            f"/calendars/primary/events/{event_id}",
            params={"sendUpdates": "all"},
        )
        return {"cancelled": True, "event_id": event_id}

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
