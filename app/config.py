"""Настройки приложения из переменных окружения и файла .env (раздел 4 плана).

Все секреты живут только в .env и никогда не попадают в код, логи и репозиторий
(раздел 9 плана). Файл .env.example — образец с пустыми значениями.

Приложение запускается и без .env: у всех полей есть безопасные значения
по умолчанию. Без ключей работают только те части, которым они не нужны,
поэтому `python -m app.main` на этапе 0 завершается без ошибок.
"""

from __future__ import annotations

from datetime import timezone as dt_timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Корень проекта ai-assistant/ — чтобы .env и data/ находились из любой папки запуска.
PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Настройки проекта. Имена полей в нижнем регистре, в .env — в верхнем."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- обязательные для работы каналов ---
    telegram_bot_token: str = ""
    telegram_proxy: str = ""
    anthropic_api_key: str = ""

    # --- универсальный LLM API (Anthropic или любой OpenAI-совместимый с base_url) ---
    # llm_provider: "auto" (определить автоматически), "anthropic" или "openai".
    llm_provider: str = "auto"
    llm_api_key: str = ""
    llm_base_url: str = ""

    # --- доступ ---
    # Список Telegram ID через запятую. Пустое значение = доступ закрыт всем.
    allowed_telegram_ids: str = ""

    # --- модели по умолчанию (можно менять на лету через /model) ---
    main_model: str = "claude-sonnet-5-5"
    fast_model: str = "claude-haiku-5-5"

    # --- веб-интерфейс ---
    web_secret_key: str = ""
    web_host: str = "127.0.0.1"
    web_port: int = 8000
    # Подпуть за обратным прокси, например "/panel" (пусто = корень сайта "/").
    web_base_path: str = ""
    # Публичный адрес панели для ссылок в боте (например "https://titledneon.ru/panel").
    web_public_url: str = ""

    # --- данные ---
    database_url: str = "sqlite+aiosqlite:///data/assistant.db"
    timezone: str = "Europe/Moscow"

    # --- поведение ассистента (значения по умолчанию из разделов 5.3 и 7.1) ---
    max_history_messages: int = Field(default=20, ge=1)
    rate_limit_per_minute: int = Field(default=10, ge=1)
    max_tool_steps: int = Field(default=8, ge=1, le=32)
    metrics_retention_days: int = Field(default=30, ge=1)

    @field_validator("allowed_telegram_ids")
    @classmethod
    def _check_allowed_ids(cls, value: str) -> str:
        """Проверяет, что в списке только числа: ошибку лучше увидеть при старте."""
        for chunk in value.replace(";", ",").split(","):
            chunk = chunk.strip()
            if chunk and not chunk.lstrip("-").isdigit():
                raise ValueError(
                    f"ALLOWED_TELEGRAM_IDS: «{chunk}» не похоже на Telegram ID. "
                    "Укажите числа через запятую."
                )
        return value

    @property
    def allowed_ids(self) -> frozenset[int]:
        """Telegram ID, которым разрешён доступ (раздел 9 плана)."""
        return frozenset(
            int(chunk) for chunk in self.allowed_telegram_ids.replace(";", ",").split(",") if chunk.strip()
        )

    def is_allowed(self, telegram_id: int | None) -> bool:
        """Пускать ли пользователя к ассистенту. Пустой список — не пускать никого."""
        return telegram_id is not None and telegram_id in self.allowed_ids

    @property
    def tz(self) -> Any:
        """Часовой пояс из настроек; UTC, если база часовых поясов недоступна."""
        try:
            return ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            return dt_timezone.utc

    @field_validator("llm_provider")
    @classmethod
    def _check_llm_provider(cls, value: str) -> str:
        """Проверяет допустимость провайдера LLM."""
        normalized = value.strip().lower() or "auto"
        if normalized not in ("auto", "anthropic", "openai"):
            raise ValueError(
                f"LLM_PROVIDER: «{value}» не поддерживается. Укажите auto, anthropic или openai."
            )
        return normalized

    @property
    def effective_api_key(self) -> str:
        """Активный API-ключ: приоритет у LLM_API_KEY, затем ANTHROPIC_API_KEY."""
        return (self.llm_api_key or self.anthropic_api_key).strip()

    @property
    def effective_provider(self) -> str:
        """Итоговый провайдер: 'anthropic' или 'openai' (OpenAI-совместимый)."""
        if self.llm_provider != "auto":
            return self.llm_provider
        base = self.llm_base_url.strip().lower()
        if base and "anthropic" not in base:
            return "openai"
        if self.llm_api_key and not self.llm_api_key.startswith("sk-ant-") and not self.anthropic_api_key:
            return "openai"
        return "anthropic"

    @property
    def llm_ready(self) -> bool:
        """Готов ли клиент LLM к работе (задан ключ или локальный OpenAI base_url)."""
        if self.effective_api_key:
            return True
        # Для локальных серверов (Ollama, LM Studio) ключ может быть не нужен, если задан base_url.
        return self.effective_provider == "openai" and bool(self.llm_base_url.strip())

    @property
    def normalized_web_base_path(self) -> str:
        """Нормализованный подпуть веб-интерфейса: '' или '/panel' без слэша в конце."""
        raw = self.web_base_path.strip().rstrip("/")
        if not raw or raw == "/":
            return ""
        return raw if raw.startswith("/") else f"/{raw}"

    @property
    def public_web_base(self) -> str:
        """Базовый URL веб-интерфейса для показа пользователю (в /login и баннере)."""
        pub = self.web_public_url.strip().rstrip("/")
        if pub:
            return pub
        return f"http://{self.web_host}:{self.web_port}{self.normalized_web_base_path}"

    def describe(self) -> dict[str, Any]:
        """Краткая сводка для баннера при старте. Секретов в ней нет."""
        return {
            "llm_provider": self.effective_provider,
            "llm_base_url": self.llm_base_url.strip() or "(по умолчанию)",
            "main_model": self.main_model,
            "fast_model": self.fast_model,
            "timezone": self.timezone,
            "database": self.database_url,
            "telegram_ready": bool(self.telegram_bot_token),
            "anthropic_ready": self.llm_ready,
            "llm_ready": self.llm_ready,
            "allowed_ids": len(self.allowed_ids),
        }


@lru_cache
def get_settings() -> Settings:
    """Возвращает единственный экземпляр настроек (читается один раз)."""
    return Settings()
