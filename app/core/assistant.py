"""Ядро ассистента — единая точка входа для всех каналов (этап 2 плана).

У ассистента одно ядро и два входа: Telegram и браузер — только «окна»,
вся логика живёт в функции handle_message() (раздел 2 плана).
История и задачи общие для обоих каналов.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict, deque
from datetime import datetime
from typing import Any, Literal

from app.config import get_settings
from app.core.claude_client import (
    PENDING_ACTIONS,
    ClaudeResult,
    PendingAction,
    TextStreamCallback,
    ToolStartCallback,
    ask_claude,
    list_available_models,
)
from app.core.memory import load_history, maybe_summarize
from app.storage import db
from app.tools.base import current_user_id, run_tool

logger = logging.getLogger(__name__)

Channel = Literal["telegram", "web", "cli"]

MISSING_KEY_NOTE = (
    "Ключ LLM_API_KEY (или ANTHROPIC_API_KEY) не настроен. "
    "Скопируйте .env.example в .env и укажите ключ API и при необходимости LLM_BASE_URL."
)

ACTIVE_MODEL_KEY = "active_main_model"

# Ограничение частоты запросов: для каждого user_id храним метки времени за последнюю минуту.
_RATE_WINDOW_SECONDS = 60.0
_request_timestamps: dict[int, deque[float]] = defaultdict(deque)


class NotAllowedError(PermissionError):
    """Пользователь не входит в белый список (раздел 9 плана)."""


class RateLimitExceededError(RuntimeError):
    """Превышено ограничение числа запросов в минуту (раздел 7.1 плана)."""


def reset_rate_limits() -> None:
    """Сбрасывает счётчики ограничения частоты. Нужно для тестов."""
    _request_timestamps.clear()


def _check_rate_limit(user_id: int, limit: int) -> bool:
    """Возвращает True, если запрос разрешён; False, если лимит в минуту исчерпан."""
    now = time.monotonic()
    bucket = _request_timestamps[user_id]
    while bucket and (now - bucket[0]) >= _RATE_WINDOW_SECONDS:
        bucket.popleft()
    if len(bucket) >= limit:
        return False
    bucket.append(now)
    return True


def _stamp_user_message(text: str) -> str:
    """Добавляет текущие дату и время в начало сообщения (раздел 5.3 плана).

    Время передаётся в сообщении пользователя, а не в системном промпте,
    чтобы работал кэш системного промпта в Claude API.
    """
    settings = get_settings()
    now = datetime.now(settings.tz)
    stamp = now.strftime("%Y-%m-%d %H:%M")
    return f"[{stamp}, {settings.timezone}]\n{text.strip()}"


async def handle_message_detailed(
    user_id: int,
    channel: Channel,
    text: str,
    *,
    telegram_id: int | None = None,
    context: dict[str, Any] | None = None,
    client: Any | None = None,
    on_text_chunk: TextStreamCallback | None = None,
    on_tool_start: ToolStartCallback | None = None,
) -> ClaudeResult:
    """Расширенная обработка сообщения: возвращает ClaudeResult (текст, tools_used, elapsed_ms)."""
    settings = get_settings()

    if not text.strip():
        return ClaudeResult(text="Напиши вопрос или команду — я помогу.")

    if telegram_id is not None and not settings.is_allowed(telegram_id):
        logger.warning("Отказ в доступе: telegram_id=%s, канал=%s", telegram_id, channel)
        raise NotAllowedError("Пользователь не входит в белый список")

    if not _check_rate_limit(user_id, settings.rate_limit_per_minute):
        logger.warning("Превышен лимит частоты: user_id=%s, канал=%s", user_id, channel)
        return ClaudeResult(
            text=(
                f"Слишком много запросов: можно отправлять не больше "
                f"{settings.rate_limit_per_minute} сообщений в минуту. Подождите немного."
            ),
            stop_reason="rate_limit",
        )

    logger.info("handle_message: user_id=%s, канал=%s, длина=%s", user_id, channel, len(text))

    if client is None and not settings.llm_ready:
        logger.warning("Запрос без настроенного LLM API")
        return ClaudeResult(text=MISSING_KEY_NOTE)

    await maybe_summarize(user_id, channel=channel, client=client)

    history = await load_history(user_id)
    stamped_text = _stamp_user_message(text)
    history.append({"role": "user", "content": stamped_text})

    effort = "low"
    if context and context.get("effort") in ("low", "medium"):
        effort = context["effort"]

    active_model = await get_active_model(user_id)
    token = current_user_id.set(user_id)
    try:
        result = await ask_claude(
            history,
            user_id=user_id,
            client=client,
            model=active_model,
            effort=effort,
            on_text_chunk=on_text_chunk,
            on_tool_start=on_tool_start,
        )
    finally:
        current_user_id.reset(token)

    if result.stop_reason != "error" or result.new_messages:
        await db.add_message(user_id, channel, "user", stamped_text)
        for msg in result.new_messages:
            await db.add_message(user_id, channel, msg["role"], msg["content"])

    return result


async def handle_message(
    user_id: int,
    channel: Channel,
    text: str,
    *,
    telegram_id: int | None = None,
    context: dict[str, Any] | None = None,
    client: Any | None = None,
) -> str:
    """Обрабатывает любое сообщение пользователя и возвращает текст ответа ассистента."""
    result = await handle_message_detailed(
        user_id=user_id,
        channel=channel,
        text=text,
        telegram_id=telegram_id,
        context=context,
        client=client,
    )
    return result.text


async def new_dialog(user_id: int, channel: Channel | None = None) -> str:
    """Начинает новый диалог: очищает историю пользователя (команда /new)."""
    removed = await db.clear_history(user_id)
    # Заодно убираем старые неподтверждённые действия этого пользователя.
    for action_id in [aid for aid, act in PENDING_ACTIONS.items() if act.user_id == user_id]:
        PENDING_ACTIONS.pop(action_id, None)
    logger.info("Новый диалог: user_id=%s, удалено сообщений=%s", user_id, removed)
    return "Начали новый диалог. Чем помочь?"


# ------------------------------------------------ опасные действия (раздел 6.3)
def get_pending_actions(user_id: int) -> list[PendingAction]:
    """Возвращает список опасных действий пользователя, ожидающих подтверждения."""
    return [action for action in PENDING_ACTIONS.values() if action.user_id == user_id]


async def confirm_action(action_id: str, user_id: int) -> str:
    """Подтверждает и выполняет отложенное опасное действие."""
    action = PENDING_ACTIONS.get(action_id)
    if action is None or action.user_id != user_id:
        return "Действие не найдено или уже выполнено."

    PENDING_ACTIONS.pop(action_id, None)
    logger.info(
        "Подтверждено опасное действие %s: user_id=%s, tool=%s",
        action_id,
        user_id,
        action.tool_name,
    )
    token = current_user_id.set(user_id)
    try:
        output = await run_tool(action.tool_name, action.arguments)
    finally:
        current_user_id.reset(token)
    return f"Выполнено ({action.tool_name}):\n{output}"


def cancel_action(action_id: str, user_id: int) -> str:
    """Отменяет отложенное опасное действие."""
    action = PENDING_ACTIONS.get(action_id)
    if action is None or action.user_id != user_id:
        return "Действие не найдено или уже отменено."

    PENDING_ACTIONS.pop(action_id, None)
    logger.info("Отменено опасное действие %s: user_id=%s", action_id, user_id)
    return f"Действие «{action.tool_name}» отменено."


# ----------------------------------------- управление моделями (для бота и CLI)
async def get_active_model(user_id: int | None = None) -> str:
    """Возвращает текущую выбранную модель (сначала из базы, затем из .env)."""
    if user_id is not None:
        per_user = await db.get_setting(f"user:{user_id}:model")
        if per_user:
            return per_user
    saved = await db.get_setting(ACTIVE_MODEL_KEY)
    return saved or get_settings().main_model


async def set_active_model(model: str, user_id: int | None = None) -> str:
    """Сохраняет выбранную модель в базе данных. Действует сразу без перезапуска."""
    cleaned = model.strip()
    if not cleaned:
        raise ValueError("Имя модели не может быть пустым.")
    key = f"user:{user_id}:model" if user_id is not None else ACTIVE_MODEL_KEY
    await db.set_setting(key, cleaned)
    logger.info("Смена модели (%s): %s", key, cleaned)
    return cleaned


async def get_available_models(*, client: Any | None = None, force_refresh: bool = False) -> list[str]:
    """Запрашивает список доступных моделей у текущего провайдера по API-ключу."""
    return await list_available_models(client=client, force_refresh=force_refresh)
