"""Разрешённый скрипт очистки временных файлов ассистента (раздел 6 и 9 плана).

Безопасен для повторного запуска: удаляет только файлы внутри выделенной
временной папки `ai_assistant_tmp` в системном каталоге temp.
"""

from __future__ import annotations

import tempfile
from pathlib import Path


def main() -> None:
    target_dir = Path(tempfile.gettempdir()) / "ai_assistant_tmp"
    if not target_dir.exists():
        print("Временная папка пуста, удалять нечего.")
        return

    removed_files = 0
    freed_bytes = 0
    for item in target_dir.iterdir():
        if item.is_file():
            size = item.stat().st_size
            item.unlink(missing_ok=True)
            removed_files += 1
            freed_bytes += size

    freed_kb = freed_bytes / 1024
    print(f"Очистка завершена: удалено файлов — {removed_files}, освобождено — {freed_kb:.1f} КБ.")


if __name__ == "__main__":
    main()
