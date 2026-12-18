"""Универсальный клиент LLM API с потоковой передачей (streaming) и tool use.

Поддерживаются два протокола (выбираются через LLM_PROVIDER / LLM_BASE_URL в .env):
  1. Anthropic API (официальный или с пользовательским base_url) — через SDK anthropic;
  2. Любой OpenAI-совместимый API с base_url (OpenRouter, OpenAI, DeepSeek, Groq,
     Ollama, LM Studio, прокси) — через httpx (/chat/completions с SSE-стримингом и /models).

История внутри базы хранится в едином каноническом формате блоков (text, tool_use,
tool_result), поэтому модель и провайдера можно менять даже посреди диалога.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import anthropic
import httpx

from app.config import get_settings
from app.core.prompts import SYSTEM_PROMPT
from app.tools.base import REGISTRY, run_tool, tools_for_api

logger = logging.getLogger(__name__)

_anthropic_client: anthropic.AsyncAnthropic | None = None
_openai_client: OpenAICompatibleClient | None = None
_models_list_cache: tuple[float, list[str]] | None = None
_MODELS_CACHE_TTL_SECONDS = 300.0

_DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
_LLM_HTTP_TIMEOUT = 45.0
_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
_THINK_TAG_RE = re.compile(r"<think>[\s\S]*?</think>\s*", re.IGNORECASE)

TextStreamCallback = Callable[[str], Awaitable[None]]
ToolStartCallback = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass
class PendingAction:
    """Опасное действие, ожидающее подтверждения пользователя (раздел 6.3)."""

    action_id: str
    user_id: int
    tool_name: str
    arguments: dict[str, Any]
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class ClaudeResult:
    """Результат одного обращения к LLM: текст ответа, новые сообщения, инструменты и опасные действия."""

    text: str
    new_messages: list[dict[str, Any]] = field(default_factory=list)
    pending_actions: list[PendingAction] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)
    stop_reason: str = "end_turn"
    elapsed_ms: int = 0


# Ожидающие подтверждения действия по action_id (используется в CLI, Telegram и вебе).
PENDING_ACTIONS: dict[str, PendingAction] = {}


class LLMRequestError(RuntimeError):
    """Ошибка сетевого или HTTP-запроса к OpenAI-совместимому API."""


def _strip_think_streaming(text: str) -> str:
    """Убирает завершённые и незавершённые блоки <think>...</think> из видимого текста."""
    cleaned = _THINK_TAG_RE.sub("", text)
    # Если открылся <think> и ещё не закрылся — скрываем всё после него до закрытия.
    open_idx = cleaned.lower().find("<think>")
    if open_idx != -1:
        cleaned = cleaned[:open_idx]
    return cleaned.strip()


class OpenAICompatibleClient:
    """Лёгкий асинхронный клиент для любого OpenAI-совместимого API (chat/completions + SSE + models)."""

    provider = "openai"

    def __init__(self, api_key: str, base_url: str = "", timeout: float = _LLM_HTTP_TIMEOUT):
        self.api_key = api_key.strip()
        raw_base = base_url.strip().rstrip("/")
        self.base_url = raw_base or _DEFAULT_OPENAI_BASE_URL
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    async def chat_completions(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Отправляет POST {base_url}/chat/completions с 1 автоповтором при временном сбое."""
        url = f"{self.base_url}/chat/completions"
        last_error: Exception | None = None

        for attempt in range(2):
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as http:
                    response = await http.post(url, json=payload, headers=self._headers())
            except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as error:
                last_error = error
                if attempt == 0:
                    logger.warning("Временный сбой LLM API (%s), повторяю запрос…", type(error).__name__)
                    await asyncio.sleep(1.0)
                    continue
                raise

            if response.status_code in _RETRYABLE_STATUS_CODES and attempt == 0:
                logger.warning("LLM API ответил HTTP %s, повторяю запрос…", response.status_code)
                await asyncio.sleep(1.0)
                continue

            if response.status_code >= 400:
                detail = _extract_http_error(response)
                raise LLMRequestError(f"HTTP {response.status_code}: {detail}")
            return response.json()

        assert last_error is not None
        raise last_error

    async def chat_completions_stream(
        self,
        payload: dict[str, Any],
        on_text_chunk: TextStreamCallback,
    ) -> dict[str, Any]:
        """Потоковый POST {base_url}/chat/completions (SSE stream=True) с возвратом собранного ответа."""
        url = f"{self.base_url}/chat/completions"
        stream_payload = dict(payload, stream=True)

        for attempt in range(2):
            content_parts: list[str] = []
            tool_calls_acc: dict[int, dict[str, Any]] = {}
            finish_reason = "stop"
            got_any_chunk = False
            last_emitted = ""

            try:
                async with httpx.AsyncClient(timeout=self.timeout) as http:
                    async with http.stream("POST", url, json=stream_payload, headers=self._headers()) as response:
                        if response.status_code in _RETRYABLE_STATUS_CODES and attempt == 0:
                            logger.warning("Стрим LLM API ответил HTTP %s, повторяю…", response.status_code)
                            await asyncio.sleep(1.0)
                            continue
                        if response.status_code >= 400:
                            raw = await response.aread()
                            detail = raw.decode("utf-8", errors="replace")[:300]
                            raise LLMRequestError(f"HTTP {response.status_code}: {detail}")

                        ctype = response.headers.get("content-type", "").lower()
                        # Если провайдер вернул обычный JSON вместо SSE — парсим как обычный ответ.
                        if "application/json" in ctype and "text/event-stream" not in ctype:
                            raw = await response.aread()
                            data = json.loads(raw.decode("utf-8", errors="replace"))
                            msg = ((data.get("choices") or [{}])[0].get("message") or {})
                            if msg.get("content"):
                                visible = _strip_think_streaming(str(msg["content"]))
                                if visible:
                                    await on_text_chunk(visible)
                            return data

                        async for line in response.aiter_lines():
                            line = line.strip()
                            if not line or not line.startswith("data:"):
                                continue
                            chunk_str = line[5:].strip()
                            if chunk_str == "[DONE]":
                                break
                            try:
                                event = json.loads(chunk_str)
                            except json.JSONDecodeError:
                                continue

                            got_any_chunk = True
                            choices = event.get("choices") or []
                            if not choices:
                                continue
                            choice = choices[0]
                            if choice.get("finish_reason"):
                                finish_reason = str(choice["finish_reason"])

                            delta = choice.get("delta") or {}
                            if delta.get("content"):
                                content_parts.append(str(delta["content"]))
                                visible = _strip_think_streaming("".join(content_parts))
                                if visible and visible != last_emitted:
                                    last_emitted = visible
                                    await on_text_chunk(visible)

                            for tc in delta.get("tool_calls") or []:
                                idx = int(tc.get("index", 0))
                                entry = tool_calls_acc.setdefault(
                                    idx,
                                    {
                                        "id": "",
                                        "type": "function",
                                        "function": {"name": "", "arguments": ""},
                                    },
                                )
                                if tc.get("id"):
                                    entry["id"] = str(tc["id"])
                                fn = tc.get("function") or {}
                                if fn.get("name"):
                                    entry["function"]["name"] += str(fn["name"])
                                if fn.get("arguments"):
                                    entry["function"]["arguments"] += str(fn["arguments"])
            except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as error:
                if attempt == 0 and not got_any_chunk:
                    logger.warning("Сбой стрима LLM API (%s), повторяю…", type(error).__name__)
                    await asyncio.sleep(1.0)
                    continue
                raise

            message: dict[str, Any] = {
                "role": "assistant",
                "content": "".join(content_parts) or None,
            }
            if tool_calls_acc:
                message["tool_calls"] = [tool_calls_acc[i] for i in sorted(tool_calls_acc)]
            return {"choices": [{"finish_reason": finish_reason, "message": message}]}

        raise LLMRequestError("Не удалось получить потоковый ответ от LLM API.")

    async def list_models(self) -> list[str]:
        """Запрашивает GET {base_url}/models и возвращает отсортированный список ID моделей."""
        url = f"{self.base_url}/models"
        async with httpx.AsyncClient(timeout=20.0) as http:
            response = await http.get(url, headers=self._headers())
        if response.status_code >= 400:
            detail = _extract_http_error(response)
            raise LLMRequestError(f"HTTP {response.status_code}: {detail}")
        data = response.json()
        items = data.get("data") or data.get("models") or []
        ids: set[str] = set()
        for item in items:
            if isinstance(item, dict):
                model_id = item.get("id") or item.get("name")
                if model_id:
                    ids.add(str(model_id))
            elif isinstance(item, str):
                ids.add(item)
        return sorted(ids)


def _extract_http_error(response: httpx.Response) -> str:
    """Достаёт понятный текст ошибки из JSON-ответа API."""
    try:
        body = response.json()
        err = body.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if err:
            return str(err)
    except Exception:  # noqa: BLE001
        pass
    return response.text[:300].strip() or response.reason_phrase


def get_client() -> anthropic.AsyncAnthropic | OpenAICompatibleClient:
    """Возвращает активный клиент LLM в зависимости от настроек .env."""
    global _anthropic_client, _openai_client
    settings = get_settings()

    if settings.effective_provider == "openai":
        if _openai_client is None:
            _openai_client = OpenAICompatibleClient(
                api_key=settings.effective_api_key,
                base_url=settings.llm_base_url,
            )
        return _openai_client

    if _anthropic_client is None:
        kwargs: dict[str, Any] = {"api_key": settings.effective_api_key}
        if settings.llm_base_url.strip():
            kwargs["base_url"] = settings.llm_base_url.strip()
        _anthropic_client = anthropic.AsyncAnthropic(**kwargs)
    return _anthropic_client


def reset_client() -> None:
    """Сбрасывает кэшированные клиенты и кэш списка моделей."""
    global _anthropic_client, _openai_client, _models_list_cache
    _anthropic_client = None
    _openai_client = None
    _models_list_cache = None


def _is_openai_client(client: Any) -> bool:
    """Определяет, является ли клиент OpenAI-совместимым."""
    return isinstance(client, OpenAICompatibleClient) or getattr(client, "provider", None) == "openai"


# ------------------------------------------- преобразование форматов сообщений
def _serialize_block(block: Any) -> dict[str, Any]:
    """Превращает блок ответа SDK или заглушки в словарь для сохранения в БД."""
    if isinstance(block, dict):
        return dict(block)
    if hasattr(block, "model_dump"):
        return block.model_dump(exclude_none=True)
    data: dict[str, Any] = {"type": getattr(block, "type", "text")}
    for attr in ("text", "id", "name", "input", "thinking", "signature"):
        value = getattr(block, attr, None)
        if value is not None:
            data[attr] = value
    return data


def _extract_text(content: list[Any]) -> str:
    """Собирает текстовые блоки ответа модели в одну строку."""
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict):
            if block.get("type") == "text" and block.get("text"):
                parts.append(str(block["text"]))
        elif getattr(block, "type", None) == "text" and getattr(block, "text", None):
            parts.append(str(block.text))
    return "".join(parts).strip()


def _iter_tool_uses(content: list[Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """Возвращает список (id, name, input) всех вызовов инструментов из ответа."""
    calls: list[tuple[str, str, dict[str, Any]]] = []
    for block in content:
        btype = block.get("type") if isinstance(block, dict) else getattr(block, "type", None)
        if btype == "tool_use":
            bid = block.get("id") if isinstance(block, dict) else getattr(block, "id", "")
            bname = block.get("name") if isinstance(block, dict) else getattr(block, "name", "")
            binput = block.get("input") if isinstance(block, dict) else getattr(block, "input", {})
            calls.append((str(bid), str(bname), dict(binput or {})))
    return calls


def _to_openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Конвертирует описания инструментов из формата Anthropic в формат OpenAI."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": tool["input_schema"],
            },
        }
        for tool in tools
    ]


def _to_openai_messages(system_prompt: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Конвертирует каноническую историю в формат OpenAI Chat Completions."""
    result: list[dict[str, Any]] = []
    if system_prompt:
        result.append({"role": "system", "content": system_prompt})

    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content")

        if role == "user":
            if isinstance(content, str):
                result.append({"role": "user", "content": content})
            elif isinstance(content, list):
                text_parts: list[str] = []
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "tool_result":
                        result.append(
                            {
                                "role": "tool",
                                "tool_call_id": str(block.get("tool_use_id", "")),
                                "content": str(block.get("content", "")),
                            }
                        )
                    elif block.get("type") == "text" and block.get("text"):
                        text_parts.append(str(block["text"]))
                if text_parts:
                    result.append({"role": "user", "content": "\n".join(text_parts)})

        elif role == "assistant":
            if isinstance(content, str):
                result.append({"role": "assistant", "content": content})
            elif isinstance(content, list):
                text_parts = []
                tool_calls: list[dict[str, Any]] = []
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text" and block.get("text"):
                        text_parts.append(str(block["text"]))
                    elif block.get("type") == "tool_use":
                        tool_calls.append(
                            {
                                "id": str(block.get("id", "")),
                                "type": "function",
                                "function": {
                                    "name": str(block.get("name", "")),
                                    "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
                                },
                            }
                        )
                assistant_entry: dict[str, Any] = {
                    "role": "assistant",
                    "content": "\n".join(text_parts) if text_parts else None,
                }
                if tool_calls:
                    assistant_entry["tool_calls"] = tool_calls
                result.append(assistant_entry)

    return result


def _parse_openai_response(data: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """Превращает ответ OpenAI Chat Completions в канонические блоки и stop_reason."""
    choices = data.get("choices") or []
    if not choices:
        return [], "end_turn"

    choice = choices[0]
    message = choice.get("message") or {}
    finish_reason = choice.get("finish_reason") or "stop"

    blocks: list[dict[str, Any]] = []
    if message.get("content"):
        cleaned = _strip_think_streaming(str(message["content"]))
        if cleaned:
            blocks.append({"type": "text", "text": cleaned})

    tool_calls = message.get("tool_calls") or []
    for idx, tc in enumerate(tool_calls):
        func = tc.get("function") or {}
        raw_args = func.get("arguments", "{}")
        if isinstance(raw_args, str):
            try:
                parsed_args = json.loads(raw_args) if raw_args.strip() else {}
            except json.JSONDecodeError:
                parsed_args = {}
        elif isinstance(raw_args, dict):
            parsed_args = raw_args
        else:
            parsed_args = {}

        blocks.append(
            {
                "type": "tool_use",
                "id": str(tc.get("id") or f"call_{idx}"),
                "name": str(func.get("name", "")),
                "input": parsed_args if isinstance(parsed_args, dict) else {},
            }
        )

    if tool_calls or finish_reason == "tool_calls":
        stop_reason = "tool_use"
    elif finish_reason == "length":
        stop_reason = "max_tokens"
    elif finish_reason == "content_filter":
        stop_reason = "refusal"
    else:
        stop_reason = "end_turn"

    return blocks, stop_reason


def _create_pending_action(user_id: int, tool_name: str, arguments: dict[str, Any]) -> PendingAction:
    """Регистрирует опасное действие в очереди ожидания подтверждения."""
    action = PendingAction(
        action_id=secrets.token_hex(4),
        user_id=user_id,
        tool_name=tool_name,
        arguments=arguments,
    )
    PENDING_ACTIONS[action.action_id] = action
    return action


async def _call_single_step(
    active_client: Any,
    *,
    model: str,
    system_prompt: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    effort: str,
    on_text_chunk: TextStreamCallback | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Выполняет один запрос к Anthropic или OpenAI-совместимому API (со стримингом при необходимости)."""
    if _is_openai_client(active_client):
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": 4096,
            "messages": _to_openai_messages(system_prompt, messages),
        }
        if tools:
            payload["tools"] = _to_openai_tools(tools)
            payload["tool_choice"] = "auto"

        if on_text_chunk is not None and hasattr(active_client, "chat_completions_stream"):
            data = await active_client.chat_completions_stream(payload, on_text_chunk)
        else:
            data = await active_client.chat_completions(payload)
        return _parse_openai_response(data)

    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": 4096,
        "system": [
            {
                "type": "text",
                "text": system_prompt,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "output_config": {"effort": effort},
        "messages": list(messages),
    }
    if tools:
        kwargs["tools"] = tools

    if on_text_chunk is not None and hasattr(active_client.messages, "stream"):
        acc: list[str] = []
        async with active_client.messages.stream(**kwargs) as stream:
            async for delta in stream.text_stream:
                acc.append(delta)
                await on_text_chunk("".join(acc))
            response = await stream.get_final_message()
    else:
        response = await active_client.messages.create(**kwargs)

    serialized = [_serialize_block(block) for block in response.content]
    stop_reason = getattr(response, "stop_reason", "end_turn") or "end_turn"
    return serialized, stop_reason


async def ask_claude(
    history: list[dict[str, Any]],
    *,
    user_id: int | None = None,
    client: Any | None = None,
    model: str | None = None,
    effort: str = "low",
    system_prompt: str = SYSTEM_PROMPT,
    on_text_chunk: TextStreamCallback | None = None,
    on_tool_start: ToolStartCallback | None = None,
) -> ClaudeResult:
    """Отправляет историю в LLM, выполняет цикл tool_use и возвращает результат.

    Поддерживает потоковую передачу (on_text_chunk) и уведомления о вызове
    инструментов (on_tool_start) — используется для нативной анимации sendMessageDraft.
    """
    started = time.perf_counter()
    settings = get_settings()
    active_client = client or get_client()
    active_model = model or settings.main_model
    tools = tools_for_api()

    messages = list(history)
    new_messages: list[dict[str, Any]] = []
    pending_actions: list[PendingAction] = []
    tools_used: list[str] = []

    def _elapsed() -> int:
        return int((time.perf_counter() - started) * 1000)

    for step in range(settings.max_tool_steps):
        try:
            serialized, stop_reason = await _call_single_step(
                active_client,
                model=active_model,
                system_prompt=system_prompt,
                messages=messages,
                tools=tools,
                effort=effort,
                on_text_chunk=on_text_chunk,
            )
        except (anthropic.APIConnectionError, httpx.ConnectError, httpx.TimeoutException) as error:
            logger.warning("Нет связи с LLM API (%s): %s", type(error).__name__, error)
            return ClaudeResult(
                text=(
                    f"Не удалось связаться с моделью {active_model} ({type(error).__name__}). "
                    "Попробуйте повторить запрос или переключить модель через /model."
                ),
                new_messages=new_messages,
                pending_actions=pending_actions,
                tools_used=tools_used,
                stop_reason="error",
                elapsed_ms=_elapsed(),
            )
        except anthropic.RateLimitError as error:
            logger.warning("Превышен лимит запросов LLM API: %s", error)
            return ClaudeResult(
                text="Сервис ИИ временно перегружен. Подождите немного и повторите запрос.",
                new_messages=new_messages,
                pending_actions=pending_actions,
                tools_used=tools_used,
                stop_reason="error",
                elapsed_ms=_elapsed(),
            )
        except (anthropic.APIError, LLMRequestError, httpx.HTTPError) as error:
            logger.error("Ошибка LLM API: %s", error)
            return ClaudeResult(
                text=f"Сервис ИИ вернул ошибку: {error}",
                new_messages=new_messages,
                pending_actions=pending_actions,
                tools_used=tools_used,
                stop_reason="error",
                elapsed_ms=_elapsed(),
            )

        assistant_msg = {"role": "assistant", "content": serialized}
        messages.append(assistant_msg)
        new_messages.append(assistant_msg)

        logger.debug("Шаг %s (%s): stop_reason=%s", step + 1, active_model, stop_reason)

        if stop_reason == "refusal":
            return ClaudeResult(
                text="Извини, с этим запросом я помочь не могу.",
                new_messages=new_messages,
                pending_actions=pending_actions,
                tools_used=tools_used,
                stop_reason=stop_reason,
                elapsed_ms=_elapsed(),
            )

        if stop_reason != "tool_use":
            text = _extract_text(serialized)
            if stop_reason == "max_tokens" and text:
                text += "\n\n(Ответ получился слишком длинным и был сокращён.)"
            return ClaudeResult(
                text=text or "Готово.",
                new_messages=new_messages,
                pending_actions=pending_actions,
                tools_used=tools_used,
                stop_reason=stop_reason,
                elapsed_ms=_elapsed(),
            )

        tool_calls = _iter_tool_uses(serialized)
        if not tool_calls:
            return ClaudeResult(
                text=_extract_text(serialized) or "Готово.",
                new_messages=new_messages,
                pending_actions=pending_actions,
                tools_used=tools_used,
                stop_reason=stop_reason,
                elapsed_ms=_elapsed(),
            )

        results: list[dict[str, Any]] = []
        for call_id, tool_name, arguments in tool_calls:
            if tool_name not in tools_used:
                tools_used.append(tool_name)
            if on_tool_start is not None:
                try:
                    await on_tool_start(tool_name, arguments)
                except Exception:  # noqa: BLE001
                    pass

            tool = REGISTRY.get(tool_name)
            if tool is not None and tool.dangerous and user_id is not None:
                action = _create_pending_action(user_id, tool_name, arguments)
                pending_actions.append(action)
                output = (
                    f"Действие «{tool_name}» с параметрами {arguments} требует подтверждения пользователя. "
                    f"Запрос подтверждения создан (код: {action.action_id}). "
                    "Коротко объясни пользователю, что произойдёт, и попроси подтвердить."
                )
            else:
                output = await run_tool(tool_name, arguments)

            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call_id,
                    "content": output,
                }
            )

        tool_msg = {"role": "user", "content": results}
        messages.append(tool_msg)
        new_messages.append(tool_msg)

    return ClaudeResult(
        text="Задача оказалась слишком длинной, попробуй разбить её на части.",
        new_messages=new_messages,
        pending_actions=pending_actions,
        tools_used=tools_used,
        stop_reason="max_steps",
        elapsed_ms=_elapsed(),
    )


ask_llm = ask_claude


async def summarize_text(
    prompt: str,
    text: str,
    *,
    client: Any | None = None,
    model: str | None = None,
) -> str:
    """Короткий запрос к быстрой модели для резюме и отчётов (раздел 5.1)."""
    settings = get_settings()
    active_client = client or get_client()
    active_model = model or settings.fast_model

    if _is_openai_client(active_client):
        data = await active_client.chat_completions(
            {
                "model": active_model,
                "max_tokens": 1024,
                "messages": [
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": text},
                ],
            }
        )
        blocks, _ = _parse_openai_response(data)
        return _extract_text(blocks)

    response = await active_client.messages.create(
        model=active_model,
        max_tokens=1024,
        system=[{"type": "text", "text": prompt}],
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": text}],
    )
    serialized = [_serialize_block(block) for block in response.content]
    return _extract_text(serialized)


async def list_available_models(*, client: Any | None = None, force_refresh: bool = False) -> list[str]:
    """Получает список моделей, доступных по текущему API-ключу и base_url.

    Кэширует результат на 5 минут (при client is None), чтобы переключение вкладок
    в веб-интерфейсе не тратило лимиты запросов на /models.
    """
    global _models_list_cache

    if client is None and not force_refresh and _models_list_cache is not None:
        cached_at, cached_models = _models_list_cache
        if (time.monotonic() - cached_at) < _MODELS_CACHE_TTL_SECONDS:
            return list(cached_models)

    active_client = client or get_client()

    if _is_openai_client(active_client):
        models = await active_client.list_models()
    else:
        page = await active_client.models.list(limit=100)
        data = getattr(page, "data", page) or []
        ids = {
            str(getattr(item, "id", item))
            for item in data
            if getattr(item, "id", None) or isinstance(item, str)
        }
        models = sorted(ids)

    if client is None:
        _models_list_cache = (time.monotonic(), list(models))
    return models
