"""Обработчики команд, сообщений и кнопок Telegram-бота (этап 4 + нативный стриминг).

Особенности:
  • белый список ALLOWED_TELEGRAM_IDS на уровне middleware;
  • нативная анимация печатания Telegram Bot API (`sendMessageDraft`) — текст
    плавно появляется в реальном времени без редактирования сообщений и без
    пометки "(изменено)";
  • цветные inline-кнопки Bot API (`style="primary"|"success"|"danger"`) и
    кнопка копирования кода в одно касание (`CopyTextButton`);
  • команды /start, /help, /status, /model, /tasks, /alerts, /login, /new.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import secrets
import time
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import psutil
from aiogram import BaseMiddleware, F, Router
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message, TelegramObject

from app.automation.reports import generate_daily_report
from app.automation.scheduler import scheduler
from app.bot.keyboards import (
    confirm_action_keyboard,
    login_code_keyboard,
    main_menu_keyboard,
    models_keyboard,
    status_keyboard,
    tasks_keyboard,
)
from app.config import get_settings
from app.core.assistant import (
    NotAllowedError,
    cancel_action,
    confirm_action,
    get_active_model,
    get_available_models,
    get_pending_actions,
    handle_message_detailed,
    new_dialog,
    set_active_model,
)
from app.storage import db
from app.storage.models import utcnow
from app.storage.security import generate_login_code, hash_secret
from app.tools import REGISTRY
from app.tools.agents import is_agent_online
from app.tools.system_status import list_top_processes

logger = logging.getLogger(__name__)

router = Router(name="assistant")

_models_cache: dict[int, list[str]] = {}

_MAX_TG_LENGTH = 4000
_LOGIN_CODE_TTL_MINUTES = 5
_DRAFT_THROTTLE_SECONDS = 0.22

# Понятные подписи для нативного стриминга, пока модель вызывает инструмент.
_TOOL_LABELS: dict[str, str] = {
    "get_system_status": "⚡ Снимаю метрики CPU, RAM и диска…",
    "list_top_processes": "🔥 Анализирую самые тяжёлые процессы…",
    "check_website": "🌐 Проверяю доступность сайта…",
    "ping_host": "📡 Выполняю сетевой ping…",
    "list_agents": "🖥 Проверяю удалённые компьютеры…",
    "get_remote_metrics": "📊 Читаю метрики удалённого ПК…",
    "get_alerts": "🚨 Читаю историю предупреждений…",
    "create_reminder": "⏰ Создаю напоминание…",
    "schedule_report": "📅 Настраиваю расписание отчёта…",
    "list_tasks": "📋 Загружаю активные задачи…",
    "cancel_task": "⚠️ Готовлю подтверждение отмены задачи…",
    "run_script": "⚠️ Готовлю подтверждение запуска скрипта…",
    "watch_site": "👁 Добавляю сайт в постоянный мониторинг…",
    "unwatch_site": "👁 Останавливаю мониторинг сайта…",
}


# ---------------------------------------------- middleware белого списка
class AllowListMiddleware(BaseMiddleware):
    """Пускает к боту только Telegram ID из ALLOWED_TELEGRAM_IDS (раздел 9 плана)."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        tg_user = data.get("event_from_user")
        tg_id = tg_user.id if tg_user is not None else None
        if not get_settings().is_allowed(tg_id):
            logger.warning("Попытка доступа с неразрешённого Telegram ID: %s", tg_id)
            if isinstance(event, Message):
                await event.answer("⛔ Доступ закрыт.")
            elif isinstance(event, CallbackQuery):
                await event.answer("⛔ Доступ закрыт.", show_alert=True)
            return None
        return await handler(event, data)


# ---------------------------------------------- форматирование карточек
def _progress_bar(percent: float, width: int = 10) -> str:
    clamped = max(0.0, min(100.0, percent))
    filled = round((clamped / 100.0) * width)
    return "█" * filled + "░" * (width - filled)


def _metric_dot(percent: float) -> str:
    if percent >= 90:
        return "🔴"
    if percent >= 70:
        return "🟡"
    return "🟢"


def _format_uptime(seconds: float) -> str:
    total_minutes = max(0, int(seconds // 60))
    days, rem = divmod(total_minutes, 24 * 60)
    hours, minutes = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}д")
    if hours or days:
        parts.append(f"{hours}ч")
    parts.append(f"{minutes}м")
    return " ".join(parts)


def markdown_to_tg_html(text: str) -> str:
    """Аккуратно переводит базовый Markdown ответа модели в безопасный Telegram HTML."""
    code_blocks: list[str] = []

    def _store_fenced(match: re.Match[str]) -> str:
        code = html.escape(match.group(1).strip("\n"))
        code_blocks.append(f"<pre><code>{code}</code></pre>")
        return f"\x00CODEBLOCK{len(code_blocks) - 1}\x00"

    def _store_inline(match: re.Match[str]) -> str:
        code = html.escape(match.group(1))
        code_blocks.append(f"<code>{code}</code>")
        return f"\x00CODEBLOCK{len(code_blocks) - 1}\x00"

    work = re.sub(r"```(?:\w+)?\n?(.*?)```", _store_fenced, text, flags=re.DOTALL)
    work = re.sub(r"`([^`\n]+)`", _store_inline, work)
    work = html.escape(work)
    work = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", work, flags=re.DOTALL)
    work = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", work)
    work = re.sub(r"^#{1,3}\s+(.+)$", r"<b>\1</b>", work, flags=re.MULTILINE)

    for idx, snippet in enumerate(code_blocks):
        work = work.replace(f"\x00CODEBLOCK{idx}\x00", snippet)
    return work


async def _send_safe_html(message: Message, text: str, *, reply_markup=None) -> None:
    """Отправляет длинные сообщения частями с фоллбэком на обычный текст."""
    chunks = [text[i : i + _MAX_TG_LENGTH] for i in range(0, len(text), _MAX_TG_LENGTH)] or ["Готово."]
    for idx, chunk in enumerate(chunks):
        markup = reply_markup if idx == len(chunks) - 1 else None
        try:
            await message.answer(chunk, reply_markup=markup, parse_mode="HTML")
        except TelegramBadRequest:
            await message.answer(re.sub(r"<[^>]+>", "", chunk), reply_markup=markup, parse_mode=None)


async def _build_status_card() -> str:
    """Собирает красивую карточку статуса без обращения к LLM (команда /status)."""
    def _sample() -> tuple[float, Any, Any, str, str]:
        cpu = psutil.cpu_percent(interval=0.4)
        ram = psutil.virtual_memory()
        disk_root = Path.cwd().anchor or "/"
        disk = psutil.disk_usage(disk_root)
        uptime = _format_uptime(time.time() - psutil.boot_time())
        return float(cpu), ram, disk, disk_root, uptime

    cpu, ram, disk, _disk_root, uptime = await asyncio.to_thread(_sample)
    gb = 1024**3
    agents = await db.list_agents()
    online_agents = sum(1 for a in agents if is_agent_online(a.last_seen))
    alerts = await db.get_alerts(hours=24)
    active_alerts = sum(1 for a in alerts if a.resolved_at is None)
    now_local = datetime.now(get_settings().tz).strftime("%H:%M:%S")

    return (
        "⚡ <b>Состояние сервера · NodeGuardian</b>\n"
        f"<code>Обновлено в {now_local} · Uptime: {uptime}</code>\n\n"
        f"<pre>"
        f"{_metric_dot(cpu)} CPU   [{_progress_bar(cpu)}] {cpu:5.1f}%\n"
        f"{_metric_dot(ram.percent)} RAM   [{_progress_bar(ram.percent)}] {ram.percent:5.1f}%  ({ram.used/gb:.1f}/{ram.total/gb:.1f} ГБ)\n"
        f"{_metric_dot(disk.percent)} Диск  [{_progress_bar(disk.percent)}] {disk.percent:5.1f}%  (своб. {disk.free/gb:.1f} ГБ)\n"
        f"</pre>\n"
        f"🖥 Удалённые ПК: <b>{online_agents}/{len(agents)}</b> в сети\n"
        f"🚨 Активных алертов: <b>{active_alerts}</b>"
    )


async def _build_tasks_card(user_id: int) -> tuple[str, list[Any]]:
    """Красивая карточка активных задач, напоминаний и отслеживаемых сайтов."""
    tasks = await db.list_tasks(user_id, active_only=True)
    if not tasks:
        text = (
            "📋 <b>Активные задачи</b>\n\n"
            "<blockquote>Пока ничего не запланировано.\n"
            "Напиши, например:\n"
            "• <i>«Напомни через 10 минут сделать бэкап»</i>\n"
            "• <i>«Присылай отчёт каждый день в 8:00»</i>\n"
            "• <i>«Следи за сайтом titledneon.ru»</i></blockquote>"
        )
        return text, []

    tz = get_settings().tz
    lines = [f"📋 <b>Активные задачи ({len(tasks)})</b>\n"]
    for task in tasks:
        sched = task.schedule or {}
        payload = task.payload or {}
        if task.kind == "reminder":
            at_raw = str(sched.get("at", ""))
            try:
                dt = datetime.fromisoformat(at_raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                when_str = dt.astimezone(tz).strftime("%d.%m %H:%M")
            except ValueError:
                when_str = at_raw
            text_val = html.escape(str(payload.get("text", "")))
            lines.append(f"⏰ <code>#{task.id}</code> · <b>{when_str}</b> — {text_val}")
        elif task.kind == "report":
            days = sched.get("days")
            days_str = ", ".join(days) if days else "ежедневно"
            lines.append(f"📊 <code>#{task.id}</code> · Отчёт в <b>{sched.get('time', '08:00')}</b> ({days_str})")
        elif task.kind == "watch_site":
            url_val = html.escape(str(payload.get("url", "")))
            lines.append(f"👁 <code>#{task.id}</code> · Мониторинг сайта <code>{url_val}</code>")
        else:
            lines.append(f"⚙️ <code>#{task.id}</code> · {html.escape(task.kind)}")
    return "\n".join(lines), tasks


async def _build_alerts_card(hours: int = 24) -> str:
    """Мгновенная карточка истории предупреждений без ИИ."""
    alerts = await db.get_alerts(hours=hours)
    if not alerts:
        return (
            f"🚨 <b>Предупреждения за {hours} ч.</b>\n\n"
            "<blockquote>🟢 Всё спокойно — сбоев и перегрузок не зафиксировано.</blockquote>"
        )

    tz = get_settings().tz
    lines = [f"🚨 <b>Предупреждения за {hours} ч. ({len(alerts)})</b>\n"]
    for item in alerts[:15]:
        ts_local = item.ts.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%d.%m %H:%M")
        dot = "🔴" if item.resolved_at is None else "🟢"
        state = "активен" if item.resolved_at is None else "решён"
        lines.append(
            f"{dot} <code>{ts_local}</code> · <b>{html.escape(item.rule)}</b> ({state})\n"
            f"    {html.escape(item.value)}"
        )
    return "\n".join(lines)


async def _build_agents_card() -> str:
    """Карточка удалённых компьютеров."""
    agents = await db.list_agents()
    if not agents:
        return (
            "🖥 <b>Удалённые компьютеры</b>\n\n"
            "<blockquote>Агенты ещё не подключены.\n"
            "Создай токен на дашборде (кнопка «+ Агент») или командой:\n"
            "<code>python -m app.tools.agents register home-pc</code></blockquote>"
        )

    tz = get_settings().tz
    lines = [f"🖥 <b>Удалённые компьютеры ({len(agents)})</b>\n"]
    for agent in agents:
        online = is_agent_online(agent.last_seen)
        dot = "🟢" if online else "🔴"
        last = await db.get_last_metric(agent.id)
        if last is not None:
            metrics_str = f"CPU <b>{last.cpu:.0f}%</b> · RAM <b>{last.ram:.0f}%</b> · Диск <b>{last.disk:.0f}%</b>"
        else:
            metrics_str = "нет замеров"
        seen = (
            agent.last_seen.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%H:%M:%S")
            if agent.last_seen
            else "никогда"
        )
        lines.append(f"{dot} <b>{html.escape(agent.name)}</b> — {metrics_str}\n    <code>связь: {seen}</code>")
    return "\n".join(lines)


async def _issue_login_code_card(user_id: int) -> tuple[str, str, str]:
    """Создаёт одноразовый 6-значный код входа и возвращает (html_text, code, web_url)."""
    code = generate_login_code()
    expires = utcnow() + timedelta(minutes=_LOGIN_CODE_TTL_MINUTES)
    await db.delete_login_codes(user_id)
    await db.add_login_code(user_id, hash_secret(code), expires)

    settings = get_settings()
    web_url = f"{settings.public_web_base}/login"
    text = (
        "🔐 <b>Код входа в веб-панель</b>\n\n"
        f"Одноразовый код: <code>{code}</code>\n"
        f"Действует <b>{_LOGIN_CODE_TTL_MINUTES} минут</b> и сработает только один раз.\n\n"
        f"🌐 Страница входа: {html.escape(web_url)}"
    )
    return text, code, web_url


async def _ensure_db_user(tg_user) -> int:
    full_name = " ".join(p for p in (tg_user.first_name, tg_user.last_name) if p) or tg_user.username or ""
    user = await db.get_or_create_user(telegram_id=tg_user.id, name=full_name)
    return user.id


# ---------------------------------------------- команды
@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    assert message.from_user is not None
    user_id = await _ensure_db_user(message.from_user)
    active_model = await get_active_model(user_id)
    settings = get_settings()

    card = (
        "✦ <b>NodeGuardian · ИИ-ассистент мониторинга</b>\n\n"
        "Понимаю обычную речь, показываю настоящие метрики серверов и ПК, "
        "слежу за сайтами, ставлю напоминания и присылаю алерты.\n\n"
        f"🧠 Модель: <code>{html.escape(active_model)}</code>\n"
        f"🔌 Провайдер: <code>{html.escape(settings.effective_provider)}</code>\n"
        f"🛠 Инструментов: <b>{len(REGISTRY)}</b> · 🌐 Панель: {html.escape(settings.public_web_base)}\n\n"
        "<blockquote>Просто напиши вопрос обычным языком — например, "
        "<i>«Как там сервер?»</i> — или выбери действие кнопками ниже.</blockquote>"
    )
    await message.answer(card, reply_markup=main_menu_keyboard())


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    text = (
        "📖 <b>Команды и возможности · NodeGuardian</b>\n\n"
        "<b>Команды:</b>\n"
        "• /status — живой статус сервера (обновляется кнопкой)\n"
        "• /model — переключить модель ИИ со своего ключа\n"
        "• /tasks — напоминания, отчёты и мониторинг сайтов\n"
        "• /alerts — история предупреждений за 24 ч\n"
        "• /login — одноразовый код входа в веб-панель\n"
        "• /new — начать новый диалог (очистить историю)\n\n"
        "<b>Примеры вопросов обычным языком:</b>\n"
        "<blockquote>• Как там мой сервер?\n"
        "• Какие процессы сильнее всего грузят CPU?\n"
        "• Следи за сайтом titledneon.ru\n"
        "• Как дела у домашнего компьютера?\n"
        "• Напомни через 15 минут сделать бэкап\n"
        "• Запусти скрипт services_check.py</blockquote>"
    )
    await message.answer(text)


@router.message(Command("status"))
async def cmd_status(message: Message) -> None:
    await message.answer(await _build_status_card(), reply_markup=status_keyboard())


@router.message(Command("tasks"))
async def cmd_tasks(message: Message) -> None:
    assert message.from_user is not None
    user_id = await _ensure_db_user(message.from_user)
    text, tasks = await _build_tasks_card(user_id)
    await message.answer(text, reply_markup=tasks_keyboard(tasks))


@router.message(Command("alerts"))
async def cmd_alerts(message: Message) -> None:
    await message.answer(await _build_alerts_card(24))


@router.message(Command("login"))
async def cmd_login(message: Message) -> None:
    assert message.from_user is not None
    user_id = await _ensure_db_user(message.from_user)
    text, code, web_url = await _issue_login_code_card(user_id)
    await message.answer(text, reply_markup=login_code_keyboard(code, web_url))


@router.message(Command("new"))
async def cmd_new(message: Message) -> None:
    assert message.from_user is not None
    user_id = await _ensure_db_user(message.from_user)
    reply = await new_dialog(user_id, channel="telegram")
    await message.answer(f"🔄 {html.escape(reply)}")


@router.message(Command("model"))
async def cmd_model(message: Message, command: CommandObject) -> None:
    assert message.from_user is not None
    user_id = await _ensure_db_user(message.from_user)
    arg = (command.args or "").strip()

    if arg:
        saved = await set_active_model(arg, user_id=user_id)
        await message.answer(f"✦ Модель переключена на <code>{html.escape(saved)}</code>.")
        return

    await _send_models_picker(message, tg_id=message.from_user.id, user_id=user_id, refresh=False)


async def _send_models_picker(
    target: Message,
    *,
    tg_id: int,
    user_id: int,
    page: int = 0,
    refresh: bool = False,
    edit: bool = False,
) -> None:
    active_model = await get_active_model(user_id)
    models = _models_cache.get(tg_id)

    if refresh or models is None:
        try:
            models = await get_available_models(force_refresh=refresh)
            _models_cache[tg_id] = models
        except Exception as error:  # noqa: BLE001
            err_text = (
                "🧠 <b>Выбор модели ИИ</b>\n\n"
                f"Текущая модель: <code>{html.escape(active_model)}</code>\n\n"
                f"⚠️ Не удалось получить список моделей с API:\n"
                f"<code>{html.escape(str(error)[:250])}</code>\n\n"
                "Можешь задать модель вручную: <code>/model имя_модели</code>"
            )
            if edit:
                with suppress(TelegramBadRequest):
                    await target.edit_text(err_text)
            else:
                await target.answer(err_text)
            return

    if not models:
        text = (
            "🧠 <b>Выбор модели ИИ</b>\n\n"
            f"Текущая модель: <code>{html.escape(active_model)}</code>\n"
            "API вернул пустой список моделей. Задать вручную: <code>/model имя_модели</code>"
        )
        if edit:
            with suppress(TelegramBadRequest):
                await target.edit_text(text)
        else:
            await target.answer(text)
        return

    text = (
        "🧠 <b>Выбор модели ИИ</b>\n\n"
        f"Активная: <code>{html.escape(active_model)}</code>\n"
        f"Доступно по ключу: <b>{len(models)}</b>\n\n"
        "<i>Нажми на модель ниже — смена действует сразу и для Telegram, и для сайта.</i>"
    )
    kb = models_keyboard(models, active_model, page=page)
    if edit:
        with suppress(TelegramBadRequest):
            await target.edit_text(text, reply_markup=kb)
    else:
        await target.answer(text, reply_markup=kb)


# ---------------------------------------------- inline-кнопки (callbacks)
@router.callback_query(F.data == "status:refresh")
async def cb_status_refresh(callback: CallbackQuery) -> None:
    """Обновляет карточку статуса прямо на месте без создания нового сообщения."""
    await callback.answer("Обновляю метрики…")
    if isinstance(callback.message, Message):
        with suppress(TelegramBadRequest):
            await callback.message.edit_text(await _build_status_card(), reply_markup=status_keyboard())


@router.callback_query(F.data.startswith("task:del:"))
async def cb_delete_task(callback: CallbackQuery) -> None:
    """Быстрая отмена задачи по inline-кнопке из /tasks."""
    assert callback.from_user is not None
    raw_id = callback.data.split(":")[-1]
    if not raw_id.isdigit():
        await callback.answer("Некорректный ID.")
        return

    user_id = await _ensure_db_user(callback.from_user)
    cancelled = await db.cancel_task(int(raw_id), user_id)
    if cancelled is None:
        await callback.answer("Задача уже отменена.", show_alert=True)
    else:
        scheduler.unschedule_task(cancelled.id)
        await callback.answer(f"Задача #{cancelled.id} отменена")

    if isinstance(callback.message, Message):
        text, tasks = await _build_tasks_card(user_id)
        with suppress(TelegramBadRequest):
            await callback.message.edit_text(text, reply_markup=tasks_keyboard(tasks))


@router.callback_query(F.data.startswith("menu:"))
async def cb_menu(callback: CallbackQuery) -> None:
    assert callback.from_user is not None and callback.message is not None
    action = callback.data.split(":", 1)[1]
    user_id = await _ensure_db_user(callback.from_user)
    await callback.answer()

    if not isinstance(callback.message, Message):
        return

    if action == "status":
        await callback.message.answer(await _build_status_card(), reply_markup=status_keyboard())
    elif action == "procs":
        procs = await list_top_processes(limit=7, sort_by="cpu")
        await callback.message.answer(f"🔥 <b>Топ процессов</b>\n<pre>{html.escape(procs)}</pre>")
    elif action == "models":
        await _send_models_picker(
            callback.message,
            tg_id=callback.from_user.id,
            user_id=user_id,
            refresh=False,
        )
    elif action == "report":
        await callback.message.bot.send_chat_action(chat_id=callback.message.chat.id, action=ChatAction.TYPING)
        report = await generate_daily_report()
        await _send_safe_html(callback.message, report)
    elif action == "tasks":
        text, tasks = await _build_tasks_card(user_id)
        await callback.message.answer(text, reply_markup=tasks_keyboard(tasks))
    elif action == "alerts":
        await callback.message.answer(await _build_alerts_card(24))
    elif action == "agents":
        await callback.message.answer(await _build_agents_card())
    elif action == "login":
        text, code, web_url = await _issue_login_code_card(user_id)
        await callback.message.answer(text, reply_markup=login_code_keyboard(code, web_url))
    elif action == "new":
        reply = await new_dialog(user_id, channel="telegram")
        await callback.message.answer(f"🔄 {html.escape(reply)}")


@router.callback_query(F.data.startswith("mdl:"))
async def cb_models(callback: CallbackQuery) -> None:
    assert callback.from_user is not None and callback.message is not None
    parts = callback.data.split(":")
    sub = parts[1] if len(parts) > 1 else ""
    user_id = await _ensure_db_user(callback.from_user)

    if sub == "noop":
        await callback.answer()
        return

    if sub == "refresh":
        await callback.answer("Обновляю список моделей…")
        if isinstance(callback.message, Message):
            await _send_models_picker(
                callback.message,
                tg_id=callback.from_user.id,
                user_id=user_id,
                page=0,
                refresh=True,
                edit=True,
            )
        return

    if sub == "pg" and len(parts) == 3 and parts[2].isdigit():
        await callback.answer()
        if isinstance(callback.message, Message):
            await _send_models_picker(
                callback.message,
                tg_id=callback.from_user.id,
                user_id=user_id,
                page=int(parts[2]),
                refresh=False,
                edit=True,
            )
        return

    if sub == "set" and len(parts) == 3 and parts[2].isdigit():
        idx = int(parts[2])
        models = _models_cache.get(callback.from_user.id) or []
        if 0 <= idx < len(models):
            chosen = models[idx]
            await set_active_model(chosen, user_id=user_id)
            await callback.answer(f"Выбрана: {chosen}")
            if isinstance(callback.message, Message):
                page = idx // 8
                await _send_models_picker(
                    callback.message,
                    tg_id=callback.from_user.id,
                    user_id=user_id,
                    page=page,
                    refresh=False,
                    edit=True,
                )
        else:
            await callback.answer("Список устарел — нажмите «Обновить».", show_alert=True)


@router.callback_query(F.data.startswith("act:"))
async def cb_confirm_action(callback: CallbackQuery) -> None:
    """Обработка цветных кнопок «Выполнить» / «Отмена» для опасных действий."""
    assert callback.from_user is not None and callback.message is not None
    parts = callback.data.split(":")
    if len(parts) != 3:
        await callback.answer("Некорректная кнопка.")
        return

    decision, action_id = parts[1], parts[2]
    user_id = await _ensure_db_user(callback.from_user)

    if decision == "ok":
        await callback.answer("Выполняю…")
        result = await confirm_action(action_id, user_id)
        badge = "✅"
    else:
        await callback.answer("Отменено")
        result = cancel_action(action_id, user_id)
        badge = "❌"

    if isinstance(callback.message, Message):
        with suppress(TelegramBadRequest):
            await callback.message.edit_text(f"{badge} {html.escape(result)}")


# ---------------------------------------------- обычный текст -> нативный стриминг sendMessageDraft
async def _keep_typing(message: Message, stop: asyncio.Event) -> None:
    """Запасной индикатор «печатает…», если чат не поддерживает sendMessageDraft."""
    while not stop.is_set():
        with suppress(Exception):
            await message.bot.send_chat_action(chat_id=message.chat.id, action=ChatAction.TYPING)
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=4.0)


@router.message(F.text)
async def on_text_message(message: Message) -> None:
    assert message.from_user is not None
    text = (message.text or "").strip()
    if not text or text.startswith("/"):
        return

    user_id = await _ensure_db_user(message.from_user)

    # Нативная анимация печатания Telegram Bot API (sendMessageDraft):
    # одинаковый draft_id анимирует появление текста без редактирования старых сообщений!
    draft_id = (secrets.randbelow(2_000_000_000) or 1)
    draft_enabled = message.chat.type == "private"
    last_draft_sent = 0.0
    last_draft_text = ""

    async def _push_draft(draft_text: str, *, force: bool = False) -> None:
        nonlocal draft_enabled, last_draft_sent, last_draft_text
        if not draft_enabled:
            return
        trimmed = draft_text[:_MAX_TG_LENGTH]
        now = time.monotonic()
        if not force:
            if trimmed == last_draft_text:
                return
            if (now - last_draft_sent) < _DRAFT_THROTTLE_SECONDS:
                return
        try:
            await message.bot.send_message_draft(
                chat_id=message.chat.id,
                draft_id=draft_id,
                text=trimmed,
                parse_mode=None,
            )
            last_draft_sent = now
            last_draft_text = trimmed
        except Exception as err:  # noqa: BLE001 — если клиент/чат не поддерживает, тихо отключаем
            logger.debug("send_message_draft недоступен: %s", err)
            draft_enabled = False

    async def _on_tool_start(tool_name: str, _args: dict[str, Any]) -> None:
        label = _TOOL_LABELS.get(tool_name, f"🛠 Выполняю инструмент {tool_name}…")
        await _push_draft(label, force=True)

    async def _on_text_chunk(accumulated: str) -> None:
        await _push_draft(accumulated, force=False)

    # Инициализируем нативный анимированный черновик («Думаю…»)
    await _push_draft("✦ Думаю…", force=True)

    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(_keep_typing(message, stop_typing))

    try:
        result = await handle_message_detailed(
            user_id=user_id,
            channel="telegram",
            text=text,
            telegram_id=message.from_user.id,
            on_text_chunk=_on_text_chunk,
            on_tool_start=_on_tool_start,
        )
    except NotAllowedError:
        await message.answer("⛔ Доступ закрыт.")
        return
    finally:
        stop_typing.set()
        typing_task.cancel()
        with suppress(asyncio.CancelledError):
            await typing_task

    # Финальный шаг перед sendMessage — досылаем последний кусок черновика для плавности,
    # затем отправляем постоянное форматированное HTML-сообщение.
    formatted = markdown_to_tg_html(result.text)
    if result.tools_used:
        tools_badge = " · ".join(result.tools_used)
        sec = result.elapsed_ms / 1000
        formatted += f"\n\n<code>🛠 {html.escape(tools_badge)} · {sec:.1f} с</code>"

    await _send_safe_html(message, formatted)

    # Карточки подтверждения опасных действий (зелёная/красная кнопки).
    for pending in get_pending_actions(user_id):
        args_str = ", ".join(f"{k}={v!r}" for k, v in pending.arguments.items()) or "без параметров"
        prompt_text = (
            "⚠️ <b>Требуется подтверждение</b>\n\n"
            f"Инструмент: <code>{html.escape(pending.tool_name)}</code>\n"
            f"Параметры: <code>{html.escape(args_str)}</code>\n\n"
            "<i>Без нажатия «Выполнить» действие не запустится.</i>"
        )
        await message.answer(prompt_text, reply_markup=confirm_action_keyboard(pending.action_id))
