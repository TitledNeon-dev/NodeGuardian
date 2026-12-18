"""Тесты Telegram-бота: белый список, форматирование, выбор модели и /login (этап 4)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.bot.handlers import (
    AllowListMiddleware,
    _build_agents_card,
    _build_status_card,
    _build_tasks_card,
    _issue_login_code_card,
    markdown_to_tg_html,
)
from app.bot.keyboards import confirm_action_keyboard, main_menu_keyboard, models_keyboard
from app.config import get_settings
from app.storage import db


def test_markdown_to_tg_html_escapes_and_formats():
    """Markdown переводится в безопасный Telegram HTML без XSS-тегов."""
    raw = "**Сервер** <script> `cpu=10%`\n```python\nprint('hi')\n```"
    out = markdown_to_tg_html(raw)

    assert "<b>Сервер</b>" in out
    assert "&lt;script&gt;" in out
    assert "<code>cpu=10%</code>" in out
    assert "<pre><code>print(&#x27;hi&#x27;)</code></pre>" in out


def test_models_keyboard_pagination_and_short_callback_data():
    """Клавиатура /model разбивает список на страницы и укладывается в лимит 64 байта."""
    long_models = [f"provider-very-long-organization-name/super-model-version-{i:02d}" for i in range(12)]
    kb_page0 = models_keyboard(long_models, active_model=long_models[1], page=0)

    all_buttons = [btn for row in kb_page0.inline_keyboard for btn in row]
    assert any(btn.text.startswith("✦ ") for btn in all_buttons)
    assert any(btn.callback_data == "mdl:pg:1" for btn in all_buttons)
    # Telegram запрещает callback_data длиннее 64 байт.
    for btn in all_buttons:
        assert btn.callback_data is not None
        assert len(btn.callback_data.encode("utf-8")) <= 64


def test_confirm_and_main_keyboards():
    """Кнопки подтверждения и главное меню формируются корректно."""
    confirm = confirm_action_keyboard("abcd1234")
    callbacks = [btn.callback_data for row in confirm.inline_keyboard for btn in row]
    assert callbacks == ["act:ok:abcd1234", "act:no:abcd1234"]

    menu = main_menu_keyboard()
    menu_cbs = {btn.callback_data for row in menu.inline_keyboard for btn in row}
    assert {"menu:status", "menu:models", "menu:tasks", "menu:login"}.issubset(menu_cbs)


async def test_allowlist_middleware_blocks_stranger_and_allows_owner(monkeypatch: pytest.MonkeyPatch):
    """Сценарий 2 (раздел 12): посторонний Telegram ID получает отказ, свой проходит."""
    monkeypatch.setenv("ALLOWED_TELEGRAM_IDS", "111111111")
    get_settings.cache_clear()

    mw = AllowListMiddleware()
    next_handler = AsyncMock(return_value="ok")

    # Чужой пользователь (класс Message имитируем через spec не обязательно — проверим Callback/Message).
    from aiogram.types import Message

    stranger_msg = AsyncMock(spec=Message)
    stranger_msg.answer = AsyncMock()
    stranger_result = await mw(
        next_handler,
        stranger_msg,
        {"event_from_user": SimpleNamespace(id=999999)},
    )
    assert stranger_result is None
    next_handler.assert_not_called()
    stranger_msg.answer.assert_awaited_once()
    assert "Доступ закрыт" in stranger_msg.answer.call_args.args[0]

    # Свой пользователь проходит.
    owner_msg = AsyncMock(spec=Message)
    owner_result = await mw(
        next_handler,
        owner_msg,
        {"event_from_user": SimpleNamespace(id=111111111)},
    )
    assert owner_result == "ok"
    next_handler.assert_awaited_once()


async def test_status_tasks_agents_and_login_cards(database: str, user):
    """Карточки /status, /tasks, /agents и /login корректно собираются из реальных данных."""
    status_html = await _build_status_card()
    assert "CPU" in status_html and "RAM" in status_html

    tasks_html, tasks_list = await _build_tasks_card(user.id)
    assert "Активные задачи" in tasks_html
    assert tasks_list == []

    agents_html = await _build_agents_card()
    assert "Удалённые компьютеры" in agents_html

    login_html, raw_code, web_url = await _issue_login_code_card(user.id)
    assert "Код входа" in login_html
    assert len(raw_code) == 6 and raw_code.isdigit()
    assert web_url.endswith("/login")

    from app.bot.keyboards import login_code_keyboard
    kb_login = login_code_keyboard(raw_code, "https://titledneon.ru/panel/login")
    assert kb_login.inline_keyboard[0][0].copy_text is not None
    assert kb_login.inline_keyboard[0][0].copy_text.text == raw_code
    assert kb_login.inline_keyboard[1][0].url == "https://titledneon.ru/panel/login"

    from app.storage.security import hash_secret

    found = await db.find_login_code(user.id, hash_secret(raw_code))
    assert found is not None
    assert found.code_hash != raw_code
