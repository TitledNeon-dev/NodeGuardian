"""Интеграционные и модульные тесты ядра ассистента (этап 2 плана).

Вызовы Claude API подменяются заглушкой FakeClaudeClient, которая возвращает
заранее подготовленные ответы (включая tool_use, refusal и ошибки сети).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import pytest

from app.core.assistant import (
    cancel_action,
    confirm_action,
    get_pending_actions,
    handle_message,
    reset_rate_limits,
)
from app.core.claude_client import PENDING_ACTIONS, ask_claude
from app.core.memory import maybe_summarize, sanitize_history
from app.storage import db
from app.tools.base import REGISTRY, Tool, register


class FakeMessagesAPI:
    """Подмена client.messages с очередью заранее заготовленных ответов."""

    def __init__(self, responses: list[Any]):
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeClaudeClient:
    """Подмена anthropic.AsyncAnthropic для тестов."""

    def __init__(self, responses: list[Any]):
        self.messages = FakeMessagesAPI(responses)


def _text_response(text: str, stop_reason: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        stop_reason=stop_reason,
    )


def _tool_use_response(call_id: str, name: str, tool_input: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        content=[
            SimpleNamespace(type="tool_use", id=call_id, name=name, input=tool_input),
        ],
        stop_reason="tool_use",
    )


@pytest.fixture(autouse=True)
def clean_core_state():
    """Сбрасывает реестр инструментов, лимиты частоты и очередь опасных действий."""
    before = dict(REGISTRY)
    reset_rate_limits()
    PENDING_ACTIONS.clear()
    yield
    REGISTRY.clear()
    REGISTRY.update(before)
    reset_rate_limits()
    PENDING_ACTIONS.clear()


async def test_handle_message_sends_cache_effort_and_saves_history(database: str, user):
    """Запрос уходит с кэшем системного промпта, effort=low и сохраняется в БД."""
    fake = FakeClaudeClient([_text_response("Всё отлично, сервер работает!")])

    answer = await handle_message(user.id, "telegram", "Привет!", client=fake)

    assert answer == "Всё отлично, сервер работает!"
    assert len(fake.messages.calls) == 1
    call = fake.messages.calls[0]
    assert call["model"] == "claude-sonnet-5-5"
    assert call["output_config"] == {"effort": "low"}
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}
    # В сообщении пользователя добавлена метка времени.
    assert call["messages"][-1]["content"].startswith("[")
    assert "Привет!" in call["messages"][-1]["content"]

    history = await db.get_history(user.id)
    assert len(history) == 2
    assert history[0].role == "user"
    assert history[1].role == "assistant"


async def test_tool_use_cycle_executes_tool_and_persists_blocks(database: str, user):
    """Цикл tool_use: модель вызывает инструмент, получает результат и отвечает с цифрами."""

    async def fake_status() -> str:
        return "CPU: 12.5%, RAM: 40.0%"

    register(
        Tool(
            name="test_status",
            description="Возвращает статус сервера.",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            handler=fake_status,
        )
    )

    fake = FakeClaudeClient(
        [
            _tool_use_response("call_1", "test_status", {}),
            _text_response("Сейчас CPU 12.5%, RAM 40.0%."),
        ]
    )

    answer = await handle_message(user.id, "cli", "Как там сервер?", client=fake)

    assert "12.5%" in answer
    assert len(fake.messages.calls) == 2
    # На втором шаге передан tool_result.
    second_messages = fake.messages.calls[1]["messages"]
    assert second_messages[-1]["role"] == "user"
    assert second_messages[-1]["content"][0]["type"] == "tool_result"
    assert "12.5%" in second_messages[-1]["content"][0]["content"]

    # В БД сохранены: user, assistant(tool_use), user(tool_result), assistant(text).
    assert await db.count_messages(user.id) == 4


async def test_dangerous_tool_requires_confirmation(database: str, user):
    """Опасный инструмент не выполняется без подтверждения (раздел 6.3)."""
    executed = False

    async def danger_fn(name: str) -> str:
        nonlocal executed
        executed = True
        return f"Запущен {name}"

    register(
        Tool(
            name="test_danger",
            description="Опасный скрипт.",
            input_schema={
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
            handler=danger_fn,
            dangerous=True,
        )
    )

    fake = FakeClaudeClient(
        [
            _tool_use_response("call_d", "test_danger", {"name": "cleanup.py"}),
            _text_response("Я подготовил запуск cleanup.py, подтвердите действие."),
        ]
    )

    answer = await handle_message(user.id, "telegram", "Запусти очистку", client=fake)

    assert not executed
    assert "подтвердите" in answer.lower()
    pending = get_pending_actions(user.id)
    assert len(pending) == 1
    assert pending[0].tool_name == "test_danger"

    # После подтверждения инструмент выполняется.
    confirm_result = await confirm_action(pending[0].action_id, user.id)
    assert executed
    assert "Запущен cleanup.py" in confirm_result
    assert get_pending_actions(user.id) == []


async def test_cancel_dangerous_action_prevents_execution(database: str, user):
    """Отмена опасного действия убирает его из очереди без запуска."""
    executed = False

    async def danger_fn() -> str:
        nonlocal executed
        executed = True
        return "done"

    register(
        Tool(
            name="test_cancel",
            description="Опасное действие.",
            input_schema={"type": "object", "properties": {}},
            handler=danger_fn,
            dangerous=True,
        )
    )

    fake = FakeClaudeClient(
        [
            _tool_use_response("call_c", "test_cancel", {}),
            _text_response("Подтвердите действие."),
        ]
    )

    await handle_message(user.id, "cli", "Сделай опасное", client=fake)
    action = get_pending_actions(user.id)[0]

    msg = cancel_action(action.action_id, user.id)
    assert "отменено" in msg.lower()
    assert not executed
    assert get_pending_actions(user.id) == []


async def test_refusal_stop_reason():
    """При stop_reason=refusal возвращается вежливый отказ."""
    fake = FakeClaudeClient([_text_response("", stop_reason="refusal")])
    result = await ask_claude([{"role": "user", "content": "тест"}], client=fake)

    assert "помочь не могу" in result.text.lower()
    assert result.stop_reason == "refusal"


async def test_api_connection_error_returns_friendly_message():
    """Сбой сети не роняет бота (сценарий 10 из раздела 12)."""
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    fake = FakeClaudeClient([anthropic.APIConnectionError(request=req)])

    result = await ask_claude([{"role": "user", "content": "Привет"}], client=fake)

    assert result.stop_reason == "error"
    assert "связаться" in result.text.lower()


def test_sanitize_history_drops_orphaned_tool_results():
    """Обрезанная история всегда начинается с обычного сообщения пользователя."""
    raw = [
        {"role": "assistant", "content": [{"type": "text", "text": "старый ответ"}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": "ok"}]},
        {"role": "user", "content": "Нормальный вопрос"},
        {"role": "assistant", "content": [{"type": "text", "text": "Нормальный ответ"}]},
    ]
    cleaned = sanitize_history(raw)

    assert len(cleaned) == 2
    assert cleaned[0]["role"] == "user"
    assert cleaned[0]["content"] == "Нормальный вопрос"


async def test_maybe_summarize_uses_fast_model(database: str, user):
    """Длинная история сворачивается через Haiku 5.5 в краткое резюме."""
    for i in range(6):
        await db.add_message(user.id, "cli", "user", f"Вопрос {i}")
        await db.add_message(user.id, "cli", "assistant", [{"type": "text", "text": f"Ответ {i}"}])

    fake = FakeClaudeClient([_text_response("Обсуждали состояние школьного сервера.")])

    summarized = await maybe_summarize(user.id, client=fake, threshold=10)

    assert summarized is True
    assert fake.messages.calls[0]["model"] == "claude-haiku-5-5"
    history = await db.get_history(user.id)
    assert len(history) == 2
    assert "Обсуждали состояние школьного сервера" in history[0].content_json


async def test_rate_limit_blocks_excess_requests(database: str, user):
    """Ограничение частоты защищает от спама (раздел 7.1)."""
    responses = [_text_response(f"Ответ {i}") for i in range(12)]
    fake = FakeClaudeClient(responses)

    for _ in range(10):
        ans = await handle_message(user.id, "cli", "тест", client=fake)
        assert ans.startswith("Ответ")

    blocked = await handle_message(user.id, "cli", "лишний запрос", client=fake)
    assert "слишком много запросов" in blocked.lower()


# ---------------------------- универсальный LLM API (base_url) и смена модели
class FakeOpenAIClient:
    """Подмена OpenAI-совместимого клиента (chat/completions + /models)."""

    provider = "openai"

    def __init__(self, responses: list[dict[str, Any]], models: list[str] | None = None):
        self._responses = list(responses)
        self._models = models or []
        self.payloads: list[dict[str, Any]] = []

    async def chat_completions(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.payloads.append(payload)
        return self._responses.pop(0)

    async def list_models(self) -> list[str]:
        return sorted(self._models)


def test_settings_auto_detects_openai_by_base_url():
    """Если задан сторонний LLM_BASE_URL, провайдер определяется как openai."""
    from app.config import Settings

    s = Settings(_env_file=None, llm_base_url="https://openrouter.ai/api/v1", llm_api_key="sk-or-123")
    assert s.effective_provider == "openai"
    assert s.effective_api_key == "sk-or-123"
    assert s.llm_ready is True

    # Локальный Ollama работает даже без ключа.
    ollama = Settings(_env_file=None, llm_base_url="http://localhost:11434/v1")
    assert ollama.effective_provider == "openai"
    assert ollama.llm_ready is True

    # Прокси для Anthropic определяется как anthropic.
    anth = Settings(_env_file=None, llm_provider="anthropic", llm_base_url="https://proxy.example/anthropic", llm_api_key="k")
    assert anth.effective_provider == "anthropic"


async def test_openai_compatible_tool_use_cycle(database: str, user):
    """OpenAI-совместимый клиент поддерживает цикл tool_calls и общую историю."""

    async def fake_ping(host: str) -> str:
        return f"Хост {host} доступен (12 мс)"

    register(
        Tool(
            name="test_ping",
            description="Проверка доступности хоста.",
            input_schema={
                "type": "object",
                "properties": {"host": {"type": "string"}},
                "required": ["host"],
            },
            handler=fake_ping,
        )
    )

    fake_openai = FakeOpenAIClient(
        responses=[
            {
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_oai_1",
                                    "type": "function",
                                    "function": {
                                        "name": "test_ping",
                                        "arguments": '{"host": "8.8.8.8"}',
                                    },
                                }
                            ],
                        },
                    }
                ]
            },
            {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "Хост 8.8.8.8 доступен, задержка 12 мс.",
                        },
                    }
                ]
            },
        ],
        models=["gpt-4o-mini", "deepseek-chat", "claude-sonnet-5-5"],
    )

    answer = await handle_message(user.id, "telegram", "Пингани 8.8.8.8", client=fake_openai)

    assert "12 мс" in answer
    assert len(fake_openai.payloads) == 2
    # На втором шаге передан role="tool" с результатом.
    second_msgs = fake_openai.payloads[1]["messages"]
    assert second_msgs[-1]["role"] == "tool"
    assert second_msgs[-1]["tool_call_id"] == "call_oai_1"
    assert "12 мс" in second_msgs[-1]["content"]


async def test_runtime_model_switching_and_listing(database: str, user):
    """Список моделей берётся с API-ключа, а выбранная модель сохраняется в БД и применяется сразу."""
    from app.core.assistant import get_active_model, get_available_models, set_active_model

    fake_openai = FakeOpenAIClient(
        responses=[
            {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "Отвечаю новой моделью!"},
                    }
                ]
            }
        ],
        models=["openai/gpt-4o", "anthropic/claude-sonnet-5-5", "deepseek/deepseek-v3"],
    )

    models = await get_available_models(client=fake_openai)
    assert models == ["anthropic/claude-sonnet-5-5", "deepseek/deepseek-v3", "openai/gpt-4o"]

    await set_active_model("deepseek/deepseek-v3", user_id=user.id)
    assert await get_active_model(user.id) == "deepseek/deepseek-v3"

    answer = await handle_message(user.id, "telegram", "Привет!", client=fake_openai)
    assert answer == "Отвечаю новой моделью!"
    assert fake_openai.payloads[0]["model"] == "deepseek/deepseek-v3"

