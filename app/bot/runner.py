"""Создание и запуск Telegram-бота в режиме long polling (раздел 7.2 плана)."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
from aiogram.types import BotCommand

from app.automation.notifier import set_notifier
from app.bot.handlers import AllowListMiddleware, router
from app.config import get_settings

logger = logging.getLogger(__name__)

BOT_COMMANDS = [
    BotCommand(command="start", description="Главное меню и статус"),
    BotCommand(command="status", description="Мгновенный статус сервера"),
    BotCommand(command="model", description="Выбрать модель ИИ с API-ключа"),
    BotCommand(command="tasks", description="Напоминания, отчёты и сайты"),
    BotCommand(command="alerts", description="История предупреждений (24ч)"),
    BotCommand(command="login", description="Одноразовый код входа в веб"),
    BotCommand(command="new", description="Начать новый диалог"),
    BotCommand(command="help", description="Справка и примеры запросов"),
]


def create_bot_and_dispatcher(
    token: str | None = None,
    proxy: str | None = None,
) -> tuple[Bot, Dispatcher]:
    """Создаёт экземпляры Bot и Dispatcher с белым списком и обработчиками."""
    settings = get_settings()
    bot_token = (token or settings.telegram_bot_token).strip()
    bot_proxy = (proxy if proxy is not None else settings.telegram_proxy).strip()

    session = AiohttpSession(proxy=bot_proxy) if bot_proxy else None
    bot = Bot(
        token=bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    middleware = AllowListMiddleware()
    dp.message.middleware(middleware)
    dp.callback_query.middleware(middleware)
    dp.include_router(router)
    return bot, dp


async def run_bot() -> None:
    """Запускает Telegram-бота в режиме long polling с автопереподключением.

    Если api.telegram.org временно недоступен (например, не включён VPN или прокси),
    бот не роняет веб-сервер и планировщик, а повторяет попытку каждые 10 секунд.
    """
    settings = get_settings()
    if not settings.telegram_bot_token.strip():
        logger.info("TELEGRAM_BOT_TOKEN не задан — Telegram-бот не запускается")
        return

    bot, dp = create_bot_and_dispatcher(settings.telegram_bot_token, settings.telegram_proxy)

    async def _send_notification(telegram_id: int, text: str) -> None:
        await bot.send_message(chat_id=telegram_id, text=text, parse_mode=ParseMode.HTML)

    try:
        while True:
            try:
                me = await bot.get_me()
                await bot.set_my_commands(BOT_COMMANDS)
                set_notifier(_send_notification)
                logger.info("Telegram-бот @%s запущен (long polling)", me.username)
                await dp.start_polling(bot, handle_signals=False)
                break
            except TelegramUnauthorizedError:
                logger.error("Неверный TELEGRAM_BOT_TOKEN — проверьте токен от @BotFather в .env")
                break
            except (TelegramNetworkError, OSError, asyncio.TimeoutError) as error:
                set_notifier(None)
                logger.warning(
                    "Нет связи с api.telegram.org (%s). Включите VPN или задайте TELEGRAM_PROXY в .env. "
                    "Повтор через 10 с… (веб-интерфейс продолжает работать)",
                    error,
                )
                await asyncio.sleep(10)
    except asyncio.CancelledError:
        pass
    finally:
        set_notifier(None)
        await bot.session.close()
        logger.info("Telegram-бот остановлен")
