"""Тесты веб-интерфейса, авторизации по коду и удалённых агентов (этапы 6–8 плана)."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.storage import db
from app.storage.models import utcnow
from app.storage.security import hash_secret
from app.tools import REGISTRY, register_all_tools
from app.tools.agents import create_or_rotate_agent, get_remote_metrics, list_agents
from app.web.auth import issue_login_code_for_user
from app.web.server import create_app


@pytest.fixture
def web_client():
    """Асинхронный HTTP-клиент поверх FastAPI-приложения без запуска сокета."""
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://testserver")


def test_all_12_planned_tools_are_registered():
    """Проверяем, что все 12 инструментов из раздела 6 плана зарегистрированы."""
    register_all_tools()
    expected = {
        "get_system_status",
        "list_top_processes",
        "check_website",
        "ping_host",
        "list_agents",
        "get_remote_metrics",
        "get_alerts",
        "create_reminder",
        "schedule_report",
        "list_tasks",
        "cancel_task",
        "run_script",
    }
    assert expected.issubset(REGISTRY.keys())
    assert REGISTRY["run_script"].dangerous is True
    assert REGISTRY["cancel_task"].dangerous is True


async def test_unauthenticated_redirects_and_401(database: str, web_client: httpx.AsyncClient):
    """Без входа браузер отправляется на /login, а API возвращает 401."""
    async with web_client as client:
        r_root = await client.get("/", follow_redirects=False)
        assert r_root.status_code == 302
        assert r_root.headers["location"] == "/login"

        r_dash = await client.get("/dashboard", follow_redirects=False)
        assert r_dash.status_code == 302

        r_login_page = await client.get("/login")
        assert r_login_page.status_code == 200
        assert "NodeGuardian" in r_login_page.text

        assert (await client.get("/api/chat/history")).status_code == 401
        assert (await client.get("/api/metrics/summary")).status_code == 401


async def test_login_code_flow_shared_history_and_one_time_use(
    database: str,
    user,
    web_client: httpx.AsyncClient,
):
    """Сценарий 8 и 9 (раздел 12): вход по коду, общая история с Telegram, одноразовость."""
    # Сообщение пришло из Telegram заранее.
    await db.add_message(user.id, "telegram", "user", "[2026-12-18 12:00]\nПривет из Telegram!")
    await db.add_message(user.id, "telegram", "assistant", [{"type": "text", "text": "Привет! Всё работает."}])

    code = await issue_login_code_for_user(user.id)

    async with web_client as client:
        # Успешный вход по коду.
        resp = await client.post("/api/auth/login", json={"code": code})
        assert resp.status_code == 200
        assert "assistant_session" in resp.cookies

        # Повторное использование того же кода отклоняется (одноразовый!).
        reuse = await client.post("/api/auth/login", json={"code": code})
        assert reuse.status_code == 401

        # Страницы чата и дашборда открываются.
        assert (await client.get("/")).status_code == 200
        assert (await client.get("/dashboard")).status_code == 200

        # История в вебе содержит сообщения из Telegram.
        hist = await client.get("/api/chat/history")
        assert hist.status_code == 200
        msgs = hist.json()["messages"]
        assert len(msgs) == 2
        assert msgs[0]["channel"] == "telegram"
        assert msgs[0]["text"] == "Привет из Telegram!"


async def test_expired_login_code_is_rejected(database: str, user, web_client: httpx.AsyncClient):
    """Сценарий 9 (раздел 12): просроченный код входа отклоняется."""
    expired_code = "654321"
    await db.add_login_code(
        user.id,
        hash_secret(expired_code),
        utcnow() - timedelta(minutes=1),
    )

    async with web_client as client:
        resp = await client.post("/api/auth/login", json={"code": expired_code})
        assert resp.status_code == 401


async def test_web_chat_and_model_switch_api(database: str, user, web_client: httpx.AsyncClient):
    """Веб-чат вызывает handle_message, а /api/model переключает модель на лету."""
    code = await issue_login_code_for_user(user.id)

    async with web_client as client:
        await client.post("/api/auth/login", json={"code": code})

        with patch("app.web.server.handle_message", new=AsyncMock(return_value="CPU: 22%")):
            chat_res = await client.post("/api/chat", json={"text": "Как там сервер?"})
            assert chat_res.status_code == 200
            assert chat_res.json()["reply"] == "CPU: 22%"

        with patch("app.web.server.get_available_models", new=AsyncMock(return_value=["gpt-4o", "claude-sonnet-5-5"])):
            m_list = await client.get("/api/models")
            assert m_list.status_code == 200
            assert m_list.json()["models"] == ["gpt-4o", "claude-sonnet-5-5"]

        sw = await client.post("/api/model", json={"model": "gpt-4o"})
        assert sw.status_code == 200
        assert sw.json()["active"] == "gpt-4o"

        me = await client.get("/api/auth/me")
        assert me.json()["active_model"] == "gpt-4o"


async def test_remote_agent_ingest_security_and_tools(database: str, user, web_client: httpx.AsyncClient):
    """Этап 6: POST /api/metrics отклоняет запросы без токена и принимает с верным токеном."""
    name, raw_token = await create_or_rotate_agent("school-srv")
    assert name == "school-srv"

    # В БД лежит только хэш, не сам токен.
    saved_agent = await db.get_agent("school-srv")
    assert saved_agent is not None
    assert saved_agent.token_hash != raw_token

    payload = {"agent": "school-srv", "cpu": 42.5, "ram": 61.0, "disk": 55.2}

    async with web_client as client:
        # Без токена -> 401.
        assert (await client.post("/api/metrics", json=payload)).status_code == 401
        # Неверный токен -> 401.
        bad = await client.post("/api/metrics", json=payload, headers={"Authorization": "Bearer wrong"})
        assert bad.status_code == 401

        # Верный токен -> 200.
        ok = await client.post("/api/metrics", json=payload, headers={"Authorization": f"Bearer {raw_token}"})
        assert ok.status_code == 200
        assert ok.json()["status"] == "ok"

        # Инструменты ассистента видят удалённый компьютер и его цифры.
        agents_text = await list_agents()
        assert "school-srv" in agents_text and "в сети" in agents_text

        metrics_text = await get_remote_metrics("school-srv", hours=24)
        assert "42.5%" in metrics_text and "61.0%" in metrics_text

        # Дашборд /api/metrics/summary тоже отдаёт данные агента.
        code = await issue_login_code_for_user(user.id)
        await client.post("/api/auth/login", json={"code": code})
        summary = await client.get("/api/metrics/summary?hours=24")
        assert summary.status_code == 200
        body = summary.json()
        assert len(body["agents"]) == 1
        assert body["agents"][0]["name"] == "school-srv"
        assert body["agents"][0]["online"] is True
        assert body["agents"][0]["last"]["cpu"] == 42.5


async def test_web_works_under_subpath_panel(database: str, user):
    """Панель полностью работает под подпутём /panel (reverse proxy на titledneon.ru/panel)."""
    panel_app = create_app(base_path="/panel")
    code = await issue_login_code_for_user(user.id)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=panel_app),
        base_url="https://titledneon.ru",
    ) as client:
        # /panel -> 302 -> /panel/ -> 302 -> /panel/login
        r_bare = await client.get("/panel", follow_redirects=False)
        assert r_bare.status_code == 302 and r_bare.headers["location"] == "/panel/"

        r_root = await client.get("/panel/", follow_redirects=False)
        assert r_root.status_code == 302 and r_root.headers["location"] == "/panel/login"

        r_login_page = await client.get("/panel/login")
        assert r_login_page.status_code == 200
        assert 'href="/panel/static/style.css"' in r_login_page.text
        assert 'content="/panel"' in r_login_page.text

        r_css = await client.get("/panel/static/style.css")
        assert r_css.status_code == 200

        # Вход по коду на /panel/api/auth/login
        r_auth = await client.post("/panel/api/auth/login", json={"code": code})
        assert r_auth.status_code == 200
        assert (await client.get("/panel/")).status_code == 200
        assert (await client.get("/panel/dashboard")).status_code == 200

        # Инкрементальная синхронизация чата (after_id) и бейджи tools_used
        m1 = await db.add_message(user.id, "telegram", "user", "[2026-12-18 14:00]\nСтатус?")
        await db.add_message(
            user.id,
            "telegram",
            "assistant",
            [{"type": "tool_use", "id": "t1", "name": "get_system_status", "input": {}}],
        )
        await db.add_message(
            user.id,
            "telegram",
            "assistant",
            [{"type": "text", "text": "CPU 10%"}],
        )
        sync = await client.get(f"/panel/api/chat/history?after_id={m1.id - 1}")
        assert sync.status_code == 200
        body = sync.json()
        assert body["messages"][-1]["tools_used"] == ["get_system_status"]

        # Удаление задачи с дашборда
        task = await db.add_task(user.id, "watch_site", {"interval_seconds": 60}, {"url": "https://titledneon.ru"})
        r_del = await client.delete(f"/panel/api/tasks/{task.id}")
        assert r_del.status_code == 200


