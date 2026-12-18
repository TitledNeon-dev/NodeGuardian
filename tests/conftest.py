"""Общие фикстуры тестов.

Каждый тест работает со своей временной базой SQLite в отдельном файле
и изолирован от локального .env, поэтому тесты воспроизводимы на любой машине.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from app.config import Settings, get_settings
from app.core.claude_client import reset_client
from app.storage import db

_ENV_KEYS_TO_ISOLATE = (
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_PROXY",
    "ANTHROPIC_API_KEY",
    "LLM_PROVIDER",
    "LLM_API_KEY",
    "LLM_BASE_URL",
    "ALLOWED_TELEGRAM_IDS",
    "MAIN_MODEL",
    "FAST_MODEL",
    "WEB_SECRET_KEY",
    "WEB_HOST",
    "WEB_PORT",
    "WEB_BASE_PATH",
    "WEB_PUBLIC_URL",
    "DATABASE_URL",
    "TIMEZONE",
)


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch: pytest.MonkeyPatch):
    """Отключает чтение локального .env в тестах, чтобы секреты не влияли на проверки."""
    for key in _ENV_KEYS_TO_ISOLATE:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    get_settings.cache_clear()
    reset_client()
    yield
    get_settings.cache_clear()
    reset_client()


@pytest_asyncio.fixture
async def database(tmp_path) -> AsyncIterator[str]:
    """Создаёт временную базу, отдаёт её адрес и убирает движок после теста."""
    url = f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    await db.init_db(url)
    try:
        yield url
    finally:
        await db.reset_engine()


@pytest_asyncio.fixture
async def user(database: str):
    """Пользователь для тестов истории, задач и кодов входа."""
    return await db.get_or_create_user(telegram_id=111111111, name="Иван")
