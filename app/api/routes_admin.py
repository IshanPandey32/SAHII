"""Lightweight secured Admin Dashboard & JSON management APIs for SAHII."""

from __future__ import annotations

import hmac
import html
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse

router = APIRouter(prefix="/admin", tags=["admin"])


def _verify_admin_token(request: Request, token_query: Optional[str]) -> None:
    expected = request.app.state.settings.admin_dashboard_token
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin dashboard is disabled. Set ADMIN_DASHBOARD_TOKEN in .env to enable.",
        )
    auth_header = request.headers.get("Authorization", "")
    provided = (
        auth_header[7:].strip()
        if auth_header.startswith("Bearer ")
        else (token_query or "").strip()
    )
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing admin dashboard token.",
        )


@router.get("/api/overview")
async def admin_overview(
    request: Request,
    token: Optional[str] = Query(default=None),
) -> dict:
    _verify_admin_token(request, token)
    cfg = request.app.state.settings
    user_id = cfg.primary_user_id
    return {
        "service": cfg.app_name,
        "environment": cfg.app_env,
        "primary_user_id": user_id,
        "integrations": {
            "google_oauth_connected": request.app.state.google_auth.is_connected(user_id),
            "telegram_configured": bool(cfg.telegram_bot_token),
            "whatsapp_configured": bool(cfg.whatsapp_access_token and cfg.whatsapp_phone_number_id),
            "llm_providers": request.app.state.llm_client.configured_providers,
            "voice_stt_enabled": bool(cfg.stt_api_key or cfg.groq_api_key),
            "local_files_enabled": bool(cfg.local_files_root),
            "daily_briefing_time": cfg.daily_briefing_time or "on-demand",
        },
        "active_tools": [t.name for t in request.app.state.tool_registry.list_tools()],
        "audit_stats": request.app.state.audit_log.summary_stats(),
    }


@router.get("/api/audit")
async def admin_audit_logs(
    request: Request,
    limit: int = Query(default=40, ge=1, le=200),
    token: Optional[str] = Query(default=None),
) -> dict:
    _verify_admin_token(request, token)
    return {"logs": request.app.state.audit_log.list_recent(limit=limit)}


@router.get("/api/memories")
async def admin_list_memories(
    request: Request,
    token: Optional[str] = Query(default=None),
) -> dict:
    _verify_admin_token(request, token)
    user_id = request.app.state.settings.primary_user_id
    return {"memories": request.app.state.memory_store.list_memories(user_id)}


@router.delete("/api/memories/{key}")
async def admin_delete_memory(
    key: str,
    request: Request,
    token: Optional[str] = Query(default=None),
) -> dict:
    _verify_admin_token(request, token)
    user_id = request.app.state.settings.primary_user_id
    deleted = request.app.state.memory_store.delete_memory(user_id, key)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Memory '{key}' not found.")
    return {"deleted": True, "key": key}


@router.get("", response_class=HTMLResponse)
async def admin_dashboard_page(
    request: Request,
    token: Optional[str] = Query(default=None),
) -> HTMLResponse:
    """Serve a clean, lightweight HTML administration dashboard."""
    _verify_admin_token(request, token)
    cfg = request.app.state.settings
    user_id = cfg.primary_user_id

    google_ok = request.app.state.google_auth.is_connected(user_id)
    providers = ", ".join(request.app.state.llm_client.configured_providers) or "None"
    stats = request.app.state.audit_log.summary_stats()
    memories = request.app.state.memory_store.list_memories(user_id)
    logs = request.app.state.audit_log.list_recent(limit=25)
    tools = [t.name for t in request.app.state.tool_registry.list_tools()]

    def badge(ok: bool, yes: str = "Connected", no: str = "Not Connected") -> str:
        color = "#15803d" if ok else "#b91c1c"
        bg = "#dcfce7" if ok else "#fee2e2"
        label = yes if ok else no
        return f"<span style='background:{bg};color:{color};padding:3px 10px;border-radius:12px;font-size:12px;font-weight:600;'>{label}</span>"

    mem_rows = "".join(
        f"<tr><td>{html.escape(m['category'])}</td>"
        f"<td><code>{html.escape(m['key'])}</code></td>"
        f"<td>{html.escape(m['value'])}</td></tr>"
        for m in memories
    ) or "<tr><td colspan='3' style='color:#64748b;'>No personal memories saved yet.</td></tr>"

    log_rows = "".join(
        f"<tr><td>{html.escape(l['timestamp'][:19])}</td>"
        f"<td><code>{html.escape(l['action'])}</code></td>"
        f"<td>{html.escape(l['status'])}</td>"
        f"<td>{html.escape(l['detail'])}</td></tr>"
        for l in logs
    ) or "<tr><td colspan='4' style='color:#64748b;'>No activity logged yet.</td></tr>"

    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>SAHII Admin Dashboard</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background:#f8fafc; color:#0f172a; margin:0; padding:24px; }}
  .wrap {{ max-width: 1020px; margin: 0 auto; }}
  h1 {{ margin: 0 0 6px; font-size: 26px; }}
  .sub {{ color: #475569; margin: 0 0 24px; font-size: 14px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; margin-bottom: 22px; }}
  .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 16px; box-shadow: 0 1px 2px rgba(0,0,0,0.03); }}
  .card h2 {{ margin: 0 0 12px; font-size: 16px; }}
  .stat {{ font-size: 28px; font-weight: 700; margin: 4px 0; }}
  .row {{ display: flex; justify-content: space-between; align-items: center; padding: 6px 0; border-bottom: 1px solid #f1f5f9; font-size: 14px; }}
  .row:last-child {{ border-bottom: none; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #e2e8f0; }}
  th {{ background: #f8fafc; color: #475569; font-weight: 600; }}
  code {{ background: #f1f5f9; padding: 2px 5px; border-radius: 4px; font-size: 12px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>SAHII Admin Dashboard</h1>
  <p class="sub">Personal AI Assistant Control Panel &middot; User: <code>{html.escape(user_id)}</code> &middot; Active Tools: {len(tools)}</p>

  <div class="grid">
    <div class="card"><div class="sub" style="margin:0;">Total Logged Actions</div><div class="stat">{stats['total']}</div></div>
    <div class="card"><div class="sub" style="margin:0;">Succeeded</div><div class="stat" style="color:#15803d;">{stats['success']}</div></div>
    <div class="card"><div class="sub" style="margin:0;">Cancelled</div><div class="stat" style="color:#b45309;">{stats['cancelled']}</div></div>
    <div class="card"><div class="sub" style="margin:0;">Failed</div><div class="stat" style="color:#b91c1c;">{stats['failed']}</div></div>
  </div>

  <div class="card" style="margin-bottom:20px;">
    <h2>Connected Services &amp; Configuration</h2>
    <div class="row"><span>Google Workspace (Gmail / Drive / Contacts / Calendar)</span>{badge(google_ok)}</div>
    <div class="row"><span>Telegram Bot</span>{badge(bool(cfg.telegram_bot_token), "Configured", "Disabled")}</div>
    <div class="row"><span>WhatsApp Cloud API</span>{badge(bool(cfg.whatsapp_access_token and cfg.whatsapp_phone_number_id), "Configured", "Disabled")}</div>
    <div class="row"><span>LLM Provider Chain</span><code>{html.escape(providers)}</code></div>
    <div class="row"><span>Voice Notes (Whisper STT)</span>{badge(bool(cfg.stt_api_key or cfg.groq_api_key), "Enabled", "Disabled")}</div>
    <div class="row"><span>Daily Briefing</span><code>{html.escape(cfg.daily_briefing_time or "On-demand (/briefing)")}</code></div>
  </div>

  <div class="card" style="margin-bottom:20px;">
    <h2>Personal Memory ({len(memories)})</h2>
    <table><thead><tr><th>Category</th><th>Key</th><th>Value</th></tr></thead><tbody>{mem_rows}</tbody></table>
  </div>

  <div class="card">
    <h2>Recent Audit &amp; Activity Logs</h2>
    <table><thead><tr><th>UTC Time</th><th>Action</th><th>Status</th><th>Detail</th></tr></thead><tbody>{log_rows}</tbody></table>
  </div>
</div>
</body>
</html>"""
    return HTMLResponse(content=page)
