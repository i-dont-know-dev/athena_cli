"""Чтение и запись data/config.json."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "data" / "config.json"

DEFAULTS = {
    "active_model": "rules_v0",
    "max_steps": 10,
    # Порядок бэкендов поиска (модуль web): backend="auto" не используем — он случайный.
    "search": {"backends": ["yahoo", "bing", "brave", "duckduckgo", "mojeek"]},
}


def load_config() -> dict:
    """Читает конфиг; при ошибке возвращает значения по умолчанию."""
    config = dict(DEFAULTS)
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            config.update(data)
    except (OSError, ValueError):
        pass
    return config


def save_config(config: dict) -> None:
    """Сохраняет конфиг в data/config.json."""
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
