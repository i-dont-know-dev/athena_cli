#!/usr/bin/env python3
"""Точка входа Athena с автообновлением.

Сначала применяет отложенные обновления (*.new), затем проверяет обновления
через core/updater.py и запускает athena.py. Флаг --auto пропускает вопросы.

Запуск: python run.py            — обновиться (с вопросами) и запустить Athena
        python run.py --auto     — обновиться без вопросов и запустить Athena
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def apply_pending_updates(root: Path = ROOT) -> None:
    """Заменяет run.py и core/updater.py отложенными версиями *.new."""
    for target in (root / "run.py", root / "core" / "updater.py"):
        pending = target.with_name(target.name + ".new")
        if pending.is_file():
            try:
                os.replace(pending, target)
                print(f"Применено отложенное обновление: {target.relative_to(root)}")
            except OSError as exc:
                print(f"Не удалось применить обновление {target.name}: {exc}")


def main() -> int:
    apply_pending_updates()

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    args = sys.argv[1:]
    auto = "--auto" in args
    athena_args = [arg for arg in args if arg != "--auto"]

    try:
        from core import updater
        updater.check_and_update(auto=auto)
    except Exception as exc:  # noqa: BLE001 — обновление не должно мешать запуску Athena
        print(f"Обновление не выполнено: {exc}")

    return subprocess.call([sys.executable, str(ROOT / "athena.py"), *athena_args])


if __name__ == "__main__":
    raise SystemExit(main())
