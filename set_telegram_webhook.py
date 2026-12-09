"""Register (or remove) your 24/7 cloud HTTPS webhook URL with Telegram."""

from __future__ import annotations

import sys

import httpx

from app.core.config import Settings


def main() -> None:
    settings = Settings.from_env(".env")
    if not settings.telegram_bot_token:
        print("Error: TELEGRAM_BOT_TOKEN is missing in .env")
        return

    api_base = f"https://api.telegram.org/bot{settings.telegram_bot_token}"

    if len(sys.argv) < 2:
        print("Usage:")
        print("  python set_telegram_webhook.py https://your-app.onrender.com/webhook/telegram")
        print("  python set_telegram_webhook.py --delete   (switch back to local run_telegram.py polling)")
        return

    arg = sys.argv[1].strip()
    if arg == "--delete":
        r = httpx.post(f"{api_base}/deleteWebhook")
        print(r.status_code, r.text)
        return

    payload = {"url": arg}
    if settings.telegram_webhook_secret:
        payload["secret_token"] = settings.telegram_webhook_secret

    r = httpx.post(f"{api_base}/setWebhook", json=payload)
    print(r.status_code, r.text)


if __name__ == "__main__":
    main()
