"""Канал доставки уведомлений от автоматизации (напоминания, отчёты, алерты).

Отделяет модуль automation от Telegram-бота: бот регистрирует функцию отправки
при старте, а планировщик и система алертов просто вызывают notify_user / notify_admins.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from app.config import get_settings
from app.storage import db

logger = logging.getLogger(__name__)

# Сигнатура: async def send(telegram_id: int, text: str) -> None
SendCallback = Callable[[int, str], Awaitable[None]]

_sender: SendCallback | None = None


def set_notifier(callback: SendCallback | None) -> None:
    """Регистрирует (или сбрасывает) обработчик отправки сообщений в Telegram."""
    global _sender
    _sender = callback


async def notify_telegram_id(telegram_id: int, text: str) -> bool:
    """Отправляет уведомление конкретному Telegram ID. Возвращает True при успехе."""
    if _sender is None:
        logger.info("Уведомление (Telegram не подключён) -> %s: %s", telegram_id, text)
        return False
    try:
        await _sender(telegram_id, text)
        return True
    except Exception as error:  # noqa: BLE001 — сбой отправки не должен ломать планировщик
        logger.error("Не удалось отправить уведомление %s: %s", telegram_id, error)
        return False


async def notify_user(user_id: int, text: str) -> bool:
    """Отправляет уведомление пользователю по внутреннему user_id из БД."""
    user = await db.get_user_by_id(user_id)
    if user is None or not user.telegram_id:
        logger.info("Уведомление для user_id=%s (без Telegram ID): %s", user_id, text)
        return False
    return await notify_telegram_id(user.telegram_id, text)


async def notify_admins(text: str) -> int:
    """Рассылает предупреждение всем пользователям из ALLOWED_TELEGRAM_IDS."""
    ids = get_settings().allowed_ids
    if not ids:
        logger.warning("Алерт (нет получателей в ALLOWED_TELEGRAM_IDS): %s", text)
        return 0
    sent = 0
    for tg_id in ids:
        if await notify_telegram_id(tg_id, text):
            sent += 1
    return sent
