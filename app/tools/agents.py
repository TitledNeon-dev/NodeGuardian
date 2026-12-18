"""Инструменты удалённого мониторинга агентов (этап 6 плана).

Позволяют ассистенту видеть список удалённых компьютеров, их статус связи
и последние/средние метрики CPU, RAM и диска.

CLI-помощник для регистрации нового агента и выдачи токена:
    python -m app.tools.agents register home-pc
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone

from app.config import get_settings
from app.storage import db
from app.storage.models import utcnow
from app.storage.security import generate_agent_token, hash_secret
from app.tools.base import Tool, register

AGENT_ONLINE_WINDOW_SECONDS = 180


def _format_local(dt: datetime | None) -> str:
    if dt is None:
        return "никогда"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(get_settings().tz).strftime("%Y-%m-%d %H:%M:%S")


def is_agent_online(last_seen: datetime | None, *, now: datetime | None = None) -> bool:
    """Агент считается в сети, если выходил на связь в последние 3 минуты."""
    if last_seen is None:
        return False
    current = now or utcnow()
    return (current - last_seen).total_seconds() <= AGENT_ONLINE_WINDOW_SECONDS


async def list_agents() -> str:
    """Возвращает список удалённых компьютеров и время их последней связи."""
    agents = await db.list_agents()
    if not agents:
        return "Удалённые агенты пока не зарегистрированы."

    lines = [f"Удалённые компьютеры ({len(agents)}):"]
    for item in agents:
        status = "в сети" if is_agent_online(item.last_seen) else "не на связи"
        lines.append(f"• {item.name} — {status} (последняя связь: {_format_local(item.last_seen)})")
    return "\n".join(lines)


async def get_remote_metrics(agent: str, hours: int = 24) -> str:
    """Возвращает последние и средние метрики указанного удалённого компьютера."""
    name = agent.strip()
    if not name:
        return "Ошибка: укажите имя удалённого компьютера."

    found = await db.get_agent(name)
    if found is None:
        all_agents = await db.list_agents()
        names = ", ".join(a.name for a in all_agents) or "нет"
        return f"Удалённый компьютер «{name}» не найден. Доступные: {names}."

    safe_hours = max(1, min(int(hours), 24 * 30))
    last = await db.get_last_metric(found.id)
    if last is None:
        return f"От компьютера «{found.name}» ещё не поступало метрик."

    avg = await db.get_metrics_average(found.id, hours=safe_hours)
    status = "в сети" if is_agent_online(found.last_seen) else "не на связи"

    lines = [
        f"Компьютер «{found.name}» ({status}, обновлён {_format_local(last.ts)}):",
        f"• Сейчас: CPU {last.cpu:.1f}%, RAM {last.ram:.1f}%, диск {last.disk:.1f}%",
    ]
    if avg:
        lines.append(
            f"• Среднее за {safe_hours} ч.: CPU {avg['cpu']}%, RAM {avg['ram']}%, диск {avg['disk']}%"
        )
    return "\n".join(lines)


async def create_or_rotate_agent(name: str) -> tuple[str, str]:
    """Регистрирует агента (или перевыпускает токен) и возвращает (name, raw_token)."""
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("Имя агента не может быть пустым.")
    raw_token = generate_agent_token()
    await db.register_agent(cleaned, hash_secret(raw_token))
    return cleaned, raw_token


def register_agent_tools() -> None:
    """Регистрирует инструменты удалённого мониторинга в реестре."""
    register(
        Tool(
            name="list_agents",
            description=(
                "Показывает список всех удалённых компьютеров (агентов мониторинга), "
                "их статус (в сети / не на связи) и время последней связи."
            ),
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            handler=list_agents,
        )
    )
    register(
        Tool(
            name="get_remote_metrics",
            description=(
                "Возвращает последние и средние за период метрики (CPU, RAM, диск) "
                "удалённого компьютера по его имени. Вызывай, когда спрашивают про "
                "домашний ПК, второй сервер или конкретный агент."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "agent": {"type": "string", "description": "Имя удалённого компьютера (из list_agents)."},
                    "hours": {
                        "type": "integer",
                        "description": "За сколько часов посчитать среднее (по умолчанию 24).",
                        "minimum": 1,
                        "maximum": 720,
                    },
                },
                "required": ["agent"],
                "additionalProperties": False,
            },
            handler=get_remote_metrics,
        )
    )


register_agent_tools()


async def _cli_main(argv: list[str]) -> int:
    await db.init_db()
    if len(argv) >= 2 and argv[0] == "register":
        name, token = await create_or_rotate_agent(argv[1])
        print(f"Агент «{name}» зарегистрирован.")
        print(f"AGENT_TOKEN={token}")
        print("Сохраните токен в окружении удалённого компьютера — повторно он не показывается.")
        return 0
    if argv and argv[0] == "list":
        print(await list_agents())
        return 0
    print("Использование:")
    print("  python -m app.tools.agents register <имя_компьютера>")
    print("  python -m app.tools.agents list")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_cli_main(sys.argv[1:])))
