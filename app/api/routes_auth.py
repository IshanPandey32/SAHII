"""Google OAuth 2.0 authorization endpoints for connecting Gmail and Google Workspace."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.core.exceptions import ConfigurationError
from app.integrations.google_auth import GoogleAuthError

router = APIRouter(prefix="/auth/google", tags=["google-auth"])


@router.get("/start")
async def start_google_oauth(
    request: Request,
    user_id: Optional[str] = Query(default=None),
) -> RedirectResponse:
    """Redirect the user to Google's OAuth 2.0 consent screen."""
    settings = request.app.state.settings
    google_auth = request.app.state.google_auth
    resolved_user = user_id or settings.primary_user_id

    try:
        auth_url = google_auth.build_authorization_url(user_id=resolved_user)
    except ConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    return RedirectResponse(url=auth_url)


@router.get("/callback", response_class=HTMLResponse)
async def google_oauth_callback(
    request: Request,
    code: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    error: Optional[str] = Query(default=None),
) -> HTMLResponse:
    """Handle Google's OAuth redirect, exchange code, and store encrypted tokens."""
    if error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Google authorization denied: {error}",
        )
    if not code or not state:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing 'code' or 'state' query parameters.",
        )

    google_auth = request.app.state.google_auth
    user_id = google_auth.resolve_state(state)
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired OAuth state parameter. Please restart authorization.",
        )

    try:
        await google_auth.exchange_code(user_id=user_id, code=code)
    except GoogleAuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    return HTMLResponse(
        content=(
            "<html><body style='font-family:sans-serif;padding:40px;'>"
            "<h2>Gmail Connected to SAHII!</h2>"
            "<p>Your encrypted Google OAuth token has been saved. "
            "You can close this tab and return to WhatsApp or <code>chat_cli.py</code>.</p>"
            "</body></html>"
        )
    )


@router.get("/status")
async def google_auth_status(
    request: Request,
    user_id: Optional[str] = Query(default=None),
) -> dict:
    """Check whether Google OAuth is connected for the given user."""
    settings = request.app.state.settings
    google_auth = request.app.state.google_auth
    resolved_user = user_id or settings.primary_user_id
    return {
        "user_id": resolved_user,
        "google_connected": google_auth.is_connected(resolved_user),
    }
