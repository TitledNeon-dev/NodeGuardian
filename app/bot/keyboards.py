"""Inline-клавиатуры Telegram-бота с цветными кнопками Bot API 9.4+ и CopyTextButton."""

from __future__ import annotations

from typing import Any

from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup

MODELS_PER_PAGE = 8


def main_menu_keyboard() -> InlineKeyboardMarkup:
    """Стартовое меню быстрых действий с акцентными цветами Telegram Bot API."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 Статус сервера", callback_data="menu:status", style="primary"),
                InlineKeyboardButton(text="🔥 Топ процессов", callback_data="menu:procs"),
            ],
            [
                InlineKeyboardButton(text="🧠 Выбрать модель", callback_data="menu:models", style="primary"),
                InlineKeyboardButton(text="📈 Сводка за сутки", callback_data="menu:report"),
            ],
            [
                InlineKeyboardButton(text="📋 Задачи", callback_data="menu:tasks"),
                InlineKeyboardButton(text="🚨 Алерты", callback_data="menu:alerts"),
            ],
            [
                InlineKeyboardButton(text="🖥 Агенты", callback_data="menu:agents"),
                InlineKeyboardButton(text="🌐 Вход в веб", callback_data="menu:login", style="success"),
            ],
            [
                InlineKeyboardButton(text="🔄 Новый диалог", callback_data="menu:new"),
            ],
        ]
    )


def status_keyboard() -> InlineKeyboardMarkup:
    """Кнопки под карточкой статуса (обновляет карточку на месте без спама)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 Обновить", callback_data="status:refresh", style="primary"),
                InlineKeyboardButton(text="🔥 Процессы", callback_data="menu:procs"),
                InlineKeyboardButton(text="🖥 Агенты", callback_data="menu:agents"),
            ]
        ]
    )


def login_code_keyboard(code: str, web_url: str) -> InlineKeyboardMarkup:
    """Кнопка копирования 6-значного кода в одно касание + ссылка на веб-панель."""
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=f"📋 Скопировать код {code}",
                copy_text=CopyTextButton(text=code),
                style="primary",
            )
        ]
    ]
    if web_url.startswith("https://"):
        rows.append(
            [
                InlineKeyboardButton(
                    text="🌐 Открыть панель в браузере",
                    url=web_url,
                    style="success",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_action_keyboard(action_id: str) -> InlineKeyboardMarkup:
    """Цветные кнопки подтверждения опасного действия (раздел 6.3 плана)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Выполнить", callback_data=f"act:ok:{action_id}", style="success"),
                InlineKeyboardButton(text="❌ Отмена", callback_data=f"act:no:{action_id}", style="danger"),
            ]
        ]
    )


def tasks_keyboard(tasks: list[Any]) -> InlineKeyboardMarkup | None:
    """Кнопки быстрой отмены активных задач прямо под списком /tasks."""
    if not tasks:
        return None
    rows: list[list[InlineKeyboardButton]] = []
    for task in tasks[:6]:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🗑 Отменить #{task.id} ({task.kind})",
                    callback_data=f"task:del:{task.id}",
                    style="danger",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def models_keyboard(
    models: list[str],
    active_model: str,
    page: int = 0,
) -> InlineKeyboardMarkup:
    """Постраничная клавиатура выбора модели, полученной с API-ключа.

    Активная модель подсвечивается зелёным (style='success') и символом ✦.
    В callback_data передаётся короткий индекс (mdl:set:<idx>) <= 64 байт.
    """
    total = len(models)
    total_pages = max(1, (total + MODELS_PER_PAGE - 1) // MODELS_PER_PAGE)
    safe_page = max(0, min(page, total_pages - 1))

    start = safe_page * MODELS_PER_PAGE
    end = min(start + MODELS_PER_PAGE, total)

    rows: list[list[InlineKeyboardButton]] = []
    for idx in range(start, end):
        model_id = models[idx]
        is_active = model_id == active_model
        prefix = "✦ " if is_active else ""
        label = f"{prefix}{model_id}"
        if len(label) > 48:
            label = label[:45] + "…"
        rows.append(
            [
                InlineKeyboardButton(
                    text=label,
                    callback_data=f"mdl:set:{idx}",
                    style="success" if is_active else None,
                )
            ]
        )

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if safe_page > 0:
            nav_row.append(InlineKeyboardButton(text="◀️ Назад", callback_data=f"mdl:pg:{safe_page - 1}"))
        nav_row.append(
            InlineKeyboardButton(text=f"· {safe_page + 1} / {total_pages} ·", callback_data="mdl:noop")
        )
        if safe_page + 1 < total_pages:
            nav_row.append(InlineKeyboardButton(text="Вперёд ▶️", callback_data=f"mdl:pg:{safe_page + 1}"))
        rows.append(nav_row)

    rows.append(
        [InlineKeyboardButton(text="🔄 Обновить список с API", callback_data="mdl:refresh", style="primary")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)
