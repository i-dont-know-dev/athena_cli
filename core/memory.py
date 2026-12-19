"""Память Athena между сессиями: последние реплики в data/memory/history.json.

Память — это просто история разговора (роль + текст), чтобы при новом запуске
мозг видел, о чём говорили в прошлый раз. Никаких команд из памяти не
исполняется: это данные, а не приказы.

Файл data/memory/ защищён от обновлений (data/ в PROTECTED), а ошибки
чтения/записи не должны ронять Athena: нет файла или он битый — начинаем
с пустой истории.
"""

import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MEMORY_DIR = ROOT / "data" / "memory"
MEMORY_FILE = MEMORY_DIR / "history.json"
# Сколько последних сообщений хранить (20 пар «вопрос — ответ»).
MAX_MESSAGES = 40
# Сколько сообщений показывать командой /history.
SHOW_LAST = 10


def _clean(messages) -> list:
    """Оставляет только пары роль/текст: без лишних полей и пустых реплик."""
    cleaned = []
    for item in messages or []:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role", "")).strip().lower()
        content = str(item.get("content", "")).strip()
        if role not in ("user", "assistant") or not content:
            continue
        cleaned.append({"role": role, "content": content})
    return cleaned[-MAX_MESSAGES:]


def _path(path=None) -> Path:
    return Path(path) if path is not None else Path(MEMORY_FILE)


def load_history(path=None) -> list:
    """Читает историю из data/memory/history.json. Нет файла или битый — []."""
    try:
        raw = _path(path).read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return []
    if isinstance(data, dict):
        data = data.get("messages")
    return _clean(data if isinstance(data, list) else [])


def save_history(messages, path=None) -> None:
    """Сохраняет последние сообщения (не больше MAX_MESSAGES). Ошибки не роняют Athena."""
    payload = {
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "messages": _clean(messages),
    }
    target = _path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    except OSError:
        pass


def clear_history(path=None) -> None:
    """Забывает историю: файл памяти удаляется (если он есть)."""
    try:
        _path(path).unlink(missing_ok=True)
    except OSError:
        pass
