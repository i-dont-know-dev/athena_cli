"""Простой лог Athena в data/logs/athena.log (UTF-8)."""

from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_FILE = ROOT / "data" / "logs" / "athena.log"


def log_event(message: str) -> None:
    """Дописывает строку в лог. Ошибки записи не должны ронять Athena."""
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {message}\n")
    except OSError:
        pass


def read_log(path=None) -> str:
    """Читает лог как UTF-8. Нет файла — пустая строка."""
    target = Path(path) if path is not None else LOG_FILE
    try:
        return target.read_text(encoding="utf-8")
    except OSError:
        return ""
