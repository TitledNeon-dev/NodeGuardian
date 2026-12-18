"""Инструменты мониторинга локального сервера: состояние и процессы (этап 3 плана).

Медленные вызовы psutil выполняются через asyncio.to_thread, чтобы не блокировать
цикл событий Telegram-бота и веб-сервера (раздел 11.1 плана).
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import psutil

from app.tools.base import Tool, register

_BYTES_IN_GB = 1024**3


def _format_uptime(seconds: float) -> str:
    """Переводит время работы системы в секундах в читаемый вид."""
    total_minutes = max(0, int(seconds // 60))
    days, rem = divmod(total_minutes, 24 * 60)
    hours, minutes = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days} дн.")
    if hours or days:
        parts.append(f"{hours} ч.")
    parts.append(f"{minutes} мин.")
    return " ".join(parts)


def _collect_system_status() -> str:
    """Синхронный сбор метрик CPU, RAM, диска и времени работы."""
    cpu = psutil.cpu_percent(interval=0.5)
    ram = psutil.virtual_memory()
    disk_root = Path.cwd().anchor or "/"
    disk = psutil.disk_usage(disk_root)
    uptime = _format_uptime(time.time() - psutil.boot_time())

    ram_used = ram.used / _BYTES_IN_GB
    ram_total = ram.total / _BYTES_IN_GB
    disk_free = disk.free / _BYTES_IN_GB
    disk_total = disk.total / _BYTES_IN_GB

    return (
        f"CPU: {cpu:.1f}%\n"
        f"RAM: {ram.percent:.1f}% ({ram_used:.1f} / {ram_total:.1f} ГБ)\n"
        f"Диск ({disk_root}): {disk.percent:.1f}% занято (свободно {disk_free:.1f} из {disk_total:.1f} ГБ)\n"
        f"Время работы: {uptime}"
    )


async def get_system_status() -> str:
    """Возвращает текущую загрузку процессора, памяти, диска и uptime сервера."""
    return await asyncio.to_thread(_collect_system_status)


def _collect_top_processes(limit: int, sort_by: str) -> str:
    """Синхронный сбор самых ресурсоёмких процессов."""
    # Первый проход инициализирует счётчик CPU, пауза 0.2 с даёт реальную нагрузку.
    procs: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name", "memory_percent"]):
        try:
            proc.cpu_percent(interval=None)
            procs.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    if sort_by == "cpu":
        time.sleep(0.2)

    rows: list[tuple[int, str, float, float]] = []
    for proc in procs:
        try:
            cpu = proc.cpu_percent(interval=None)
            mem = proc.memory_percent() or 0.0
            name = proc.name() or "unknown"
            # Пропускаем системный процесс бездействия на Windows (System Idle Process).
            if proc.pid == 0 or name.lower() == "system idle process":
                continue
            rows.append((proc.pid, name, float(cpu), float(mem)))
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    key_index = 2 if sort_by == "cpu" else 3
    rows.sort(key=lambda item: item[key_index], reverse=True)
    top = rows[:limit]

    if not top:
        return "Не удалось получить список процессов."

    title = "CPU" if sort_by == "cpu" else "памяти"
    lines = [f"Топ-{len(top)} процессов по {title}:"]
    for idx, (pid, name, cpu, mem) in enumerate(top, start=1):
        lines.append(f"{idx}. {name} (PID {pid}) — CPU: {cpu:.1f}%, RAM: {mem:.1f}%")
    return "\n".join(lines)


async def list_top_processes(limit: int = 5, sort_by: str = "cpu") -> str:
    """Возвращает самые «тяжёлые» процессы по CPU или памяти."""
    safe_limit = max(1, min(int(limit), 20))
    metric = sort_by.strip().lower()
    if metric not in ("cpu", "memory"):
        return "Ошибка: параметр sort_by должен быть 'cpu' или 'memory'."
    return await asyncio.to_thread(_collect_top_processes, safe_limit, metric)


def register_system_tools() -> None:
    """Регистрирует инструменты мониторинга локального сервера в реестре."""
    register(
        Tool(
            name="get_system_status",
            description=(
                "Текущая загрузка процессора (CPU), памяти (RAM), диска и время работы "
                "сервера, на котором работает ассистент. Вызывай, когда спрашивают о "
                "состоянии, нагрузке или «как дела у сервера»."
            ),
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            handler=get_system_status,
        )
    )
    register(
        Tool(
            name="list_top_processes",
            description=(
                "Список самых «тяжёлых» процессов на сервере по загрузке процессора (cpu) "
                "или памяти (memory). Вызывай, когда спрашивают, какие программы грузят "
                "процессор или занимают память."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Сколько процессов показать (от 1 до 20, по умолчанию 5).",
                        "minimum": 1,
                        "maximum": 20,
                    },
                    "sort_by": {
                        "type": "string",
                        "enum": ["cpu", "memory"],
                        "description": "По чему сортировать: 'cpu' или 'memory'.",
                    },
                },
                "additionalProperties": False,
            },
            handler=list_top_processes,
        )
    )


register_system_tools()
