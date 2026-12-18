"""Инструменты ассистента (этапы 3, 5 и 6 плана).

Каждый модуль регистрирует свои инструменты в общем реестре при импорте.
Контракт описан в base.py; таблица всех 12 инструментов — в разделе 6 плана.
"""

from app.tools.base import REGISTRY, Tool, current_user_id, register, run_tool, tools_for_api


def register_all_tools() -> None:
    """Подключает и регистрирует все 12 встроенных инструментов ассистента."""
    from app.tools.agents import register_agent_tools
    from app.tools.network import register_network_tools
    from app.tools.scripts import register_script_tools
    from app.tools.system_status import register_system_tools
    from app.tools.tasks import register_task_tools

    register_system_tools()
    register_network_tools()
    register_script_tools()
    register_task_tools()
    register_agent_tools()


__all__ = [
    "REGISTRY",
    "Tool",
    "current_user_id",
    "register",
    "register_all_tools",
    "run_tool",
    "tools_for_api",
]
