"""Память диалога: загрузка истории и краткое резюме через Haiku (раздел 7.1 плана).

История в базе только дополняется. В запрос к Claude идут последние N сообщений
(по умолчанию 20). При обрезке окна гарантируется, что история начинается с
обычного сообщения пользователя (без «осиротевших» tool_result, иначе API вернёт
ошибку 400).

Когда история становится слишком длинной, Haiku 5.5 составляет краткое резюме,
и следующий диалог начинается с него.
"""

from __future__ import annotations

import logging
from typing import Any

from app.config import get_settings
from app.core.claude_client import summarize_text
from app.core.prompts import SUMMARY_PROMPT
from app.storage import db

logger = logging.getLogger(__name__)


def _is_tool_result_message(message: dict[str, Any]) -> bool:
    """Проверяет, является ли сообщение ответом с результатами инструментов."""
    content = message.get("content")
    if not isinstance(content, list):
        return False
    return any(isinstance(block, dict) and block.get("type") == "tool_result" for block in content)


def sanitize_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Убирает обрезанное начало истории: первое сообщение должно быть обычным user."""
    cleaned = list(messages)
    while cleaned and (cleaned[0].get("role") != "user" or _is_tool_result_message(cleaned[0])):
        cleaned.pop(0)
    return cleaned


async def load_history(user_id: int, limit: int | None = None) -> list[dict[str, Any]]:
    """Загружает последние сообщения пользователя в формате Claude API."""
    rows = await db.get_history(user_id, limit=limit)
    api_messages = [row.to_api() for row in rows]
    return sanitize_history(api_messages)


def _format_for_summary(messages: list[dict[str, Any]]) -> str:
    """Превращает сообщения в компактный текст для резюмирования."""
    lines: list[str] = []
    for msg in messages:
        role = "Пользователь" if msg.get("role") == "user" else "Ассистент"
        content = msg.get("content")
        if isinstance(content, str):
            text = content.strip()
        elif isinstance(content, list):
            parts = [
                str(block.get("text", "")).strip()
                for block in content
                if isinstance(block, dict) and block.get("type") == "text" and block.get("text")
            ]
            text = " ".join(parts)
        else:
            text = str(content)
        if text:
            lines.append(f"{role}: {text}")
    return "\n".join(lines)


async def maybe_summarize(
    user_id: int,
    *,
    channel: str = "cli",
    client: Any | None = None,
    threshold: int | None = None,
) -> bool:
    """Если история длиннее порога, сворачивает её в краткое резюме через Haiku 5.5.

    Возвращает True, если резюме было создано.
    """
    settings = get_settings()
    limit = threshold or (settings.max_history_messages * 2)
    total = await db.count_messages(user_id)
    if total <= limit:
        return False

    all_rows = await db.get_history(user_id, limit=total)
    transcript = _format_for_summary([row.to_api() for row in all_rows])
    if not transcript.strip():
        return False

    try:
        summary = await summarize_text(SUMMARY_PROMPT, transcript, client=client)
    except Exception as error:  # noqa: BLE001 — сбой резюме не должен ломать диалог
        logger.warning("Не удалось свернуть историю user_id=%s: %s", user_id, error)
        return False

    if not summary.strip():
        return False

    await db.clear_history(user_id)
    await db.add_message(
        user_id,
        channel,
        "user",
        f"[Краткое резюме предыдущего диалога]\n{summary}",
    )
    await db.add_message(
        user_id,
        channel,
        "assistant",
        [{"type": "text", "text": "Понял, помню контекст предыдущего разговора. Продолжаем!"}],
    )
    logger.info("История user_id=%s свёрнута из %s сообщений в резюме", user_id, total)
    return True
