"""Async Google People (Contacts) REST API v1 client backed by Google OAuth 2.0."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx

from app.core.exceptions import SahiiError
from app.integrations.google_auth import GoogleOAuthManager

PEOPLE_BASE_URL = "https://people.googleapis.com/v1"


class ContactsAPIError(SahiiError):
    """Raised when Google People API returns an error response."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _format_person(person: Dict[str, Any]) -> Dict[str, Any]:
    names = person.get("names") or []
    display_name = names[0].get("displayName", "") if names else ""
    emails = [e.get("value") for e in (person.get("emailAddresses") or []) if e.get("value")]
    phones = [p.get("value") for p in (person.get("phoneNumbers") or []) if p.get("value")]
    orgs = [o.get("name") for o in (person.get("organizations") or []) if o.get("name")]
    return {
        "resource_name": person.get("resourceName"),
        "name": display_name,
        "emails": emails,
        "phones": phones,
        "organizations": orgs,
    }


class ContactsClient:
    """Real async wrapper around Google People API v1."""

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
        url = f"{PEOPLE_BASE_URL}{path}"
        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            resp = await self._client.request(
                method, url, headers=headers, params=params, json=json_body
            )
        except httpx.HTTPError as exc:
            raise ContactsAPIError(f"Network error calling Google People API: {exc}") from exc

        if resp.status_code >= 400:
            raise ContactsAPIError(
                f"Google People API error ({resp.status_code}): {resp.text[:300]}",
                status_code=resp.status_code,
            )
        return resp.json() if resp.content else {}

    async def search_contacts(
        self,
        user_id: str,
        query: str,
        page_size: int = 10,
    ) -> List[Dict[str, Any]]:
        """Search Google Contacts by name, email, or phone number."""
        capped = max(1, min(page_size, 25))
        data = await self._request(
            user_id,
            "GET",
            "/people:searchContacts",
            params={
                "query": query.strip(),
                "pageSize": capped,
                "readMask": "names,emailAddresses,phoneNumbers,organizations",
            },
        )
        results = data.get("results") or []
        return [_format_person(item.get("person") or {}) for item in results]

    async def create_contact(
        self,
        user_id: str,
        given_name: str,
        family_name: Optional[str] = None,
        email: Optional[str] = None,
        phone: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a new contact in Google Contacts."""
        name_obj: Dict[str, str] = {"givenName": given_name}
        if family_name:
            name_obj["familyName"] = family_name

        body: Dict[str, Any] = {"names": [name_obj]}
        if email:
            body["emailAddresses"] = [{"value": email}]
        if phone:
            body["phoneNumbers"] = [{"value": phone}]

        created = await self._request(
            user_id,
            "POST",
            "/people:createContact",
            json_body=body,
        )
        return _format_person(created)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
