"""Ежедневные отчёты о состоянии систем (раздел 7.4 плана).

Метрики за сутки собираются кодом из реальных источников (psutil + SQLite),
а быстрая модель (Haiku 5.5 / FAST_MODEL) превращает их в 5–7 понятных строк.
Если API ИИ недоступен, возвращается аккуратная текстовая сводка без ИИ.
"""

from __future__ import annotations

import logging
from typing import Any

from app.config import get_settings
from app.core.claude_client import summarize_text
from app.storage import db
from app.tools.system_status import get_system_status

logger = logging.getLogger(__name__)

REPORT_PROMPT = (
    "Ты — помощник системного администратора. По приведённым ниже реальным данным "
    "составь короткий и понятный ежедневный отчёт на русском языке (5–7 строк). "
    "Укажи состояние главного сервера, удалённых компьютеров и были ли предупреждения. "
    "Используй только переданные цифры, ничего не придумывай."
)


async def build_daily_report_data() -> str:
    """Собирает реальные данные для суточного отчёта: сервер, агенты и алерты."""
    sections: list[str] = []

    local_status = await get_system_status()
    sections.append(f"Локальный сервер:\n{local_status}")

    agents = await db.list_agents()
    if agents:
        agent_lines = ["Удалённые компьютеры (среднее за 24 ч):"]
        for agent in agents:
            avg = await db.get_metrics_average(agent.id, hours=24)
            last = await db.get_last_metric(agent.id)
            if avg and last:
                agent_lines.append(
                    f"- {agent.name}: сейчас CPU {last.cpu:.1f}%, RAM {last.ram:.1f}%, "
                    f"диск {last.disk:.1f}% | среднее 24ч: CPU {avg['cpu']}%, RAM {avg['ram']}%, диск {avg['disk']}%"
                )
            else:
                agent_lines.append(f"- {agent.name}: данных за сутки нет")
        sections.append("\n".join(agent_lines))
    else:
        sections.append("Удалённые компьютеры: не подключены.")

    alerts = await db.get_alerts(hours=24)
    if alerts:
        active_count = sum(1 for a in alerts if a.resolved_at is None)
        sections.append(f"Предупреждения за 24 ч: всего {len(alerts)}, активных сейчас — {active_count}.")
    else:
        sections.append("Предупреждения за 24 ч: не было.")

    return "\n\n".join(sections)


async def generate_daily_report(*, client: Any | None = None) -> str:
    """Генерирует ежедневный отчёт (с резюме через быструю модель или запасной вывод)."""
    raw_data = await build_daily_report_data()
    settings = get_settings()

    if client is None and not settings.llm_ready:
        return f"📊 <b>Ежедневный отчёт</b>\n\n{raw_data}"

    try:
        summary = await summarize_text(REPORT_PROMPT, raw_data, client=client)
        if summary.strip():
            return f"📊 <b>Ежедневный отчёт</b>\n\n{summary.strip()}"
    except Exception as error:  # noqa: BLE001 — при сбое ИИ отдаём сырые метрики
        logger.warning("Не удалось сгенерировать отчёт через LLM: %s", error)

    return f"📊 <b>Ежедневный отчёт</b>\n\n{raw_data}"
