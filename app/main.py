"""Точка входа: запускает ядро, инструменты, планировщик, веб-сервер и Telegram-бота.

Использование:
    python -m app.main          — полный запуск (веб-интерфейс + планировщик + бот)
    python -m app.main --check  — проверка настроек, БД и инструментов без запуска серверов
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from contextlib import suppress

import uvicorn

from app.automation.scheduler import scheduler
from app.bot.runner import run_bot
from app.config import get_settings
from app.storage import db
from app.tools import REGISTRY, register_all_tools
from app.web.server import create_app

logger = logging.getLogger("assistant")

# Части системы и этапы плана (раздел 10).
PARTS = [
    ("Основа и хранилище", 0, "готово"),
    ("Ядро (универсальный LLM, память)", 2, "готово"),
    ("Инструменты мониторинга", 3, "готово"),
    ("Telegram-бот и выбор модели", 4, "готово"),
    ("Автоматизация, отчёты и алерты", 5, "готово"),
    ("Удалённый мониторинг (агенты)", 6, "готово"),
    ("Веб-интерфейс и дашборд", 7, "готово"),
    ("Тесты, безопасность, Docker", 9, "готово"),
]


def setup_logging() -> None:
    """Единый формат журнала: время, уровень, сообщение."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )


def print_banner() -> None:
    """Показывает настройки без секретов и готовность частей системы."""
    settings = get_settings()
    info = settings.describe()
    print()
    print("=" * 68)
    print("  NodeGuardian — ИИ-ассистент мониторинга и автоматизации")
    print("=" * 68)
    print(f"  Провайдер LLM      : {info['llm_provider']} ({info['llm_base_url']})")
    print(f"  Модель для диалога : {info['main_model']}")
    print(f"  Быстрая модель     : {info['fast_model']}")
    print(f"  Часовой пояс       : {info['timezone']}")
    print(f"  База данных        : {info['database']}")
    print(f"  Веб-интерфейс      : {settings.public_web_base} (локально {settings.web_host}:{settings.web_port})")
    print(f"  Пользователей      : {info['allowed_ids']}")
    print(f"  Ключ Telegram      : {'есть' if info['telegram_ready'] else 'нет'}")
    print(f"  Ключ LLM API       : {'есть' if info['llm_ready'] else 'нет'}")
    print(f"  Инструментов       : {len(REGISTRY)}")
    print()
    print("  Части системы:")
    for name, stage, state in PARTS:
        print(f"   • {name:<34} этап {stage:<2} — {state}")
    print()
    if not info["telegram_ready"]:
        print("  Подсказка: TELEGRAM_BOT_TOKEN не задан — запустятся веб и планировщик.")
        print("  Код входа в веб без Telegram: python -m app.web.auth code")
    if not info["llm_ready"]:
        print("  Подсказка: задайте LLM_API_KEY (или ANTHROPIC_API_KEY) в файле .env.")
    print("=" * 68)
    print()


async def check_database() -> None:
    """Создаёт базу и проверяет, что таблицы отвечают на запросы."""
    await db.init_db()
    async with db.session() as session_db:
        tasks_count = len(await db.get_active_tasks(db=session_db))
    logger.info("Проверка базы: таблицы готовы, активных задач — %s", tasks_count)


async def run_services(*, enable_web: bool = True, enable_bot: bool = True) -> int:
    """Запускает планировщик, веб-сервер FastAPI и Telegram-бота параллельно."""
    settings = get_settings()
    await scheduler.start()

    tasks: list[asyncio.Task[object]] = []
    uvicorn_server: uvicorn.Server | None = None

    if enable_web:
        config = uvicorn.Config(
            create_app(),
            host=settings.web_host,
            port=settings.web_port,
            log_level="warning",
        )
        uvicorn_server = uvicorn.Server(config)
        # Отключаем встроенные обработчики сигналов uvicorn, чтобы Ctrl+C управлял asyncio.
        uvicorn_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        logger.info("Веб-сервер запущен: http://%s:%s", settings.web_host, settings.web_port)
        tasks.append(asyncio.create_task(uvicorn_server.serve(), name="web_server"))

    if enable_bot and settings.telegram_bot_token.strip():
        tasks.append(asyncio.create_task(run_bot(), name="telegram_bot"))

    if not tasks:
        logger.info("Серверные каналы отключены; завершение работы.")
        scheduler.shutdown()
        return 0

    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        pass
    finally:
        if uvicorn_server is not None:
            uvicorn_server.should_exit = True
        for task in tasks:
            if not task.done():
                task.cancel()
        with suppress(Exception):
            await asyncio.gather(*tasks, return_exceptions=True)
        scheduler.shutdown()

    return 0


async def main(argv: list[str] | None = None) -> int:
    """Точка входа приложения. Возвращает код выхода: 0 — успех."""
    parser = argparse.ArgumentParser(description="ИИ-ассистент мониторинга и автоматизации")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Проверить настройки, базу и инструменты и сразу выйти",
    )
    parser.add_argument("--no-web", action="store_true", help="Не запускать веб-интерфейс")
    parser.add_argument("--no-bot", action="store_true", help="Не запускать Telegram-бота")
    args = parser.parse_args(argv)

    setup_logging()
    logger.info("Запуск ассистента")
    register_all_tools()

    try:
        await check_database()
    except Exception as error:  # noqa: BLE001 — показываем причину, а не стек
        logger.error("Не удалось подготовить базу данных: %s", error)
        return 1

    print_banner()
    if args.check:
        return 0

    return await run_services(enable_web=not args.no_web, enable_bot=not args.no_bot)


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        logger.info("Остановлено пользователем")
        sys.exit(0)
