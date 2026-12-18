"""Мини-агент для удалённого мониторинга компьютера (этап 6, раздел 7.5 плана).

Запускается на наблюдаемом компьютере (как служба Windows или systemd) и каждые
30 секунд отправляет метрики CPU, RAM и диска на сервер ассистента.

Переменные окружения:
    ASSISTANT_URL   — адрес приёма метрик, например https://server/api/metrics
    AGENT_TOKEN     — секретный токен агента (выдаётся командой `python -m app.tools.agents register <имя>`)
    AGENT_NAME      — необязательно: имя компьютера (по умолчанию hostname)
    AGENT_INTERVAL  — необязательно: интервал отправки в секундах (по умолчанию 30)

Одноразовый тест:
    python agent/agent.py --once
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import time
from pathlib import Path

import httpx
import psutil


def collect_metrics(agent_name: str) -> dict[str, object]:
    """Собирает текущие метрики CPU, RAM и диска наблюдаемого компьютера."""
    disk_root = Path.cwd().anchor or "/"
    return {
        "agent": agent_name,
        "cpu": round(psutil.cpu_percent(interval=1), 1),
        "ram": round(psutil.virtual_memory().percent, 1),
        "disk": round(psutil.disk_usage(disk_root).percent, 1),
    }


def send_once(server_url: str, token: str, agent_name: str, timeout: float = 10.0) -> bool:
    """Делает один замер и отправляет его на сервер. Возвращает True при успехе."""
    data = collect_metrics(agent_name)
    try:
        response = httpx.post(
            server_url,
            json=data,
            timeout=timeout,
            headers={"Authorization": f"Bearer {token}"},
        )
        if response.status_code == 200:
            print(
                f"[OK] {agent_name}: CPU={data['cpu']}% RAM={data['ram']}% DISK={data['disk']}%",
                flush=True,
            )
            return True
        print(
            f"[ERR] Сервер ответил HTTP {response.status_code}: {response.text[:200]}",
            file=sys.stderr,
            flush=True,
        )
        return False
    except httpx.HTTPError as error:
        print(f"[ERR] Сервер недоступен: {error}", file=sys.stderr, flush=True)
        return False


def _load_local_env() -> None:
    """Подхватывает agent/.agent.env рядом со скриптом, если переменные не заданы."""
    env_file = Path(__file__).resolve().parent / ".agent.env"
    if not env_file.is_file():
        return
    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def main() -> int:
    _load_local_env()
    parser = argparse.ArgumentParser(description="Мини-агент мониторинга ИИ-ассистента")
    parser.add_argument("--once", action="store_true", help="Отправить один замер и выйти")
    parser.add_argument(
        "--interval",
        type=int,
        default=int(os.environ.get("AGENT_INTERVAL", "30")),
        help="Интервал отправки в секундах (по умолчанию 30)",
    )
    parser.add_argument(
        "--name",
        default=os.environ.get("AGENT_NAME") or socket.gethostname(),
        help="Имя агента (по умолчанию имя хоста)",
    )
    args = parser.parse_args()

    server_url = os.environ.get("ASSISTANT_URL", "").strip()
    token = os.environ.get("AGENT_TOKEN", "").strip()

    if not server_url or not token:
        print(
            "Укажите переменные окружения ASSISTANT_URL и AGENT_TOKEN.\n"
            "Пример:\n"
            "  set ASSISTANT_URL=http://127.0.0.1:8000/api/metrics\n"
            "  set AGENT_TOKEN=agt_...",
            file=sys.stderr,
        )
        return 1

    if args.once:
        return 0 if send_once(server_url, token, args.name) else 1

    print(f"Агент «{args.name}» запущен -> {server_url} (каждые {args.interval} с)", flush=True)
    try:
        while True:
            send_once(server_url, token, args.name)
            time.sleep(max(5, args.interval))
    except KeyboardInterrupt:
        print("\nАгент остановлен.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
