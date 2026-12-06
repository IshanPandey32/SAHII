"""One-command local Google OAuth 2.0 helper to connect Gmail to SAHII."""

from __future__ import annotations

import asyncio
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

from app.core.config import Settings
from app.integrations.google_auth import GoogleOAuthManager


def main() -> None:
    settings = Settings.from_env(".env")
    user_id = settings.primary_user_id
    auth = GoogleOAuthManager(settings)

    redirect = urlparse(settings.google_redirect_uri)
    host = redirect.hostname or "localhost"
    port = redirect.port or 8000
    expected_path = redirect.path or "/auth/google/callback"

    auth_url = auth.build_authorization_url(user_id=user_id)
    captured = {"code": None, "state": None, "error": None}

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != expected_path:
                self.send_response(404)
                self.end_headers()
                return

            qs = parse_qs(parsed.query)
            captured["code"] = (qs.get("code") or [None])[0]
            captured["state"] = (qs.get("state") or [None])[0]
            captured["error"] = (qs.get("error") or [None])[0]

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"<html><body style='font-family:sans-serif;padding:40px;'>"
                b"<h2>Authorization received!</h2>"
                b"<p>You can close this browser tab and return to your terminal.</p>"
                b"</body></html>"
            )

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = HTTPServer((host, port), CallbackHandler)
    print(f"Connecting Google/Gmail for user '{user_id}'...")
    print(f"Opening browser to:\n{auth_url}\n")
    print(f"Waiting for Google callback on http://{host}:{port}{expected_path} ...")
    webbrowser.open(auth_url)

    server.handle_request()
    server.server_close()

    if captured["error"]:
        print(f"Authorization failed: {captured['error']}")
        return
    if not captured["code"] or not captured["state"]:
        print("Did not receive authorization code from Google.")
        return

    resolved_user = auth.resolve_state(captured["state"])
    if resolved_user != user_id:
        print("OAuth state mismatch. Please try again.")
        return

    async def finish() -> None:
        try:
            await auth.exchange_code(user_id=user_id, code=captured["code"])
            print(f"\nSuccess! Encrypted Gmail token saved for user '{user_id}'.")
            print("You can now run 'python chat_cli.py' and ask SAHII to check or send emails.")
        finally:
            await auth.close()

    asyncio.run(finish())


if __name__ == "__main__":
    main()
