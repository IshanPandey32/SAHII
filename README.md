<div align="center">

<img src="docs/assets/sahii-banner.png" alt="SAHII — Smart Assistant Handling Intelligent Interactions" width="100%" />

<br />

**A production-grade, tool-calling personal AI assistant for Telegram & WhatsApp with Gmail, Google Drive, Contacts, Calendar, Whisper voice notes, persistent memory, human-in-the-loop approvals, and a live Admin Dashboard.**

<br />

[![CI Tests](https://github.com/IshanPandey32/sahii/actions/workflows/ci.yml/badge.svg)](https://github.com/IshanPandey32/sahii/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Tools](https://img.shields.io/badge/Active%20Tools-21-06B6D4?logo=openai&logoColor=white)](#capabilities-21-active-tools)
[![Docker Ready](https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker&logoColor=white)](Dockerfile)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

<p>
  <a href="#system-architecture">Architecture</a> •
  <a href="#human-in-the-loop-safety-flow">Safety Pipeline</a> •
  <a href="#capabilities-21-active-tools">21 Tools</a> •
  <a href="#quickstart-local-development">Quickstart</a> •
  <a href="#247-cloud-deployment-free">24/7 Cloud Deploy</a>
</p>

</div>

---

## Why SAHII?

Most AI bots are thin prompt wrappers. **SAHII** is built like a real production personal operating system you message from your phone—with **zero paid LLM lock-in**, **strict security boundaries**, and **explicit human confirmation before any external side effect**.

- **Zero-Cost Multi-Provider LLM Failover**: Automatically fails over across **Google Gemini (`gemini-2.5-flash`)**, **Groq (`openai/gpt-oss-120b`)**, **OpenRouter (`openrouter/free`)**, or local **Ollama** on rate limits (`429`) or outages.
- **Human-in-the-Loop Approval Engine**: Read-only queries run immediately; mutating actions (sending/replying to emails, sharing Drive files, scheduling/cancelling calendar events, creating contacts, moving local files) always show a full preview and wait for explicit **`YES`** / **`NO`** confirmation.
- **Full Google Workspace Integration**: Single unified OAuth 2.0 flow with **Fernet-encrypted tokens** and automatic refresh across **Gmail**, **Google Drive**, **Google Contacts**, and **Google Calendar**.
- **Multimodal Inputs**: Send **voice notes** (transcribed via free Groq `whisper-large-v3-turbo`) or upload **PDF / DOCX / TXT / CSV** documents directly in chat.
- **Persistent Memory & Daily Briefings**: SQLite-backed personal memory (with regex **secret-filtering** so passwords/tokens are never stored), persistent chat history, `/briefing` on demand, and scheduled morning briefings.
- **Secured Admin Dashboard & Audit Trail**: Token-protected web UI (`/admin`) displaying connected services, stored memories, usage stats, and recent tool audit logs.

---

## System Architecture

<div align="center">
  <img src="docs/assets/architecture.svg" alt="SAHII System Architecture Diagram" width="100%" />
</div>

---

## Human-in-the-Loop Safety Flow

<div align="center">
  <img src="docs/assets/approval-flow.svg" alt="SAHII Human-in-the-Loop Safety Pipeline" width="100%" />
</div>

### End-to-End Request Sequence (Voice Note → Tool Execution)

```mermaid
sequenceDiagram
    autonumber
    actor User as User (Telegram / WhatsApp)
    participant GW as FastAPI Gateway
    participant STT as Groq Whisper STT
    participant Orch as Agent Orchestrator
    participant LLM as Multi-LLM Router
    participant Gate as Approval Gate (TTL)
    participant GWS as Google Workspace API
    participant DB as SQLite Audit & Memory

    User->>GW: Sends voice note ("Email Alex the update")
    GW->>GW: Verify allowlist, webhook secret & rate limit
    GW->>STT: Transcribe OGG/OPUS audio
    STT-->>GW: Transcript text
    GW->>Orch: Normalized user turn
    Orch->>DB: Load recent history & personal memory
    Orch->>LLM: Prompt + 21 tool schemas
    LLM-->>Orch: Tool call: contacts_search("Alex") [READ]
    Orch->>GWS: Execute read-only lookup immediately
    GWS-->>Orch: alex@company.com
    Orch->>LLM: Tool result
    LLM-->>Orch: Tool call: gmail_send_email(...) [SENSITIVE]
    Orch->>Gate: Queue pending action (10 min TTL)
    Gate-->>User: Preview To/Subject/Body — Reply YES or NO
    User->>GW: "YES"
    GW->>Gate: Confirm pending action
    Gate->>GWS: Send email via Fernet-decrypted OAuth token
    GWS-->>DB: Log tool execution & outcome
    Gate-->>User: "Email sent to Alex!"
```

### Multi-Provider LLM Failover

```mermaid
flowchart LR
    Req["Orchestrator Turn"] --> P1["1. Google Gemini\n(gemini-2.5-flash)"]
    P1 -- "429 / Timeout / Error" --> P2["2. Groq\n(openai/gpt-oss-120b)"]
    P2 -- "429 / Timeout / Error" --> P3["3. OpenRouter\n(openrouter/free)"]
    P3 -- "Optional Local" --> P4["4. Ollama\n(Local Model)"]
    P1 -- "200 OK" --> Out["Structured Tool Call / Reply"]
    P2 -- "200 OK" --> Out
    P3 -- "200 OK" --> Out
    P4 -- "200 OK" --> Out
```

---

## Capabilities (21 Active Tools)

| Module | Read-Only Tools (Instant) | Sensitive Tools (`YES`/`NO` Approval Required) |
| :--- | :--- | :--- |
| **Gmail** | `gmail_search_emails`, `gmail_read_email` | `gmail_send_email`, `gmail_reply_email`, `gmail_archive_email` |
| **Google Drive** | `drive_search_files`, `drive_read_file` *(Docs, Sheets, Slides, PDF, DOCX, TXT)* | `drive_rename_file`, `drive_share_file` |
| **Google Contacts** | `contacts_search` | `contacts_create` |
| **Google Calendar** | `calendar_list_events`, `calendar_check_availability` | `calendar_create_event`, `calendar_reschedule_event`, `calendar_cancel_event` |
| **Personal Memory** | `memory_list` | `memory_save` *(secret-filtered)*, `memory_delete` |
| **Sandboxed Local Files** | `local_search_files`, `local_read_file` | `local_create_folder`, `local_move_file` |
| **Core Utilities** | `get_current_datetime`, `list_connected_capabilities` | — |

---

## Security & Trust Architecture

- **Fail-Closed Allowlists**: Only explicitly listed Telegram User IDs (`TELEGRAM_ALLOWED_USER_IDS`) or WhatsApp numbers (`WHATSAPP_ALLOWED_NUMBERS`) can interact with SAHII.
- **Webhook Verification**: Verifies Meta `X-Hub-Signature-256` (HMAC-SHA256) and Telegram `X-Telegram-Bot-Api-Secret-Token` headers with constant-time comparison.
- **Encrypted Credentials at Rest**: Google OAuth access & refresh tokens are encrypted with **Fernet (AES-128-CBC + HMAC-SHA256)** before touching disk.
- **Secret-Filtered Memory**: Blocks passwords, OTPs, and API keys (`gsk_`, `AIza`, `sk-`, etc.) from ever being persisted in conversational memory.
- **Sandboxed Local Files**: Local file access is disabled by default and strictly jailed inside `LOCAL_FILES_ROOT` via `Path.resolve().relative_to(...)` to prevent directory traversal.
- **Per-IP Rate Limiting & Audit Logs**: Sliding-window rate limiter on all API endpoints plus full SQLite audit logging of tool calls and approval outcomes.

---

## Quickstart (Local Development)

### 1. Clone & Install
```bash
git clone https://github.com/IshanPandey32/sahii.git
cd sahii
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure Environment
Copy `.env.example` to `.env` and fill in your free-tier keys:
```bash
cp .env.example .env
```
- **LLM Keys**: `GEMINI_API_KEY` (Google AI Studio) and/or `GROQ_API_KEY` (GroqCloud — also powers free Whisper voice notes).
- **Telegram**: `TELEGRAM_BOT_TOKEN` (from `@BotFather`) and `TELEGRAM_ALLOWED_USER_IDS`.
- **Google OAuth**: `GOOGLE_CLIENT_ID` & `GOOGLE_CLIENT_SECRET` (enable Gmail, Drive, People, and Calendar APIs in Google Cloud Console).
- **Admin Dashboard**: `ADMIN_DASHBOARD_TOKEN`.

### 3. Connect Google Workspace & Run
```bash
# One-time browser OAuth (saves encrypted token in data/tokens.enc.json)
python connect_google.py

# Start Telegram Bot (long-polling + Daily Briefing scheduler)
python run_telegram.py

# Or start the FastAPI web server + Admin Dashboard (http://localhost:8000/admin?token=...)
uvicorn app.main:app --port 8000

# Or test locally in terminal
python chat_cli.py
```

---

## 24/7 Cloud Deployment (Free)

SAHII ships with a production `Dockerfile`, `render.yaml`, `set_telegram_webhook.py`, and a complete guide in [`docs/DEPLOY_24_7.md`](docs/DEPLOY_24_7.md) covering:
- **Render / Koyeb (Free Tier)**: Push to GitHub → deploy Docker service → run `python set_telegram_webhook.py https://<your-app>.onrender.com/webhook/telegram` → authorize `/auth/google/start`.
- **Oracle Cloud Always-Free VM**: Always-on Docker container with persistent `data/` volume and scheduled `08:30` daily morning briefings.

---

## Project Structure

```text
sahii/
├── app/
│   ├── agent/          # Multi-provider LLM client, orchestrator, tool registry, SQLite history
│   ├── api/            # FastAPI routes: WhatsApp, Telegram webhook, Google OAuth, Admin UI, Health
│   ├── approvals/      # TTL-backed YES/NO human-in-the-loop approval manager
│   ├── core/           # Typed config, JSON structured logging, HMAC security, audit log, rate limiter
│   ├── integrations/   # Async clients & tools: Google OAuth, Gmail, Drive, Contacts, Calendar, Local Files
│   ├── memory/         # SQLite persistent personal memory with secret-filtering
│   ├── schemas/        # Pydantic schemas for normalized incoming messaging payloads
│   ├── services/       # Telegram bridge, WhatsApp client, Groq Whisper STT, PDF/DOCX extractor, dedup
│   └── workers/        # Daily morning briefing background scheduler
├── docs/
│   ├── assets/         # Hero banner & vector architecture/safety diagrams
│   └── DEPLOY_24_7.md  # 24/7 cloud deployment guide
├── tests/              # 30 automated unit & integration tests across Phases 1–8
├── .github/workflows/  # GitHub Actions CI running the full test suite on every push
├── Dockerfile          # Non-root production container
├── docker-compose.yml  # Local/VM multi-service stack
├── render.yaml         # One-click Render cloud blueprint
├── run_telegram.py     # Local / VM Telegram runner + morning briefing scheduler
├── connect_google.py   # One-command local Google OAuth helper
├── set_telegram_webhook.py # Cloud webhook registration helper
└── chat_cli.py         # Interactive terminal chat for rapid testing
```

---

## Testing

Run the full automated test suite (30 unit & integration tests covering webhooks, LLM failover, encrypted OAuth refresh, Gmail, Drive, Contacts, Calendar, Whisper voice notes, PDF/TXT extraction, path-traversal defense, memory secret-filtering, daily briefings, rate limiting, and Admin UI auth):

```bash
python -m unittest discover -s tests -v
```

---
## Contributors

| Contributor | Role |
| :--- | :--- |
| [**Ishan Pandey**](https://github.com/IshanPandey32) | Creator, Architecture, Deployment & Maintenance |
| [**Google Gemini**](https://gemini.google.com/) | AI Co-Architect & Pair Programmer |
## License

Released under the [MIT License](LICENSE). Built by [Ishan Pandey](https://github.com/IshanPandey32).
