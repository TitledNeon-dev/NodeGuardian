"""Инструменты автоматизации: напоминания, отчёты, задачи и история алертов (этап 5 плана)."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from app.automation.scheduler import scheduler
from app.config import get_settings
from app.storage import db
from app.tools.base import Tool, current_user_id, register
from app.tools.network import _normalize_url

_DAY_MAP = {
    "mon": "mon", "пн": "mon", "понедельник": "mon",
    "tue": "tue", "вт": "tue", "вторник": "tue",
    "wed": "wed", "ср": "wed", "среда": "wed",
    "thu": "thu", "чт": "thu", "четверг": "thu",
    "fri": "fri", "пт": "fri", "пятница": "fri",
    "sat": "sat", "сб": "sat", "суббота": "sat",
    "sun": "sun", "вс": "sun", "воскресенье": "sun",
}

_REL_RE = re.compile(
    r"^(?:через\s+|in\s+|\+)?(\d+)\s*"
    r"(с|сек|секунд\w*|s|sec\w*|м|мин|минут\w*|m|min\w*|ч|час\w*|h|hour\w*|д|дн\w*|ден\w*|d|day\w*)$",
    re.IGNORECASE,
)


def parse_when_to_utc(when: str) -> datetime:
    """Разбирает время напоминания в UTC.

    Поддерживает:
      • ISO-формат: '2026-12-17T23:00' или '2026-12-17 23:00' (в часовом поясе TIMEZONE);
      • относительное время: 'через 2 минуты', 'через 2 часа', '+15m', 'in 1 hour';
      • время сегодня/завтра: '18:30', 'завтра в 09:00'.
    """
    raw = when.strip()
    if not raw:
        raise ValueError("Не указано время напоминания.")

    tz = get_settings().tz
    now_local = datetime.now(tz)

    # 1. Относительное время («через 2 минуты», «+10m», «in 2 hours»).
    match = _REL_RE.match(raw)
    if match:
        amount = int(match.group(1))
        unit = match.group(2).lower()
        if unit.startswith(("с", "s")):
            delta = timedelta(seconds=amount)
        elif unit.startswith(("м", "m")):
            delta = timedelta(minutes=amount)
        elif unit.startswith(("ч", "h")):
            delta = timedelta(hours=amount)
        else:
            delta = timedelta(days=amount)
        return (now_local + delta).astimezone(timezone.utc)

    # 2. «завтра в HH:MM» или просто «HH:MM».
    hm_match = re.match(r"^(?:(завтра)\s+)?(?:в\s+)?(\d{1,2}):(\d{2})$", raw, re.IGNORECASE)
    if hm_match:
        tomorrow = bool(hm_match.group(1))
        hour, minute = int(hm_match.group(2)), int(hm_match.group(3))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError(f"Некорректное время: {raw!r}.")
        target = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if tomorrow or target <= now_local:
            target += timedelta(days=1)
        return target.astimezone(timezone.utc)

    # 3. ISO-дата/время.
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(
            f"Не удалось разобрать время «{raw}». Укажите формат YYYY-MM-DD HH:MM или «через 10 минут»."
        ) from error

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return parsed.astimezone(timezone.utc)


def _format_local(dt: datetime) -> str:
    """Форматирует UTC datetime в локальном часовом поясе."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(get_settings().tz).strftime("%Y-%m-%d %H:%M")


async def create_reminder(text: str, when: str) -> str:
    """Создаёт напоминание на указанное время."""
    user_id = current_user_id.get()
    if user_id is None:
        return "Ошибка: не удалось определить пользователя для создания напоминания."
    cleaned_text = text.strip()
    if not cleaned_text:
        return "Ошибка: текст напоминания не может быть пустым."

    try:
        run_utc = parse_when_to_utc(when)
    except ValueError as error:
        return f"Ошибка: {error}"

    if run_utc <= datetime.now(timezone.utc) - timedelta(seconds=5):
        return "Ошибка: указанное время уже в прошлом."

    task = await db.add_task(
        user_id=user_id,
        kind="reminder",
        schedule={"at": run_utc.isoformat()},
        payload={"text": cleaned_text},
    )
    await scheduler.schedule_task(task)
    return f"Напоминание #{task.id} создано на {_format_local(run_utc)}: «{cleaned_text}»."


async def schedule_report(time: str, days: list[str] | None = None) -> str:
    """Создаёт задачу регулярного отчёта по расписанию."""
    user_id = current_user_id.get()
    if user_id is None:
        return "Ошибка: не удалось определить пользователя для настройки отчёта."

    match = re.match(r"^(\d{1,2}):(\d{2})$", time.strip())
    if not match:
        return "Ошибка: время должно быть в формате HH:MM (например, 08:00)."
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return "Ошибка: некорректные часы или минуты."
    normalized_time = f"{hour:02d}:{minute:02d}"

    normalized_days: list[str] = []
    if days:
        for item in days:
            key = item.strip().lower()
            if key in ("daily", "ежедневно", "каждый день", "*"):
                normalized_days = []
                break
            mapped = _DAY_MAP.get(key)
            if mapped is None:
                return f"Ошибка: неизвестный день недели «{item}»."
            if mapped not in normalized_days:
                normalized_days.append(mapped)

    task = await db.add_task(
        user_id=user_id,
        kind="report",
        schedule={"time": normalized_time, "days": normalized_days},
        payload={"report": "daily"},
    )
    await scheduler.schedule_task(task)
    days_label = ", ".join(normalized_days) if normalized_days else "ежедневно"
    return f"Регулярный отчёт #{task.id} запланирован на {normalized_time} ({days_label})."


async def list_tasks() -> str:
    """Возвращает все активные задачи и напоминания пользователя."""
    user_id = current_user_id.get()
    if user_id is None:
        return "Ошибка: не удалось определить пользователя."

    tasks = await db.list_tasks(user_id, active_only=True)
    if not tasks:
        return "Активных задач и напоминаний нет."

    lines = [f"Активные задачи ({len(tasks)}):"]
    for task in tasks:
        sched = task.schedule or {}
        payload = task.payload or {}
        if task.kind == "reminder":
            at_raw = sched.get("at", "")
            try:
                when_str = _format_local(datetime.fromisoformat(str(at_raw)))
            except ValueError:
                when_str = str(at_raw)
            lines.append(f"• #{task.id} [напоминание] {when_str} — {payload.get('text', '')}")
        elif task.kind == "report":
            days = sched.get("days")
            days_str = ", ".join(days) if days else "ежедневно"
            lines.append(f"• #{task.id} [отчёт] в {sched.get('time', '08:00')} ({days_str})")
        elif task.kind == "watch_site":
            lines.append(f"• #{task.id} [мониторинг сайта] {payload.get('url', '')}")
        else:
            lines.append(f"• #{task.id} [{task.kind}] {payload}")
    return "\n".join(lines)


async def watch_site(url: str) -> str:
    """Добавляет сайт в постоянный мониторинг доступности (алерт при 2 сбоях подряд)."""
    user_id = current_user_id.get()
    if user_id is None:
        return "Ошибка: не удалось определить пользователя."

    try:
        target = _normalize_url(url)
    except ValueError as error:
        return f"Ошибка: {error}"

    existing = await db.list_tasks(user_id, active_only=True)
    for task in existing:
        if task.kind == "watch_site" and (task.payload or {}).get("url") == target:
            return f"Сайт {target} уже отслеживается (задача #{task.id})."

    task = await db.add_task(
        user_id=user_id,
        kind="watch_site",
        schedule={"interval_seconds": 60},
        payload={"url": target},
    )
    return (
        f"Сайт {target} добавлен в мониторинг (задача #{task.id}). "
        "Проверяется раз в минуту; при 2 сбоях подряд придёт предупреждение."
    )


async def unwatch_site(url: str) -> str:
    """Убирает сайт из постоянного мониторинга доступности."""
    user_id = current_user_id.get()
    if user_id is None:
        return "Ошибка: не удалось определить пользователя."

    try:
        target = _normalize_url(url)
    except ValueError as error:
        return f"Ошибка: {error}"

    existing = await db.list_tasks(user_id, active_only=True)
    for task in existing:
        if task.kind == "watch_site" and (task.payload or {}).get("url") == target:
            await db.cancel_task(task.id, user_id)
            return f"Мониторинг сайта {target} остановлен (задача #{task.id})."
    return f"Сайт {target} не найден в списке отслеживаемых."


async def cancel_task(task_id: int) -> str:
    """Отменяет задачу пользователя по её номеру (требует подтверждения)."""
    user_id = current_user_id.get()
    if user_id is None:
        return "Ошибка: не удалось определить пользователя."

    cancelled = await db.cancel_task(int(task_id), user_id)
    if cancelled is None:
        return f"Задача #{task_id} не найдена или принадлежит другому пользователю."

    scheduler.unschedule_task(cancelled.id)
    return f"Задача #{cancelled.id} ({cancelled.kind}) отменена."


async def get_alerts(hours: int = 24) -> str:
    """Возвращает историю предупреждений за последние hours часов."""
    safe_hours = max(1, min(int(hours), 24 * 30))
    alerts = await db.get_alerts(hours=safe_hours)
    if not alerts:
        return f"За последние {safe_hours} ч. предупреждений не было."

    lines = [f"Предупреждения за последние {safe_hours} ч. ({len(alerts)}):"]
    for item in alerts[:20]:
        ts_str = _format_local(item.ts)
        status = "решён" if item.resolved_at is not None else "активен"
        lines.append(f"• [{ts_str}] {item.rule} ({status}): {item.value}")
    return "\n".join(lines)


def register_task_tools() -> None:
    """Регистрирует инструменты задач, напоминаний, отчётов и алертов."""
    register(
        Tool(
            name="create_reminder",
            description=(
                "Создаёт одноразовое напоминание пользователю на конкретное время. "
                "Вызывай, когда пользователь просит напомнить о чём-то."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Текст напоминания."},
                    "when": {
                        "type": "string",
                        "description": (
                            "Когда напомнить: ISO-время (YYYY-MM-DD HH:MM) или "
                            "относительно (например, 'через 2 часа', 'через 5 минут', '18:30')."
                        ),
                    },
                },
                "required": ["text", "when"],
                "additionalProperties": False,
            },
            handler=create_reminder,
        )
    )
    register(
        Tool(
            name="schedule_report",
            description=(
                "Настраивает регулярную отправку ежедневного отчёта о состоянии серверов. "
                "Вызывай, когда пользователь просит присылать отчёт по расписанию."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "time": {
                        "type": "string",
                        "description": "Время отправки в формате HH:MM, например '08:00'.",
                    },
                    "days": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Дни недели (mon..sun или пн..вс). Пустой список = каждый день.",
                    },
                },
                "required": ["time"],
                "additionalProperties": False,
            },
            handler=schedule_report,
        )
    )
    register(
        Tool(
            name="list_tasks",
            description=(
                "Показывает все активные напоминания и регулярные задачи пользователя. "
                "Вызывай, когда спрашивают о текущих задачах или напоминаниях."
            ),
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            handler=list_tasks,
        )
    )
    register(
        Tool(
            name="cancel_task",
            description=(
                "Отменяет задачу или напоминание по ID. Опасное действие: выполняется "
                "только после подтверждения пользователем."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "task_id": {"type": "integer", "description": "Номер задачи из list_tasks."}
                },
                "required": ["task_id"],
                "additionalProperties": False,
            },
            handler=cancel_task,
            dangerous=True,
        )
    )
    register(
        Tool(
            name="get_alerts",
            description=(
                "Возвращает историю автоматических предупреждений (алертов) о перегрузках, "
                "диске, сайтах и агентах за указанное число часов."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "hours": {
                        "type": "integer",
                        "description": "За сколько последних часов показать историю (по умолчанию 24).",
                        "minimum": 1,
                        "maximum": 720,
                    }
                },
                "additionalProperties": False,
            },
            handler=get_alerts,
        )
    )
    register(
        Tool(
            name="watch_site",
            description=(
                "Добавляет сайт в постоянный автоматический мониторинг доступности (проверка каждую минуту, "
                "алерт при 2 сбоях подряд и уведомление о восстановлении). Вызывай, когда просят «следить за сайтом»."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Адрес сайта, например https://titledneon.ru или school79.ru.",
                    }
                },
                "required": ["url"],
                "additionalProperties": False,
            },
            handler=watch_site,
        )
    )
    register(
        Tool(
            name="unwatch_site",
            description="Убирает сайт из постоянного автоматического мониторинга.",
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Адрес отслеживаемого сайта."}
                },
                "required": ["url"],
                "additionalProperties": False,
            },
            handler=unwatch_site,
        )
    )


register_task_tools()
