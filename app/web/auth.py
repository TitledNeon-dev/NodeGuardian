"""Авторизация веб-интерфейса и проверка токенов агентов (разделы 7.3 и 9 плана).

Вход в веб:
  1. Пользователь получает одноразовый 6-значный код (командой /login в Telegram
     или локально: `python -m app.web.auth code`).
  2. Вводит код на /login — код проверяется по SHA-256 хэшу, сразу удаляется,
     и браузер получает подписанную HttpOnly cookie с сессией на 7 дней.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
import sys
import time
from datetime import timedelta

from fastapi import HTTPException, Request, status

from app.config import get_settings
from app.storage import db
from app.storage.models import Agent, User, utcnow
from app.storage.security import generate_login_code, hash_secret

SESSION_COOKIE_NAME = "assistant_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600
LOGIN_CODE_TTL_MINUTES = 5

# Запасной ключ на время жизни процесса, если WEB_SECRET_KEY не задан в .env.
_EPHEMERAL_SECRET = secrets.token_hex(32)


def _signing_key() -> bytes:
    raw = get_settings().web_secret_key.strip()
    return (raw or _EPHEMERAL_SECRET).encode("utf-8")


def create_session_token(user_id: int, ttl_seconds: int = SESSION_TTL_SECONDS) -> str:
    """Создаёт подписанный токен сессии (HMAC-SHA256) для HttpOnly cookie."""
    payload = {"uid": user_id, "exp": int(time.time()) + ttl_seconds}
    encoded = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
    sig = hmac.new(_signing_key(), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{sig}"


def verify_session_token(token: str | None) -> int | None:
    """Проверяет подпись и срок действия токена сессии; возвращает user_id или None."""
    if not token or "." not in token:
        return None
    encoded, sig = token.rsplit(".", 1)
    expected = hmac.new(_signing_key(), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(encoded.encode("ascii")).decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if int(data.get("exp", 0)) <= int(time.time()):
        return None
    uid = data.get("uid")
    return int(uid) if isinstance(uid, int) else None


async def verify_and_consume_login_code(code: str) -> User | None:
    """Проверяет одноразовый 6-значный код входа и возвращает пользователя."""
    cleaned = code.strip().replace(" ", "").replace("-", "")
    if not cleaned:
        return None
    record = await db.consume_login_code(hash_secret(cleaned))
    if record is None:
        return None
    return await db.get_user_by_id(record.user_id)


async def issue_login_code_for_user(user_id: int) -> str:
    """Генерирует и сохраняет одноразовый 6-значный код входа на 5 минут."""
    code = generate_login_code()
    expires = utcnow() + timedelta(minutes=LOGIN_CODE_TTL_MINUTES)
    await db.delete_login_codes(user_id)
    await db.add_login_code(user_id, hash_secret(code), expires)
    return code


async def get_optional_user(request: Request) -> User | None:
    """Возвращает авторизованного пользователя из cookie или None."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    user_id = verify_session_token(token)
    if user_id is None:
        return None
    return await db.get_user_by_id(user_id)


async def require_user(request: Request) -> User:
    """Зависимость FastAPI: требует действующую сессию, иначе 401."""
    user = await get_optional_user(request)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Требуется вход в систему.",
        )
    return user


async def require_agent(request: Request) -> Agent:
    """Зависимость FastAPI для POST /api/metrics: проверяет Bearer-токен агента."""
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Отсутствует заголовок Authorization: Bearer <token>.",
        )
    raw_token = header[len("Bearer ") :].strip()
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Пустой токен агента.",
        )
    agent = await db.get_agent_by_token_hash(hash_secret(raw_token))
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Неверный токен агента.",
        )
    return agent


async def _cli_issue_code() -> int:
    """Локальный помощник для выдачи кода входа без Telegram (для отладки/защиты)."""
    await db.init_db()
    settings = get_settings()
    tg_id = next(iter(settings.allowed_ids), 0)
    user = await db.get_or_create_user(telegram_id=tg_id, name="Владелец")
    code = await issue_login_code_for_user(user.id)
    print(f"Одноразовый код входа (действует {LOGIN_CODE_TTL_MINUTES} мин): {code}")
    print(f"Откройте: {settings.public_web_base}/login")
    return 0


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "code":
        sys.exit(asyncio.run(_cli_issue_code()))
    print("Использование: python -m app.web.auth code")
