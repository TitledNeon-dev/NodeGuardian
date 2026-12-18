"""Консольный чат для отладки ядра и инструментов (этап 2 плана).

Запуск:
    python -m app.core.cli

Команды в чате:
    /new   — начать новый диалог (очистить историю)
    /tools — показать список зарегистрированных инструментов
    /exit  — выйти из чата
"""

from __future__ import annotations

import asyncio
import logging
import sys

from app.config import get_settings
from app.core.assistant import (
    cancel_action,
    confirm_action,
    get_active_model,
    get_available_models,
    get_pending_actions,
    handle_message,
    new_dialog,
    set_active_model,
)
from app.storage import db
from app.tools import REGISTRY, register_all_tools

logger = logging.getLogger("assistant.cli")


async def _handle_pending_actions(user_id: int) -> None:
    """Если модель запросила опасное действие, спрашивает подтверждение в консоли."""
    for action in get_pending_actions(user_id):
        print()
        print(f"⚠ Требуется подтверждение: {action.tool_name}({action.arguments})")
        choice = await asyncio.to_thread(input, "Выполнить? [y/N]: ")
        if choice.strip().lower() in ("y", "yes", "д", "да"):
            result = await confirm_action(action.action_id, user_id)
        else:
            result = cancel_action(action.action_id, user_id)
        print(f"Ассистент: {result}")


async def run_cli() -> int:
    """Запускает интерактивный консольный чат с ассистентом."""
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )

    register_all_tools()
    await db.init_db()
    user = await db.get_or_create_user(telegram_id=0, name="Консоль")

    settings = get_settings()
    current_model = await get_active_model(user.id)
    cached_models: list[str] = []

    print()
    print("=" * 64)
    print("  Консольный чат NodeGuardian")
    print(f"  Провайдер: {settings.effective_provider} | Модель: {current_model} | Инструментов: {len(REGISTRY)}")
    if settings.llm_base_url:
        print(f"  Base URL : {settings.llm_base_url}")
    if not settings.llm_ready:
        print("  ВНИМАНИЕ: LLM_API_KEY / ANTHROPIC_API_KEY не задан в .env")
    print("  Команды: /model — выбор модели, /new — новый диалог, /tools, /exit")
    print("=" * 64)
    print()

    while True:
        try:
            text = await asyncio.to_thread(input, "Вы: ")
        except (EOFError, KeyboardInterrupt):
            print("\nДо встречи!")
            return 0

        cmd = text.strip()
        if not cmd:
            continue
        if cmd in ("/exit", "/quit"):
            print("До встречи!")
            return 0
        if cmd == "/new":
            print("Ассистент:", await new_dialog(user.id, channel="cli"))
            continue
        if cmd == "/model" or cmd.startswith("/model "):
            arg = cmd[len("/model"):].strip()
            if not arg:
                active = await get_active_model(user.id)
                print(f"Текущая модель: {active}")
                try:
                    cached_models = await get_available_models()
                except Exception as error:  # noqa: BLE001
                    print(f"Не удалось получить список моделей с API: {error}")
                    print("Можно указать модель вручную: /model <id_модели>")
                    continue
                if not cached_models:
                    print("API вернул пустой список моделей.")
                else:
                    print(f"Доступные модели ({len(cached_models)}):")
                    for idx, m in enumerate(cached_models, start=1):
                        mark = " ← текущая" if m == active else ""
                        print(f"  {idx:>2}. {m}{mark}")
                    print("Чтобы сменить: /model <номер или ID>")
                continue

            chosen = arg
            if arg.isdigit() and cached_models:
                num = int(arg)
                if 1 <= num <= len(cached_models):
                    chosen = cached_models[num - 1]
            saved = await set_active_model(chosen, user_id=user.id)
            print(f"Модель изменена на: {saved}")
            continue
        if cmd == "/tools":
            if not REGISTRY:
                print("Инструменты не зарегистрированы.")
            else:
                for tool in REGISTRY.values():
                    mark = " [опасный]" if tool.dangerous else ""
                    print(f"  • {tool.name}{mark} — {tool.description}")
            continue

        answer = await handle_message(user.id, "cli", cmd)
        print(f"Ассистент: {answer}\n")
        await _handle_pending_actions(user.id)


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(run_cli()))
    except KeyboardInterrupt:
        print("\nДо встречи!")
        sys.exit(0)
