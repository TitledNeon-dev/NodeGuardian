"""Сетевые инструменты мониторинга: проверка сайтов и ping хостов (этап 3 плана)."""

from __future__ import annotations

import asyncio
import platform
import re
import time
from urllib.parse import urlparse

import httpx

from app.tools.base import Tool, register

# Разрешённые символы в имени хоста или IP-адресе (защита от подстановки аргументов).
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-:]{0,252}$")
_HTTP_TIMEOUT_SECONDS = 10.0
_PING_TIMEOUT_SECONDS = 12.0


def _normalize_url(raw_url: str) -> str:
    """Добавляет https://, если схема не указана, и проверяет допустимость URL."""
    url = raw_url.strip()
    if not url:
        raise ValueError("URL не может быть пустым.")
    if "://" not in url:
        url = f"https://{url}"
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Поддерживаются только http и https, получено: {parsed.scheme!r}.")
    if not parsed.netloc:
        raise ValueError(f"Некорректный адрес сайта: {raw_url!r}.")
    return url


async def check_website(url: str) -> str:
    """Проверяет доступность сайта: HTTP-статус, время ответа и итоговый URL."""
    try:
        target = _normalize_url(url)
    except ValueError as error:
        return f"Ошибка: {error}"

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(
            timeout=_HTTP_TIMEOUT_SECONDS,
            follow_redirects=True,
        ) as client:
            response = await client.get(target)
    except httpx.TimeoutException:
        return f"Сайт {target} не ответил за {_HTTP_TIMEOUT_SECONDS:.0f} с (таймаут)."
    except httpx.ConnectError as error:
        return f"Не удалось подключиться к {target}: {error}"
    except httpx.HTTPError as error:
        return f"Ошибка при проверке {target}: {error}"

    elapsed_ms = (time.perf_counter() - started) * 1000
    status_label = "доступен" if response.status_code < 400 else "ответил с ошибкой"
    return (
        f"Сайт {target} {status_label}.\n"
        f"HTTP-статус: {response.status_code}\n"
        f"Время ответа: {elapsed_ms:.0f} мс\n"
        f"Итоговый адрес: {response.url}"
    )


def _normalize_host(raw_host: str) -> str:
    """Извлекает имя хоста и проверяет его на безопасность."""
    host = raw_host.strip()
    if "://" in host:
        host = urlparse(host).hostname or ""
    else:
        host = host.split("/")[0].strip()

    if not host or not _HOST_RE.match(host):
        raise ValueError(
            f"Некорректное имя хоста или IP-адрес: {raw_host!r}. "
            "Допустимы только латинские буквы, цифры, точки, дефисы и двоеточия."
        )
    return host


def _decode_ping_output(raw: bytes) -> str:
    """Декодирует вывод системной утилиты ping (на Windows часто cp866)."""
    if platform.system().lower() == "windows":
        try:
            return raw.decode("cp866")
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", errors="replace")


async def ping_host(host: str) -> str:
    """Проверяет доступность компьютера или сервера в сети с помощью системного ping."""
    try:
        target = _normalize_host(host)
    except ValueError as error:
        return f"Ошибка: {error}"

    is_windows = platform.system().lower() == "windows"
    cmd = ["ping", "-n", "3", "-w", "2000", target] if is_windows else ["ping", "-c", "3", "-W", "2", target]

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=_PING_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return f"Хост {target} не ответил за {_PING_TIMEOUT_SECONDS:.0f} с."
    except FileNotFoundError:
        return "Ошибка: утилита ping не найдена в системе."

    output = _decode_ping_output(stdout or stderr).strip()
    reachable = proc.returncode == 0
    state = "доступен" if reachable else "недоступен"

    # Берём краткую сводку (последние непустые строки вывода ping).
    summary_lines = [line.strip() for line in output.splitlines() if line.strip()][-4:]
    summary = "\n".join(summary_lines)
    return f"Хост {target} {state}.\n{summary}" if summary else f"Хост {target} {state}."


def register_network_tools() -> None:
    """Регистрирует сетевые инструменты мониторинга в реестре."""
    register(
        Tool(
            name="check_website",
            description=(
                "Проверяет, открывается ли сайт: возвращает HTTP-статус и время ответа в миллисекундах. "
                "Вызывай, когда спрашивают, работает ли сайт или как быстро он отвечает."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Адрес сайта, например https://example.com или example.com.",
                    }
                },
                "required": ["url"],
                "additionalProperties": False,
            },
            handler=check_website,
        )
    )
    register(
        Tool(
            name="ping_host",
            description=(
                "Проверяет доступность компьютера, сервера или IP-адреса в сети через ping. "
                "Вызывай, когда нужно проверить, отвечает ли хост в сети."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "host": {
                        "type": "string",
                        "description": "Доменное имя или IP-адрес, например 8.8.8.8 или example.com.",
                    }
                },
                "required": ["host"],
                "additionalProperties": False,
            },
            handler=ping_host,
        )
    )


register_network_tools()
