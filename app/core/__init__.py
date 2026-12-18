"""Ядро ассистента: единая точка входа, работа с LLM, память и модели (этап 2 плана)."""

from app.core.assistant import (
    Channel,
    NotAllowedError,
    RateLimitExceededError,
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

__all__ = [
    "Channel",
    "NotAllowedError",
    "RateLimitExceededError",
    "cancel_action",
    "confirm_action",
    "get_active_model",
    "get_available_models",
    "get_pending_actions",
    "handle_message",
    "handle_message_detailed",
    "new_dialog",
    "set_active_model",
]
