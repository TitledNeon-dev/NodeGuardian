"""Запуск разрешённых скриптов из белого списка (разделы 6 и 9 плана).

Безопасность:
  • инструмент помечен dangerous=True — ядро не запускает его без подтверждения;
  • принимается только имя файла внутри папки scripts_whitelist/;
  • любые попытки выйти за пределы папки (.., /, \\) отклоняются.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from app.tools.base import Tool, register

WHITELIST_DIR = Path(__file__).resolve().parents[2] / "scripts_whitelist"
_SCRIPT_TIMEOUT_SECONDS = 30.0


def list_allowed_scripts(whitelist_dir: Path | None = None) -> list[str]:
    """Возвращает отсортированный список имён .py-скриптов в белом списке."""
    folder = whitelist_dir or WHITELIST_DIR
    if not folder.exists():
        return []
    return sorted(p.name for p in folder.iterdir() if p.is_file() and p.suffix == ".py")


def resolve_whitelisted_script(name: str, whitelist_dir: Path | None = None) -> Path:
    """Проверяет имя скрипта и возвращает безопасный путь внутри scripts_whitelist/."""
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("Не указано имя скрипта.")
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned or Path(cleaned).name != cleaned:
        raise ValueError("Недопустимое имя скрипта: разрешены только файлы из scripts_whitelist/.")
    if not cleaned.endswith(".py"):
        raise ValueError("Разрешён запуск только Python-скриптов (.py) из scripts_whitelist/.")

    folder = (whitelist_dir or WHITELIST_DIR).resolve()
    target = (folder / cleaned).resolve()
    if target.parent != folder or not target.is_file():
        available = list_allowed_scripts(folder)
        hint = f" Доступные скрипты: {', '.join(available)}." if available else ""
        raise ValueError(f"Скрипт «{cleaned}» не найден в белом списке.{hint}")
    return target


async def run_script(name: str, *, whitelist_dir: Path | None = None) -> str:
    """Запускает разрешённый скрипт из папки scripts_whitelist/."""
    try:
        script_path = resolve_whitelisted_script(name, whitelist_dir=whitelist_dir)
    except ValueError as error:
        return f"Ошибка: {error}"

    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            str(script_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=_SCRIPT_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return f"Скрипт «{script_path.name}» превысил таймаут ({_SCRIPT_TIMEOUT_SECONDS:.0f} с)."

    out_text = stdout.decode("utf-8", errors="replace").strip()
    err_text = stderr.decode("utf-8", errors="replace").strip()

    parts = [f"Скрипт «{script_path.name}» завершён (код выхода: {proc.returncode})."]
    if out_text:
        parts.append(f"Вывод:\n{out_text}")
    if err_text:
        parts.append(f"Ошибки:\n{err_text}")
    return "\n".join(parts)


def register_script_tools() -> None:
    """Регистрирует опасный инструмент run_script в реестре."""
    register(
        Tool(
            name="run_script",
            description=(
                "Запускает разрешённый скрипт автоматизации из папки scripts_whitelist/ "
                "(например, cleanup_temp.py для очистки временных файлов). "
                "Опасное действие: выполняется только после подтверждения пользователем."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Имя файла скрипта из scripts_whitelist/, например cleanup_temp.py.",
                    }
                },
                "required": ["name"],
                "additionalProperties": False,
            },
            handler=run_script,
            dangerous=True,
        )
    )


register_script_tools()
