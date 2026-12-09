# Deploying SAHII 24/7 for Free

SAHII supports two zero-cost 24/7 deployment modes:

## Option 1: Oracle Cloud Always-Free VM (Best — True 24/7, Never Sleeps)
Supports `run_telegram.py` long-polling, automated Daily Morning Briefings, persistent SQLite memory, and the Admin Dashboard all in one VM.

1. Create a free Ubuntu VM on Oracle Cloud Always Free (1–4 OCPUs, 1–24 GB RAM).
2. SSH into the VM and install Docker:
   ```bash
   sudo apt update && sudo apt install -y docker.io docker-compose-v2
   ```
3. Copy your `sahii/` folder (including `.env` and `data/`) to the VM, then run:
   ```bash
   docker build -t sahii .
   docker run -d --name sahii-bot --restart unless-stopped \
     --env-file .env \
     -v "$(pwd)/data:/app/data" \
     sahii python run_telegram.py
   ```
   To also expose the Admin Dashboard & Google OAuth callback on port 8000:
   ```bash
   docker run -d --name sahii-api --restart unless-stopped \
     --env-file .env -p 8000:8000 \
     -v "$(pwd)/data:/app/data" \
     sahii
   ```

## Option 2: Render / Koyeb Free Web Service (Fastest GitHub Deploy)
Uses Telegram's official webhook (`POST /webhook/telegram`), so Telegram wakes your app whenever you message your bot.

1. Push your `sahii/` folder to a **private** GitHub repository (verify `.env` and `data/` are NOT pushed—they are in `.gitignore`).
2. On [Render](https://render.com) (or Koyeb), click **New → Blueprint / Web Service** and connect your private repo (`render.yaml` is already configured).
3. Add your environment variables (`GEMINI_API_KEY`, `GROQ_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_IDS`, `TELEGRAM_WEBHOOK_SECRET`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `ADMIN_DASHBOARD_TOKEN`).
4. Set `GOOGLE_REDIRECT_URI` to `https://<your-app-url>/auth/google/callback` (and add that exact URI in Google Cloud Console → Clients → Authorized redirect URIs).
5. Register your cloud URL with Telegram (one command from your PC):
   ```powershell
   python set_telegram_webhook.py https://<your-app-url>/webhook/telegram
   ```
6. Open `https://<your-app-url>/auth/google/start` once in your browser to authorize Google Workspace on the cloud server, and view your Admin Dashboard anytime at `https://<your-app-url>/admin?token=<ADMIN_DASHBOARD_TOKEN>`.
