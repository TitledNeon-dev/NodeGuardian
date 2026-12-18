"""Тесты контракта инструментов (раздел 6.1 плана)."""

from __future__ import annotations

import pytest

from app.tools.base import MAX_RESULT_LENGTH, REGISTRY, Tool, register, run_tool, tools_for_api, unregister


async def _echo(text: str = "ok") -> str:
    """Тестовый инструмент: возвращает переданный текст."""
    return text


def _make_tool(name: str = "test_echo", **kwargs) -> Tool:
    """Собирает инструмент с разумными значениями по умолчанию."""
    defaults = dict(
        name=name,
        description="Тестовый инструмент для проверки контракта.",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        handler=_echo,
    )
    defaults.update(kwargs)
    return Tool(**defaults)


@pytest.fixture(autouse=True)
def clean_registry():
    """После каждого теста реестр возвращается в исходное состояние."""
    before = dict(REGISTRY)
    yield
    REGISTRY.clear()
    REGISTRY.update(before)


def test_to_api_returns_three_fields():
    """В Claude API инструмент описывается именем, описанием и схемой."""
    tool = _make_tool()

    assert tool.to_api() == {
        "name": "test_echo",
        "description": "Тестовый инструмент для проверки контракта.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    }


def test_register_adds_tool_and_tools_for_api_lists_it():
    """Зарегистрированный инструмент попадает в список для модели."""
    register(_make_tool())

    assert "test_echo" in REGISTRY
    names = [tool["name"] for tool in tools_for_api()]
    assert "test_echo" in names


def test_register_rejects_bad_name():
    """Имя инструмента — snake_case из латиницы, как требует Claude API."""
    with pytest.raises(ValueError, match="snake_case"):
        register(_make_tool(name="ПлохоеИмя"))


def test_register_rejects_empty_description():
    """Без описания модель не поймёт, когда вызывать инструмент."""
    with pytest.raises(ValueError, match="описание"):
        register(_make_tool(description="   "))


def test_register_rejects_non_object_schema():
    """Схема параметров обязана описывать объект."""
    with pytest.raises(ValueError, match="type=object"):
        register(_make_tool(input_schema={"type": "string"}))


async def test_run_tool_calls_handler_with_arguments():
    """Аргументы от модели передаются в функцию инструмента."""
    register(_make_tool())

    assert await run_tool("test_echo", {"text": "привет"}) == "привет"


async def test_run_tool_reports_unknown_tool():
    """Неизвестный инструмент — понятное сообщение, а не исключение."""
    result = await run_tool("нет_такого", {})

    assert "не найден" in result


async def test_run_tool_reports_bad_arguments():
    """Неверные параметры не роняют диалог: модель получит текст ошибки."""
    register(_make_tool())

    result = await run_tool("test_echo", {"unknown_param": 1})

    assert result.startswith("Ошибка")
    assert "test_echo" in result


async def test_run_tool_catches_handler_exception():
    """Исключение внутри инструмента превращается в текст для модели."""

    async def broken() -> str:
        raise RuntimeError("диск недоступен")

    register(_make_tool(handler=broken))

    result = await run_tool("test_echo", {})

    assert "Ошибка инструмента" in result
    assert "диск недоступен" in result


async def test_run_tool_truncates_long_result():
    """Слишком длинный результат сокращается, чтобы не тратить токены."""

    async def long_output() -> str:
        return "я" * (MAX_RESULT_LENGTH + 100)

    register(_make_tool(handler=long_output))

    result = await run_tool("test_echo", {})

    assert len(result) < MAX_RESULT_LENGTH + 100
    assert result.endswith("(результат сокращён)")


def test_unregister_removes_tool():
    """unregister убирает инструмент из реестра."""
    register(_make_tool())

    assert unregister("test_echo") is not None
    assert "test_echo" not in REGISTRY
    assert unregister("test_echo") is None


def test_dangerous_flag_defaults_to_false():
    """Опасным инструмент становится только явно (раздел 6.3 плана)."""
    assert _make_tool().dangerous is False
    assert _make_tool(dangerous=True).dangerous is True
