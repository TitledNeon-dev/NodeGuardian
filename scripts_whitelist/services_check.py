"""Разрешённый диагностический скрипт: проверка состояния ключевых служб сервера.

Безопасен для повторного запуска (только чтение).
"""

from __future__ import annotations

import platform
import subprocess
import time

import psutil

SERVICES = ["ai-assistant", "nginx", "sshd", "systemd-journald"]


def main() -> None:
    uptime_h = (time.time() - psutil.boot_time()) / 3600
    print(f"Система: {platform.system()} {platform.release()} | Uptime: {uptime_h:.1f} ч.")

    if platform.system().lower() != "linux":
        print("На Windows проверка systemd-служб недоступна; показана общая сводка:")
        print(f"Процессов запущено: {len(psutil.pids())}")
        return

    print("\n=== Статус systemd-служб ===")
    for svc in SERVICES:
        try:
            res = subprocess.run(
                ["systemctl", "is-active", svc],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            state = (res.stdout or res.stderr).strip() or "unknown"
        except Exception as err:  # noqa: BLE001
            state = f"err: {err}"
        dot = "OK" if state == "active" else "--"
        print(f"[{dot}] {svc:<18} {state}")


if __name__ == "__main__":
    main()
