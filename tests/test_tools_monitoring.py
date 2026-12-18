"""Тесты инструментов мониторинга и белого списка скриптов (этап 3 плана)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.tools import REGISTRY, register_all_tools
from app.tools.network import check_website, ping_host
from app.tools.scripts import resolve_whitelisted_script, run_script
from app.tools.system_status import get_system_status, list_top_processes


def test_register_all_tools_registers_stage3_tools():
    """Все инструменты этапа 3 попадают в общий реестр."""
    register_all_tools()

    expected = {"get_system_status", "list_top_processes", "check_website", "ping_host", "run_script"}
    assert expected.issubset(REGISTRY.keys())
    assert REGISTRY["run_script"].dangerous is True
    assert REGISTRY["get_system_status"].dangerous is False


async def test_get_system_status_returns_real_metrics():
    """get_system_status возвращает реальные метрики CPU, RAM, диска и uptime."""
    result = await get_system_status()

    assert "CPU:" in result
    assert "RAM:" in result
    assert "Диск" in result
    assert "Время работы:" in result


async def test_list_top_processes_by_memory():
    """list_top_processes возвращает форматированный список процессов."""
    result = await list_top_processes(limit=3, sort_by="memory")

    assert "Топ-" in result
    assert "PID" in result
    assert "RAM:" in result


async def test_list_top_processes_rejects_bad_sort_by():
    """Некорректный sort_by возвращает понятную ошибку."""
    result = await list_top_processes(limit=3, sort_by="disk")

    assert result.startswith("Ошибка")


async def test_check_website_success():
    """check_website возвращает HTTP-статус и время ответа."""
    fake_response = MagicMock()
    fake_response.status_code = 200
    fake_response.url = "https://example.com/"

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value.get = AsyncMock(return_value=fake_response)

    with patch("app.tools.network.httpx.AsyncClient", return_value=mock_client):
        result = await check_website("example.com")

    assert "доступен" in result
    assert "200" in result
    assert "мс" in result


async def test_check_website_timeout():
    """При таймауте check_website возвращает понятное сообщение."""
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value.get = AsyncMock(
        side_effect=httpx.TimeoutException("timeout")
    )

    with patch("app.tools.network.httpx.AsyncClient", return_value=mock_client):
        result = await check_website("https://slow.example.com")

    assert "таймаут" in result.lower()


async def test_check_website_rejects_non_http_scheme():
    """Схемы кроме http/https запрещены."""
    result = await check_website("file:///etc/passwd")

    assert result.startswith("Ошибка")


async def test_ping_host_reachable():
    """ping_host корректно обрабатывает успешный ответ утилиты ping."""
    fake_proc = AsyncMock()
    fake_proc.returncode = 0
    fake_proc.communicate = AsyncMock(return_value=(b"Reply from 8.8.8.8: time=15ms\n", b""))

    with patch("app.tools.network.asyncio.create_subprocess_exec", return_value=fake_proc):
        result = await ping_host("8.8.8.8")

    assert "8.8.8.8 доступен" in result


async def test_ping_host_rejects_shell_injection():
    """Недопустимые символы в имени хоста отклоняются до запуска процесса."""
    assert (await ping_host("8.8.8.8; whoami")).startswith("Ошибка")
    assert (await ping_host("-c 1 8.8.8.8")).startswith("Ошибка")
    assert (await ping_host("")).startswith("Ошибка")


async def test_run_script_executes_whitelisted_cleanup():
    """Разрешённый скрипт cleanup_temp.py запускается и возвращает вывод."""
    result = await run_script("cleanup_temp.py")

    assert "код выхода: 0" in result


def test_resolve_whitelisted_script_blocks_path_traversal(tmp_path: Path):
    """Попытки выйти за пределы scripts_whitelist/ всегда блокируются."""
    (tmp_path / "ok.py").write_text("print('ok')\n", encoding="utf-8")

    assert resolve_whitelisted_script("ok.py", whitelist_dir=tmp_path).name == "ok.py"

    for bad_name in ("../app/main.py", "..\\main.py", "sub/ok.py", "readme.txt", "missing.py", ""):
        with pytest.raises(ValueError):
            resolve_whitelisted_script(bad_name, whitelist_dir=tmp_path)
