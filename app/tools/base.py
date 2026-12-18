"""Контракт инструмента ассистента (раздел 6.1 плана).

Инструмент — асинхронная функция Python с описанием и JSON-схемой параметров.
По описанию Claude решает, когда его вызывать, поэтому описание пишется
для модели: что делает инструмент и в каких ситуациях он нужен.

Все инструменты регистрируются в общем реестре REGISTRY. Ядро передаёт
описания в Claude API, а по имени находит функцию для выполнения.
"""

from __future__ import annotations

import contextvars
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

# Текущий пользователь, от имени которого вызываются инструменты (безопаснее,
# чем передавать user_id через аргументы модели).
current_user_id: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "current_user_id",
    default=None,
)

# Ограничение длины результата: длинный вывод инструмента съедает токены
# и удорожает запрос, а модели обычно достаточно начала.
MAX_RESULT_LENGTH = 4000


@dataclass
class Tool:
    """Описание одного инструмента ассистента."""

    name: str
    # Для Claude: что делает инструмент и когда его вызывать.
    description: str
    # JSON Schema параметров. Для инструмента без параметров — пустой object.
    input_schema: dict[str, Any]
    # async-функция, возвращает текст — его увидит модель.
    handler: Callable[..., Awaitable[str]]
    # Требуется подтверждение пользователя перед выполнением (раздел 6.3).
    dangerous: bool = False

    def to_api(self) -> dict[str, Any]:
        """Представление инструмента для параметра tools в Claude API."""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }


REGISTRY: dict[str, Tool] = {}


def register(tool: Tool) -> Tool:
    """Добавляет инструмент в реестр. Повторная регистрация заменяет старую версию."""
    if not tool.name or not tool.name.replace("_", "").isalnum() or tool.name != tool.name.lower():
        raise ValueError(f"Недопустимое имя инструмента: {tool.name!r}. Нужен snake_case из латиницы.")
    if not tool.description.strip():
        raise ValueError(f"У инструмента {tool.name} пустое описание: Claude не поймёт, когда его вызывать.")
    if tool.input_schema.get("type") != "object":
        raise ValueError(f"У инструмента {tool.name} схема параметров должна иметь type=object.")
    REGISTRY[tool.name] = tool
    return tool


def unregister(name: str) -> Tool | None:
    """Убирает инструмент из реестра. Нужно для тестов."""
    return REGISTRY.pop(name, None)


def tools_for_api(exclude: set[str] | frozenset[str] | None = None) -> list[dict[str, Any]]:
    """Описания всех инструментов в порядке регистрации — для Claude API."""
    skip = exclude or set()
    return [tool.to_api() for name, tool in REGISTRY.items() if name not in skip]


async def run_tool(name: str, arguments: dict[str, Any] | None = None) -> str:
    """Выполняет инструмент по имени и возвращает текст результата.

    Ошибки не пробрасываются наверх: модель должна увидеть понятное сообщение
    и суметь объяснить проблему пользователю (раздел 5.5 плана).
    """
    tool = REGISTRY.get(name)
    if tool is None:
        logger.warning("Запрошен неизвестный инструмент: %s", name)
        return f"Ошибка: инструмент «{name}» не найден."

    try:
        result = await tool.handler(**(arguments or {}))
    except TypeError as error:
        # Чаще всего это неверные параметры от модели — отвечаем без стека.
        logger.warning("Неверные параметры инструмента %s: %s", name, error)
        return f"Ошибка: неверные параметры для инструмента «{name}»: {error}"
    except Exception as error:  # noqa: BLE001 — инструмент не должен ронять диалог
        logger.exception("Инструмент %s завершился с ошибкой", name)
        return f"Ошибка инструмента «{name}»: {error}"

    text = result if isinstance(result, str) else str(result)
    if len(text) > MAX_RESULT_LENGTH:
        text = text[:MAX_RESULT_LENGTH] + "\n…(результат сокращён)"
    return text
