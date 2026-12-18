"""Тесты настроек и контракта ядра (этап 0 плана)."""

from __future__ import annotations

import pytest

from app.config import Settings
from app.core.assistant import NotAllowedError, handle_message, new_dialog


# ------------------------------------------------------------------ settings
def test_defaults_work_without_env_file():
    """Приложение запускается без .env: у всех полей безопасные значения."""
    settings = Settings(_env_file=None)

    assert settings.main_model == "claude-sonnet-5-5"
    assert settings.fast_model == "claude-haiku-5-5"
    assert settings.max_history_messages == 20
    assert settings.max_tool_steps == 8
    assert settings.allowed_ids == frozenset()
    assert settings.telegram_bot_token == ""


def test_allowed_ids_parsing():
    """Список Telegram ID разбирается из строки через запятую."""
    settings = Settings(_env_file=None, allowed_telegram_ids="111, 222;333")

    assert settings.allowed_ids == frozenset({111, 222, 333})
    assert settings.is_allowed(222)
    assert not settings.is_allowed(444)
    assert not settings.is_allowed(None)


def test_empty_allow_list_denies_everyone():
    """Пустой белый список — доступ закрыт всем (безопасное поведение)."""
    settings = Settings(_env_file=None)

    assert not settings.is_allowed(111)


def test_bad_allow_list_fails_at_start():
    """Опечатка в списке ID видна сразу при старте, а не в момент запроса."""
    with pytest.raises(ValueError, match="Telegram ID"):
        Settings(_env_file=None, allowed_telegram_ids="111,abc")


def test_describe_hides_secrets():
    """Сводка для баннера не содержит ключей."""
    settings = Settings(_env_file=None, telegram_bot_token="secret-token", anthropic_api_key="secret-key")

    info = settings.describe()

    assert info["telegram_ready"] is True
    assert "secret-token" not in str(info)
    assert "secret-key" not in str(info)


# ------------------------------------------------------------------ ядро
async def test_handle_message_returns_stage_note():
    """Контракт ядра на этапе 0: заглушка вместо вызова Claude."""
    answer = await handle_message(user_id=1, channel="cli", text="Как там сервер?")

    assert isinstance(answer, str)
    assert answer.strip()


async def test_handle_message_rejects_empty_text():
    """Пустое сообщение не уходит в Claude."""
    answer = await handle_message(user_id=1, channel="telegram", text="   ")

    assert "Напиши" in answer


async def test_handle_message_denies_unknown_telegram_id():
    """Посторонний ID получает отказ (сценарий 2 из раздела 12)."""
    with pytest.raises(NotAllowedError):
        await handle_message(user_id=1, channel="telegram", text="привет", telegram_id=999)


async def test_new_dialog_clears_history(database: str, user):
    """Команда /new стирает историю и не падает."""
    from app.storage import db

    await db.add_message(user.id, "telegram", "user", "привет")

    answer = await new_dialog(user.id)

    assert "новый диалог" in answer.lower()
    assert await db.count_messages(user.id) == 0
