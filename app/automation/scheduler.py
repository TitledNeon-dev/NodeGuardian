"""Планировщик задач на базе APScheduler (раздел 7.4 плана).

Хранит задачи в SQLite (таблица tasks) и восстанавливает их при каждом запуске.
Также запускает фоновые проверки алертов (раз в минуту), очистку старых метрик
(раз в сутки) и удаление просроченных кодов входа.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psutil
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.automation.alerts import alert_manager
from app.automation.notifier import notify_user
from app.automation.reports import generate_daily_report
from app.config import PROJECT_ROOT, get_settings
from app.storage import db
from app.storage.models import Task, utcnow

logger = logging.getLogger(__name__)


def _job_id(task_id: int) -> str:
    return f"task_{task_id}"


async def _run_reminder_job(task_id: int, user_id: int, text: str) -> None:
    """Срабатывание одноразового напоминания."""
    logger.info("Сработало напоминание task_id=%s для user_id=%s", task_id, user_id)
    await notify_user(user_id, f"⏰ <b>Напоминание</b>\n{text}")
    await db.cancel_task(task_id, user_id)


async def _run_report_job(user_id: int) -> None:
    """Срабатывание регулярного отчёта по расписанию."""
    logger.info("Формирование регулярного отчёта для user_id=%s", user_id)
    report = await generate_daily_report()
    await notify_user(user_id, report)


def _sample_local_metrics() -> tuple[float, float, float]:
    """Синхронный замер CPU, RAM и диска локального сервера."""
    cpu = float(psutil.cpu_percent(interval=0.2))
    ram = float(psutil.virtual_memory().percent)
    disk_root = Path.cwd().anchor or "/"
    disk = float(psutil.disk_usage(disk_root).percent)
    return round(cpu, 1), round(ram, 1), round(disk, 1)


async def record_local_metric() -> None:
    """Записывает замер локального сервера в таблицу local_metrics (для графиков)."""
    try:
        cpu, ram, disk = await asyncio.to_thread(_sample_local_metrics)
        await db.add_local_metric(cpu=cpu, ram=ram, disk=disk)
    except Exception:  # noqa: BLE001
        logger.exception("Ошибка при записи локальных метрик")


def _backup_sqlite_sync(source_path: Path, backup_dir: Path, keep_days: int = 7) -> Path | None:
    """Безопасное горячее резервное копирование SQLite через sqlite3.backup()."""
    if not source_path.is_file():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    dest = backup_dir / f"assistant_{stamp}.db"

    with sqlite3.connect(source_path) as src, sqlite3.connect(dest) as dst:
        src.backup(dst)

    # Удаляем старые бэкапы, оставляя последние keep_days штук.
    backups = sorted(backup_dir.glob("assistant_*.db"), reverse=True)
    for old in backups[keep_days:]:
        old.unlink(missing_ok=True)
    return dest


async def run_daily_backup() -> Path | None:
    """Выполняет суточное резервное копирование БД SQLite (раздел 13.2 плана)."""
    source = db._sqlite_path(get_settings().database_url)
    if source is None:
        return None
    backup_dir = PROJECT_ROOT / "data" / "backups"
    try:
        dest = await asyncio.to_thread(_backup_sqlite_sync, source, backup_dir)
        if dest is not None:
            logger.info("Создана резервная копия БД: %s", dest.name)
        return dest
    except Exception:  # noqa: BLE001
        logger.exception("Ошибка при создании резервной копии БД")
        return None


async def _run_alerts_job() -> None:
    """Периодическая запись локальных метрик и проверка всех правил алертов."""
    await record_local_metric()
    try:
        await alert_manager.check_all()
    except Exception:  # noqa: BLE001
        logger.exception("Ошибка при проверке правил алертов")


async def _run_maintenance_job() -> None:
    """Удаление метрик старше 30 дней и просроченных кодов входа."""
    purged_metrics = await db.purge_old_metrics()
    purged_codes = await db.purge_expired_login_codes()
    if purged_metrics or purged_codes:
        logger.info(
            "Обслуживание БД: удалено метрик=%s, кодов входа=%s",
            purged_metrics,
            purged_codes,
        )


class TaskScheduler:
    """Обёртка над AsyncIOScheduler с восстановлением задач из SQLite."""

    def __init__(self) -> None:
        self._scheduler: AsyncIOScheduler | None = None

    @property
    def running(self) -> bool:
        return bool(self._scheduler and self._scheduler.running)

    async def start(self) -> None:
        """Запускает планировщик, восстанавливает задачи из БД и вешает фоновые проверки."""
        if self.running:
            return

        settings = get_settings()
        self._scheduler = AsyncIOScheduler(timezone=settings.tz)
        self._scheduler.start()

        # Системные фоновые задания.
        self._scheduler.add_job(
            _run_alerts_job,
            trigger=IntervalTrigger(seconds=60),
            id="sys_alerts",
            replace_existing=True,
        )
        self._scheduler.add_job(
            _run_maintenance_job,
            trigger=IntervalTrigger(minutes=15),
            id="sys_maintenance",
            replace_existing=True,
        )
        self._scheduler.add_job(
            run_daily_backup,
            trigger=CronTrigger(hour=3, minute=30, timezone=settings.tz),
            id="sys_daily_backup",
            replace_existing=True,
        )

        # Записываем начальную точку локальных метрик при старте.
        await record_local_metric()

        # Восстанавливаем все активные пользовательские задачи из SQLite.
        tasks = await db.get_active_tasks()
        restored = 0
        for task in tasks:
            if await self.schedule_task(task):
                restored += 1

        logger.info("Планировщик запущен: восстановлено задач — %s", restored)

    async def schedule_task(self, task: Task) -> bool:
        """Добавляет задачу из БД в активный планировщик."""
        if not self.running or self._scheduler is None:
            return False

        schedule = task.schedule or {}

        if task.kind == "reminder":
            at_raw = schedule.get("at")
            if not at_raw:
                return False
            try:
                run_dt = datetime.fromisoformat(str(at_raw))
            except ValueError:
                return False
            if run_dt.tzinfo is None:
                run_dt = run_dt.replace(tzinfo=timezone.utc)

            now_utc = datetime.now(timezone.utc)
            if run_dt < now_utc - timedelta(minutes=10):
                # Слишком старое пропущенное напоминание — деактивируем.
                await db.cancel_task(task.id, task.user_id)
                return False
            if run_dt <= now_utc:
                run_dt = now_utc + timedelta(seconds=2)

            text = str((task.payload or {}).get("text", "Напоминание"))
            self._scheduler.add_job(
                _run_reminder_job,
                trigger=DateTrigger(run_date=run_dt),
                args=[task.id, task.user_id, text],
                id=_job_id(task.id),
                replace_existing=True,
            )
            return True

        if task.kind == "report":
            time_str = str(schedule.get("time", "08:00"))
            parts = time_str.split(":")
            if len(parts) != 2:
                return False
            hour, minute = int(parts[0]), int(parts[1])
            days = schedule.get("days")
            day_of_week = ",".join(days) if isinstance(days, list) and days else "*"

            self._scheduler.add_job(
                _run_report_job,
                trigger=CronTrigger(
                    hour=hour,
                    minute=minute,
                    day_of_week=day_of_week,
                    timezone=get_settings().tz,
                ),
                args=[task.user_id],
                id=_job_id(task.id),
                replace_existing=True,
            )
            return True

        return False

    def unschedule_task(self, task_id: int) -> None:
        """Удаляет задачу из планировщика (если она там есть)."""
        if self._scheduler is None:
            return
        job_id = _job_id(task_id)
        if self._scheduler.get_job(job_id) is not None:
            self._scheduler.remove_job(job_id)

    def shutdown(self) -> None:
        """Корректно останавливает планировщик."""
        if self._scheduler is not None and self._scheduler.running:
            self._scheduler.shutdown(wait=False)
            logger.info("Планировщик остановлен")
        self._scheduler = None


scheduler = TaskScheduler()
