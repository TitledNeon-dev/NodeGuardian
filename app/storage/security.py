"""Криптографические утилиты для хэширования токенов агентов и кодов входа (раздел 9 плана).

Токены агентов и одноразовые коды входа никогда не хранятся в базе в открытом виде —
в SQLite записывается только SHA-256 хэш, а сравнение выполняется за постоянное время.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets


def hash_secret(value: str) -> str:
    """Возвращает SHA-256 хэш секретной строки в шестнадцатеричном виде."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def verify_secret(value: str, expected_hash: str) -> bool:
    """Безопасное сравнение секрета с сохранённым хэшем."""
    return hmac.compare_digest(hash_secret(value), expected_hash)


def generate_agent_token() -> str:
    """Генерирует криптостойкий токен для удалённого агента мониторинга."""
    return f"agt_{secrets.token_urlsafe(32)}"


def generate_login_code() -> str:
    """Генерирует одноразовый 6-значный цифровой код для входа в веб-интерфейс."""
    return f"{secrets.randbelow(1_000_000):06d}"
