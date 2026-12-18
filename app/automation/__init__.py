"""Автоматизация: планировщик, правила алертов, ежедневные отчёты и уведомления (этап 5)."""

from app.automation.alerts import AlertManager, alert_manager
from app.automation.notifier import notify_admins, notify_user, set_notifier
from app.automation.reports import build_daily_report_data, generate_daily_report
from app.automation.scheduler import TaskScheduler, scheduler

__all__ = [
    "AlertManager",
    "TaskScheduler",
    "alert_manager",
    "build_daily_report_data",
    "generate_daily_report",
    "notify_admins",
    "notify_user",
    "scheduler",
    "set_notifier",
]
