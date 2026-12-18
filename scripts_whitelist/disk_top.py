"""Разрешённый диагностический скрипт: разделы диска и самые крупные папки проекта/логов.

Безопасен для повторного запуска (только чтение, ничего не удаляет).
"""

from __future__ import annotations

import platform
from pathlib import Path

import psutil


def _dir_size_mb(path: Path, max_files: int = 2000) -> float:
    total = 0
    seen = 0
    try:
        for item in path.rglob("*"):
            seen += 1
            if seen > max_files:
                break
            if item.is_file():
                try:
                    total += item.stat().st_size
                except OSError:
                    continue
    except OSError:
        pass
    return total / (1024 * 1024)


def main() -> None:
    print("=== Разделы диска ===")
    for part in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        used_gb = usage.used / (1024**3)
        total_gb = usage.total / (1024**3)
        print(f"• {part.mountpoint:<10} {usage.percent:5.1f}% ({used_gb:.1f} / {total_gb:.1f} ГБ)")

    roots = [Path("/var/log"), Path("/root")] if platform.system() != "Windows" else [Path.home()]
    print("\n=== Крупные каталоги (оценка) ===")
    rows: list[tuple[float, str]] = []
    for base in roots:
        if not base.is_dir():
            continue
        try:
            for child in base.iterdir():
                if child.is_dir() and not child.name.startswith("."):
                    rows.append((_dir_size_mb(child), str(child)))
        except OSError:
            continue
    rows.sort(reverse=True)
    for size_mb, label in rows[:8]:
        print(f"• {size_mb:7.1f} МБ — {label}")


if __name__ == "__main__":
    main()
