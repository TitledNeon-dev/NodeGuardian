"""Тесты автоматизации: правила алертов, отчёты, планировщик и инструменты задач (этап 5)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.automation.alerts import AlertManager
from app.automation.notifier import set_notifier
from app.automation.reports import generate_daily_report
from app.automation.scheduler import TaskScheduler
from app.config import get_settings
from app.storage import db
from app.storage.models import utcnow
from app.tools.base import current_user_id
from app.tools.tasks import (
    cancel_task,
    create_reminder,
    get_alerts,
    list_tasks,
    parse_when_to_utc,
    schedule_report,
)


def test_parse_when_to_utc_supports_russian_and_iso():
    """Разбор относительного («через 2 минуты») и абсолютного ISO-времени."""
    now = datetime.now(timezone.utc)

    t_min = parse_when_to_utc("через 2 минуты")
    assert 90 <= (t_min - now).total_seconds() <= 150

    t_hour = parse_when_to_utc("+2h")
    assert 7000 <= (t_hour - now).total_seconds() <= 7300

    t_iso = parse_when_to_utc("2027-01-15 10:30")
    assert t_iso.year == 2027 and t_iso.month == 1 and t_iso.day == 15

    with pytest.raises(ValueError):
        parse_when_to_utc("когда-нибудь потом")


async def test_task_tools_lifecycle_and_user_isolation(database: str, user):
    """Инструменты задач создают, показывают и отменяют только свои задачи."""
    other = await db.get_or_create_user(telegram_id=222222222, name="Другой")

    token = current_user_id.set(user.id)
    try:
        r1 = await create_reminder("Выпить воды", "через 5 минут")
        assert "создано" in r1.lower()

        r2 = await schedule_report("08:30", ["пн", "ср", "пт"])
        assert "08:30" in r2
        assert "mon, wed, fri" in r2

        listing = await list_tasks()
        assert "Выпить воды" in listing
        assert "08:30" in listing
    finally:
        current_user_id.reset(token)

    tasks = await db.list_tasks(user.id)
    assert len(tasks) == 2

    # Другой пользователь не может отменить чужую задачу.
    token_other = current_user_id.set(other.id)
    try:
        denied = await cancel_task(tasks[0].id)
        assert "не найдена" in denied.lower()
    finally:
        current_user_id.reset(token_other)

    # Владелец успешно отменяет свою задачу.
    token_owner = current_user_id.set(user.id)
    try:
        ok = await cancel_task(tasks[0].id)
        assert "отменена" in ok.lower()
    finally:
        current_user_id.reset(token_owner)

    assert len(await db.list_tasks(user.id)) == 1


async def test_cpu_alert_triggers_after_5_min_antispam_and_recovery(
    database: str,
    monkeypatch: pytest.MonkeyPatch,
):
    """Сценарий 4 (раздел 12): CPU > 90% 5+ мин -> алерт, антиспам 30 мин, восстановление."""
    monkeypatch.setenv("ALLOWED_TELEGRAM_IDS", "111111111")
    get_settings.cache_clear()

    sent: list[tuple[int, str]] = []

    async def fake_send(tg_id: int, text: str) -> None:
        sent.append((tg_id, text))

    set_notifier(fake_send)
    try:
        mgr = AlertManager(cpu_duration_seconds=300, cooldown_seconds=1800)
        t0 = utcnow()

        # 0 мин: высокий CPU только начался -> алерта ещё нет.
        assert await mgr.check_local_metrics(cpu=95.0, disk=40.0, now=t0) == []
        # 4 мин: всё ещё рано.
        assert await mgr.check_local_metrics(cpu=94.0, disk=40.0, now=t0 + timedelta(minutes=4)) == []
        # 5 мин: срабатывает алерт!
        events = await mgr.check_local_metrics(cpu=96.0, disk=40.0, now=t0 + timedelta(minutes=5))
        assert "cpu_high:fired" in events
        assert len(sent) == 1
        assert "CPU" in sent[0][1]

        # Через 10 мин (меньше 30 мин cooldown): антиспам подавляет повтор.
        assert await mgr.check_local_metrics(cpu=95.0, disk=40.0, now=t0 + timedelta(minutes=10)) == []
        assert len(sent) == 1

        # Нагрузка упала до 30% -> алерт закрывается, приходит сообщение о восстановлении.
        events_rec = await mgr.check_local_metrics(cpu=30.0, disk=40.0, now=t0 + timedelta(minutes=12))
        assert "cpu_high:resolved" in events_rec
        assert len(sent) == 2
        assert "Восстановлено" in sent[1][1]
    finally:
        set_notifier(None)


async def test_agent_offline_alert_and_recovery(database: str, monkeypatch: pytest.MonkeyPatch):
    """Сценарий 5 (раздел 12): агент молчит > 3 мин -> алерт, возвращается -> восстановление."""
    monkeypatch.setenv("ALLOWED_TELEGRAM_IDS", "111111111")
    get_settings.cache_clear()

    sent: list[str] = []

    async def fake_send(_tg_id: int, text: str) -> None:
        sent.append(text)

    set_notifier(fake_send)
    try:
        agent = await db.register_agent("home-pc", "hash123")
        await db.add_metric(agent.id, cpu=15.0, ram=45.0, disk=50.0)

        mgr = AlertManager(agent_offline_seconds=180)
        now = utcnow()

        # Через 1 мин — агент в сети, алертов нет.
        assert await mgr.check_agents(now=now + timedelta(minutes=1)) == []

        # Через 4 мин — агент пропал со связи!
        events = await mgr.check_agents(now=now + timedelta(minutes=4))
        assert "agent_offline:home-pc:fired" in events
        assert any("home-pc" in m for m in sent)

        # История алертов видна через инструмент get_alerts.
        history_text = await get_alerts(hours=24)
        assert "agent_offline" in history_text

        # Агент снова прислал метрику -> восстановление.
        await db.add_metric(agent.id, cpu=10.0, ram=40.0, disk=50.0)
        rec = await mgr.check_agents(now=utcnow())
        assert "agent_offline:home-pc:resolved" in rec
    finally:
        set_notifier(None)


async def test_website_alert_needs_two_consecutive_failures(database: str):
    """Сайт не открылся 2 проверки подряд -> алерт; единичный сбой не шумит."""
    mgr = AlertManager(site_fail_threshold=2)

    fail_client = AsyncMock()
    fail_client.__aenter__.return_value.get = AsyncMock(side_effect=httpx.ConnectError("down"))

    with patch("app.automation.alerts.httpx.AsyncClient", return_value=fail_client):
        assert await mgr.check_websites(["https://school.example.ru"]) == []
        events = await mgr.check_websites(["https://school.example.ru"])
        assert "site_down:https://school.example.ru:fired" in events

    ok_resp = MagicMock(status_code=200)
    ok_client = AsyncMock()
    ok_client.__aenter__.return_value.get = AsyncMock(return_value=ok_resp)

    with patch("app.automation.alerts.httpx.AsyncClient", return_value=ok_client):
        rec = await mgr.check_websites(["https://school.example.ru"])
        assert "site_down:https://school.example.ru:resolved" in rec


async def test_daily_report_works_with_and_without_llm(database: str):
    """Ежедневный отчёт использует быструю модель и умеет работать без LLM."""
    fallback = await generate_daily_report()
    assert "Ежедневный отчёт" in fallback
    assert "CPU:" in fallback

    fake_client = SimpleNamespace(
        messages=SimpleNamespace(
            create=AsyncMock(
                return_value=SimpleNamespace(
                    content=[SimpleNamespace(type="text", text="Сервер работает стабильно, сбоев нет.")]
                )
            )
        )
    )
    smart = await generate_daily_report(client=fake_client)
    assert "Сервер работает стабильно" in smart


async def test_scheduler_restores_tasks_from_db(database: str, user):
    """Планировщик APScheduler восстанавливает активные задачи из SQLite."""
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    t1 = await db.add_task(user.id, "reminder", {"at": future}, {"text": "Бэкап"})
    t2 = await db.add_task(user.id, "report", {"time": "08:00", "days": []}, {"report": "daily"})

    sched = TaskScheduler()
    await sched.start()
    try:
        assert sched.running is True
        assert sched._scheduler is not None
        assert sched._scheduler.get_job(f"task_{t1.id}") is not None
        assert sched._scheduler.get_job(f"task_{t2.id}") is not None

        sched.unschedule_task(t1.id)
        assert sched._scheduler.get_job(f"task_{t1.id}") is None
    finally:
        sched.shutdown()
        assert sched.running is False


async def test_watch_site_unwatch_site_and_daily_backup(database: str, user, tmp_path):
    """Инструменты watch_site/unwatch_site и безопасное резервное копирование SQLite."""
    from app.automation.scheduler import _backup_sqlite_sync
    from app.tools.tasks import unwatch_site, watch_site

    tok = current_user_id.set(user.id)
    try:
        added = await watch_site("titledneon.ru")
        assert "https://titledneon.ru" in added
        dup = await watch_site("https://titledneon.ru")
        assert "уже отслеживается" in dup.lower()
        removed = await unwatch_site("titledneon.ru")
        assert "остановлен" in removed.lower()
    finally:
        current_user_id.reset(tok)

    # Проверяем локальные метрики и горячий бэкап SQLite.
    await db.add_local_metric(cpu=11.5, ram=42.0, disk=25.0)
    recent = await db.get_recent_local_metrics(hours=24)
    assert len(recent) == 1 and recent[0].cpu == 11.5

    backup_dir = tmp_path / "backups"
    db_file = tmp_path / "test.db"
    created = _backup_sqlite_sync(db_file, backup_dir, keep_days=3)
    assert created is not None and created.is_file() and created.stat().st_size > 0

