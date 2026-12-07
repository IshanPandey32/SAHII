"""Google Contacts tools registered in SAHII's ToolRegistry."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from app.agent.tool_registry import BaseTool, ToolContext, ToolRegistry, ToolResult
from app.integrations.contacts_client import ContactsAPIError, ContactsClient
from app.integrations.google_auth import GoogleAuthError


class SearchContactsArgs(BaseModel):
    query: str = Field(
        ...,
        description="Name, email, or phone fragment to search in Google Contacts (e.g., 'Rahul', 'Professor Sharma').",
    )
    max_results: int = Field(default=10, description="Maximum contacts to return (1 to 25).")


class CreateContactArgs(BaseModel):
    given_name: str = Field(..., description="First name of the contact.")
    family_name: Optional[str] = Field(default=None, description="Last name of the contact.")
    email: Optional[str] = Field(default=None, description="Email address.")
    phone: Optional[str] = Field(default=None, description="Phone number.")


class ContactsSearchTool(BaseTool):
    name = "contacts_search"
    description = (
        "Search the user's Google Contacts by name to retrieve phone numbers, "
        "email addresses, or organization details."
    )
    args_schema = SearchContactsArgs
    requires_approval = False

    def __init__(self, contacts: ContactsClient) -> None:
        self._contacts = contacts

    async def execute(self, args: SearchContactsArgs, context: ToolContext) -> ToolResult:
        try:
            matches = await self._contacts.search_contacts(
                user_id=context.sender_wa_id,
                query=args.query,
                page_size=args.max_results,
            )
            return ToolResult(success=True, data={"count": len(matches), "contacts": matches})
        except (GoogleAuthError, ContactsAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


class ContactsCreateTool(BaseTool):
    name = "contacts_create"
    description = "Add a new contact to Google Contacts. Requires user confirmation."
    args_schema = CreateContactArgs
    requires_approval = True

    def __init__(self, contacts: ContactsClient) -> None:
        self._contacts = contacts

    def format_approval_preview(self, args: CreateContactArgs) -> str:
        full_name = f"{args.given_name} {args.family_name or ''}".strip()
        lines = [f"Name: {full_name}"]
        if args.phone:
            lines.append(f"Phone: {args.phone}")
        if args.email:
            lines.append(f"Email: {args.email}")
        return (
            "Please confirm adding this new Google Contact:\n\n"
            + "\n".join(lines)
            + "\n\nReply *YES* to save or *NO* to cancel."
        )

    async def execute(self, args: CreateContactArgs, context: ToolContext) -> ToolResult:
        try:
            created = await self._contacts.create_contact(
                user_id=context.sender_wa_id,
                given_name=args.given_name,
                family_name=args.family_name,
                email=args.email,
                phone=args.phone,
            )
            return ToolResult(success=True, data=created)
        except (GoogleAuthError, ContactsAPIError) as exc:
            return ToolResult(success=False, error=str(exc))


def register_contacts_tools(registry: ToolRegistry, contacts_client: ContactsClient) -> None:
    """Register all Phase 4 Google Contacts tools on the shared ToolRegistry."""
    registry.register(ContactsSearchTool(contacts_client))
    registry.register(ContactsCreateTool(contacts_client))
