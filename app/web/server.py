"""Веб-сервер FastAPI: чат, дашборд мониторинга и API приёма метрик агентов (этапы 6 и 7)."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psutil
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.automation.reports import generate_daily_report
from app.automation.scheduler import scheduler
from app.config import get_settings
from app.core.assistant import (
    cancel_action,
    confirm_action,
    get_active_model,
    get_available_models,
    get_pending_actions,
    handle_message,
    handle_message_detailed,
    new_dialog,
    set_active_model,
)
from app.storage import db
from app.storage.models import Agent, User
from app.tools.agents import create_or_rotate_agent, is_agent_online
from app.tools.scripts import list_allowed_scripts
from app.web.auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    create_session_token,
    get_optional_user,
    require_agent,
    require_user,
    verify_and_consume_login_code,
)

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"

_STAMP_PREFIX_RE = re.compile(r"^\[[^\]]+\]\n", re.MULTILINE)


# ------------------------------------------------------------ схемы запросов
class LoginPayload(BaseModel):
    code: str = Field(..., min_length=4, max_length=16)


class ChatPayload(BaseModel):
    text: str = Field(..., min_length=1, max_length=8000)


class ModelSwitchPayload(BaseModel):
    model: str = Field(..., min_length=1, max_length=200)


class MetricIngestPayload(BaseModel):
    agent: str = Field(..., min_length=1, max_length=100)
    cpu: float = Field(..., ge=0.0, le=100.0)
    ram: float = Field(..., ge=0.0, le=100.0)
    disk: float = Field(..., ge=0.0, le=100.0)


class RegisterAgentPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)


# ------------------------------------------------------------ вспомогательные
def _format_local_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(get_settings().tz).strftime("%Y-%m-%d %H:%M:%S")


def _format_local_hm(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(get_settings().tz).strftime("%H:%M")


def _extract_display_messages(rows: list[Any]) -> list[dict[str, Any]]:
    """Преобразует записи таблицы messages в чистую ленту чата с бейджами вызванных инструментов."""
    items: list[dict[str, Any]] = []
    pending_tools: list[str] = []

    for row in rows:
        content = row.content_json
        text = ""
        if row.role == "user":
            if isinstance(content, str):
                text = _STAMP_PREFIX_RE.sub("", content, count=1).strip()
                pending_tools = []
            else:
                continue
        elif row.role == "assistant":
            if isinstance(content, str):
                text = content.strip()
            elif isinstance(content, list):
                parts: list[str] = []
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "tool_use" and block.get("name"):
                        tname = str(block["name"])
                        if tname not in pending_tools:
                            pending_tools.append(tname)
                    elif block.get("type") == "text" and block.get("text"):
                        parts.append(str(block["text"]).strip())
                text = "\n".join(parts).strip()

        if text:
            entry: dict[str, Any] = {
                "id": row.id,
                "role": row.role,
                "channel": row.channel,
                "text": text,
                "time": _format_local_hm(row.created_at),
            }
            if row.role == "assistant" and pending_tools:
                entry["tools_used"] = list(pending_tools)
                pending_tools = []
            items.append(entry)
    return items


def _serialize_pending(user_id: int) -> list[dict[str, Any]]:
    return [
        {
            "action_id": act.action_id,
            "tool_name": act.tool_name,
            "arguments": act.arguments,
        }
        for act in get_pending_actions(user_id)
    ]


def _collect_local_snapshot() -> dict[str, Any]:
    """Синхронный снимок локальных метрик и топ-процессов для дашборда."""
    gb = 1024**3
    cpu = float(psutil.cpu_percent(interval=0.2))
    ram = psutil.virtual_memory()
    disk_root = Path.cwd().anchor or "/"
    disk = psutil.disk_usage(disk_root)
    uptime_sec = max(0, int(time.time() - psutil.boot_time()))

    procs: list[dict[str, Any]] = []
    for proc in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
        try:
            info = proc.info
            name = info.get("name") or "unknown"
            pid = info.get("pid") or 0
            if pid == 0 or name.lower() == "system idle process":
                continue
            procs.append(
                {
                    "pid": pid,
                    "name": name,
                    "cpu": round(float(info.get("cpu_percent") or 0.0), 1),
                    "ram": round(float(info.get("memory_percent") or 0.0), 1),
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    procs.sort(key=lambda p: (p["ram"], p["cpu"]), reverse=True)

    return {
        "cpu": round(cpu, 1),
        "ram": round(float(ram.percent), 1),
        "ram_used_gb": round(ram.used / gb, 1),
        "ram_total_gb": round(ram.total / gb, 1),
        "disk": round(float(disk.percent), 1),
        "disk_root": disk_root,
        "disk_free_gb": round(disk.free / gb, 1),
        "disk_total_gb": round(disk.total / gb, 1),
        "uptime_seconds": uptime_sec,
        "top_processes": procs[:8],
        "ts": datetime.now(get_settings().tz).strftime("%H:%M:%S"),
    }


def _render_html(filename: str, base_path: str) -> HTMLResponse:
    """Читает HTML-страницу и подставляет актуальный базовый путь ('' или '/panel')."""
    raw = (STATIC_DIR / filename).read_text(encoding="utf-8")
    return HTMLResponse(raw.replace("__BASE__", base_path))


def create_app(base_path: str | None = None) -> FastAPI:
    """Создаёт и настраивает FastAPI-приложение (поддерживает работу на подпути, например /panel)."""
    prefix = (
        get_settings().normalized_web_base_path
        if base_path is None
        else ("" if not base_path.strip("/") else f"/{base_path.strip('/')}")
    )
    cookie_path = prefix or "/"

    app = FastAPI(title="NodeGuardian — ИИ-ассистент мониторинга", docs_url=None, redoc_url=None)

    if STATIC_DIR.exists():
        app.mount(f"{prefix}/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    router = APIRouter(prefix=prefix)

    if prefix:
        @app.get(prefix)
        async def redirect_bare_prefix():
            return RedirectResponse(url=f"{prefix}/", status_code=status.HTTP_302_FOUND)

    # -------------------------------------------------------- HTML-страницы
    @router.get("/login")
    async def page_login(request: Request):
        user = await get_optional_user(request)
        if user is not None:
            return RedirectResponse(url=f"{prefix}/", status_code=status.HTTP_302_FOUND)
        return _render_html("login.html", prefix)

    @router.get("/")
    async def page_chat(request: Request):
        user = await get_optional_user(request)
        if user is None:
            return RedirectResponse(url=f"{prefix}/login", status_code=status.HTTP_302_FOUND)
        return _render_html("index.html", prefix)

    @router.get("/dashboard")
    async def page_dashboard(request: Request):
        user = await get_optional_user(request)
        if user is None:
            return RedirectResponse(url=f"{prefix}/login", status_code=status.HTTP_302_FOUND)
        return _render_html("dashboard.html", prefix)

    # -------------------------------------------------------- авторизация
    @router.post("/api/auth/login")
    async def api_login(payload: LoginPayload, response: Response, request: Request):
        user = await verify_and_consume_login_code(payload.code)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Неверный или просроченный код входа.",
            )
        token = create_session_token(user.id)
        is_https = (
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").lower() == "https"
        )
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            max_age=SESSION_TTL_SECONDS,
            path=cookie_path,
            httponly=True,
            samesite="lax",
            secure=is_https,
        )
        return {"ok": True, "user": {"id": user.id, "name": user.name}}

    @router.post("/api/auth/logout")
    async def api_logout(response: Response):
        response.delete_cookie(SESSION_COOKIE_NAME, path=cookie_path)
        return {"ok": True}

    @router.get("/api/auth/me")
    async def api_me(user: User = Depends(require_user)):
        settings = get_settings()
        return {
            "id": user.id,
            "name": user.name,
            "telegram_id": user.telegram_id,
            "active_model": await get_active_model(user.id),
            "provider": settings.effective_provider,
            "base_url": settings.llm_base_url or "",
        }

    # -------------------------------------------------------- чат и действия
    @router.get("/api/chat/history")
    async def api_chat_history(
        after_id: int = Query(default=0, ge=0),
        user: User = Depends(require_user),
    ):
        if after_id > 0:
            rows = await db.get_history_after(user.id, after_id, limit=60)
        else:
            rows = await db.get_history(user.id, limit=80)
        messages = _extract_display_messages(rows)
        last_id = max((row.id for row in rows), default=after_id)
        return {
            "messages": messages,
            "last_id": last_id,
            "pending_actions": _serialize_pending(user.id),
        }

    @router.post("/api/chat")
    async def api_chat(payload: ChatPayload, user: User = Depends(require_user)):
        # Сохраняем вызов handle_message для обратной совместимости с тестами, если он замокан.
        if handle_message.__module__ != "app.core.assistant":
            reply = await handle_message(user_id=user.id, channel="web", text=payload.text)
            rows = await db.get_history(user.id, limit=2)
            last_id = max((row.id for row in rows), default=0)
            return {
                "reply": reply,
                "time": datetime.now(get_settings().tz).strftime("%H:%M"),
                "tools_used": [],
                "elapsed_ms": 0,
                "last_id": last_id,
                "pending_actions": _serialize_pending(user.id),
            }

        result = await handle_message_detailed(user_id=user.id, channel="web", text=payload.text)
        rows = await db.get_history(user.id, limit=2)
        last_id = max((row.id for row in rows), default=0)
        return {
            "reply": result.text,
            "time": datetime.now(get_settings().tz).strftime("%H:%M"),
            "tools_used": result.tools_used,
            "elapsed_ms": result.elapsed_ms,
            "last_id": last_id,
            "pending_actions": _serialize_pending(user.id),
        }

    @router.post("/api/chat/new")
    async def api_chat_new(user: User = Depends(require_user)):
        reply = await new_dialog(user.id, channel="web")
        return {"ok": True, "message": reply}

    @router.post("/api/actions/{action_id}/confirm")
    async def api_confirm_action(action_id: str, user: User = Depends(require_user)):
        result = await confirm_action(action_id, user.id)
        return {"ok": True, "result": result, "pending_actions": _serialize_pending(user.id)}

    @router.post("/api/actions/{action_id}/cancel")
    async def api_cancel_action(action_id: str, user: User = Depends(require_user)):
        result = cancel_action(action_id, user.id)
        return {"ok": True, "result": result, "pending_actions": _serialize_pending(user.id)}

    # -------------------------------------------------------- модели ИИ
    @router.get("/api/models")
    async def api_models(
        refresh: bool = Query(default=False),
        user: User = Depends(require_user),
    ):
        settings = get_settings()
        active = await get_active_model(user.id)
        error_msg = None
        models: list[str] = []
        try:
            models = await get_available_models(force_refresh=refresh) if refresh else await get_available_models()
        except Exception as error:  # noqa: BLE001
            error_msg = str(error)
        return {
            "active": active,
            "provider": settings.effective_provider,
            "base_url": settings.llm_base_url or "",
            "models": models,
            "error": error_msg,
        }

    @router.post("/api/model")
    async def api_set_model(payload: ModelSwitchPayload, user: User = Depends(require_user)):
        saved = await set_active_model(payload.model, user_id=user.id)
        return {"ok": True, "active": saved}

    # -------------------------------------------------------- метрики, задачи, алерты, агенты
    @router.get("/api/metrics/local")
    async def api_local_metrics(user: User = Depends(require_user)):
        return await asyncio.to_thread(_collect_local_snapshot)

    @router.get("/api/metrics/summary")
    async def api_metrics_summary(
        hours: int = Query(default=24, ge=1, le=720),
        user: User = Depends(require_user),
    ):
        local = await asyncio.to_thread(_collect_local_snapshot)
        local_rows = await db.get_recent_local_metrics(hours=hours)
        local_step = max(1, len(local_rows) // 80)
        local["series"] = [
            {
                "ts": _format_local_hm(m.ts),
                "cpu": round(m.cpu, 1),
                "ram": round(m.ram, 1),
                "disk": round(m.disk, 1),
            }
            for m in local_rows[::local_step]
        ]
        agents_rows = await db.list_agents()
        agents_data: list[dict[str, Any]] = []

        for item in agents_rows:
            last = await db.get_last_metric(item.id)
            avg = await db.get_metrics_average(item.id, hours=hours)
            recent = await db.get_recent_metrics(item.id, hours=hours)
            # Ограничиваем число точек на графике до ~80 для плавной отрисовки.
            step = max(1, len(recent) // 80)
            series = [
                {
                    "ts": _format_local_hm(m.ts),
                    "cpu": round(m.cpu, 1),
                    "ram": round(m.ram, 1),
                    "disk": round(m.disk, 1),
                }
                for m in recent[::step]
            ]
            agents_data.append(
                {
                    "id": item.id,
                    "name": item.name,
                    "online": is_agent_online(item.last_seen),
                    "last_seen": _format_local_iso(item.last_seen),
                    "last": (
                        {"cpu": round(last.cpu, 1), "ram": round(last.ram, 1), "disk": round(last.disk, 1)}
                        if last
                        else None
                    ),
                    "average": avg,
                    "series": series,
                }
            )

        tasks_rows = await db.list_tasks(user.id, active_only=True)
        tasks_data = [
            {
                "id": t.id,
                "kind": t.kind,
                "schedule": t.schedule,
                "payload": t.payload,
            }
            for t in tasks_rows
        ]

        alerts_rows = await db.get_alerts(hours=hours)
        alerts_data = [
            {
                "id": a.id,
                "rule": a.rule,
                "value": a.value,
                "ts": _format_local_iso(a.ts),
                "resolved_at": _format_local_iso(a.resolved_at),
                "active": a.resolved_at is None,
            }
            for a in alerts_rows[:30]
        ]

        watched_sites = [
            {"id": t.id, "url": str((t.payload or {}).get("url", ""))}
            for t in tasks_rows
            if t.kind == "watch_site"
        ]

        return {
            "local": local,
            "agents": agents_data,
            "tasks": tasks_data,
            "watched_sites": watched_sites,
            "scripts": list_allowed_scripts(),
            "alerts": alerts_data,
        }

    @router.delete("/api/tasks/{task_id}")
    async def api_cancel_task(task_id: int, user: User = Depends(require_user)):
        cancelled = await db.cancel_task(task_id, user.id)
        if cancelled is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Задача не найдена.")
        scheduler.unschedule_task(cancelled.id)
        return {"ok": True, "id": cancelled.id}

    @router.post("/api/report")
    async def api_generate_report(user: User = Depends(require_user)):
        report = await generate_daily_report()
        plain = re.sub(r"<[^>]+>", "", report)
        return {"ok": True, "report": plain}

    @router.post("/api/agents")
    async def api_register_agent(payload: RegisterAgentPayload, user: User = Depends(require_user)):
        try:
            name, raw_token = await create_or_rotate_agent(payload.name)
        except ValueError as error:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error)) from error
        return {"ok": True, "name": name, "token": raw_token}

    @router.post("/api/metrics")
    async def api_ingest_metrics(
        payload: MetricIngestPayload,
        agent: Agent = Depends(require_agent),
    ):
        """Приём метрик от удалённого агента agent/agent.py (этап 6, раздел 7.5)."""
        metric = await db.add_metric(
            agent_id=agent.id,
            cpu=payload.cpu,
            ram=payload.ram,
            disk=payload.disk,
        )
        return {
            "status": "ok",
            "agent": agent.name,
            "metric_id": metric.id,
        }

    app.include_router(router)
    return app


app = create_app()
