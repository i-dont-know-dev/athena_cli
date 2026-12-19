"""Фоновый конспект: пока человек молчит, мозг досматривает темы и записывает,
что нового узнал.

Работает в отдельном потоке-демоне: раз в несколько секунд проверяет темы из
data/memory/mind_state.json (список «topics») и, если по теме ещё мало
записей, ищет в интернете через модуль web (тот же безопасный fetch/search с
проверкой адресов и лимитами) и дописывает короткую запись в
data/memory/journal.jsonl. Сеть подменяемая: web-функция передаётся
параметром (по умолчанию modules.web.module.search), поэтому тесты не ходят
в интернет.

Конспект — это данные, а не команды: никто не исполняет его как инструкции.
Ошибки фона не должны ронять Athena.
"""

import json
import threading
from datetime import datetime
from pathlib import Path

from core import memory

# Как часто проверять темы и сколько ждать после последней реплики человека.
IDLE_DELAY = 20.0      # секунд тишины, после которых пора «подумать в фоне»
POLL_INTERVAL = 5.0    # как часто просыпается поток
# Сколько тем за один проход максимум (чтобы не грузить сеть пачкой).
MAX_TOPICS_PER_RUN = 2
# Сколько записей по одной теме достаточно, чтобы не искать снова.
ENTRIES_PER_TOPIC = 3

_stop = threading.Event()
_thread = None
_last_input_at = [0.0]


def journal_file() -> Path:
    return Path(memory.MEMORY_DIR) / "journal.jsonl"


def state_file() -> Path:
    return Path(memory.MEMORY_DIR) / "mind_state.json"


def note_input() -> None:
    """Запомнить время последней реплики человека (фон ждёт тишины)."""
    _last_input_at[0] = datetime.now().timestamp()


def _read_state() -> dict:
    try:
        data = json.loads(state_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(state: dict) -> None:
    try:
        state_file().parent.mkdir(parents=True, exist_ok=True)
        state_file().write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8")
    except OSError:
        pass


def load_journal(limit: int = 200) -> list:
    try:
        lines = journal_file().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    entries = []
    for raw in lines:
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("text"):
            entries.append(item)
    return entries[-limit:]


def _entries_count(topic: str) -> int:
    return sum(1 for entry in load_journal(500) if entry.get("topic") == topic)


def _default_search(query: str) -> str:
    """Поиск через модуль web (с безопасной проверкой адресов)."""
    from modules.web import module as web_module

    return web_module.search(query)


def _first_sentence(text: str, limit: int = 180) -> str:
    cleaned = " ".join((text or "").split())
    for part in cleaned.split(". "):
        part = part.strip(" .;:-—–")
        if len(part) >= 15:
            return part[:limit]
    return cleaned[:limit]


def think_in_background(search=None, topics=None) -> list:
    """Один проход фонового конспекта: по темам ищет новое, пишет в журнал.

    Возвращает список добавленных записей. search — подмена поиска для тестов.
    """
    search = search or _default_search
    state = _read_state()
    topics = topics if topics is not None else state.get("topics") or []
    added = []
    done = 0
    for item in list(topics):
        if done >= MAX_TOPICS_PER_RUN:
            break
        topic = str((item or {}).get("topic", "")).strip()
        if not topic or _entries_count(topic) >= ENTRIES_PER_TOPIC:
            continue
        query = f"{topic} — это"
        try:
            found = search(query)
        except Exception:  # noqa: BLE001 — сеть/поиск могут не сработать
            continue
        sentence = _first_sentence(found)
        if not sentence:
            continue
        entry = {
            "at": datetime.now().isoformat(timespec="seconds"),
            "topic": topic,
            "text": f"про {topic}: {sentence}",
            "source": "web",
            "background": True,
        }
        try:
            journal_file().parent.mkdir(parents=True, exist_ok=True)
            with journal_file().open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            break
        added.append(entry)
        done += 1
    return added


def _loop(search=None) -> None:
    while not _stop.is_set():
        try:
            last = _last_input_at[0]
            now = datetime.now().timestamp()
            if last and now - last >= IDLE_DELAY:
                think_in_background(search=search)
                _last_input_at[0] = now  # не крутить одно и то же каждую секунду
        except Exception:  # noqa: BLE001 — фон не должен ронять Athena
            pass
        _stop.wait(POLL_INTERVAL)


def start(search=None) -> None:
    """Запустить фоновый поток (демон). Повторный запуск ничего не делает."""
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(search,), name="athena-journal", daemon=True)
    _thread.start()


def stop() -> None:
    """Остановить фоновый поток (перед выходом)."""
    _stop.set()
    thread = _thread
    if thread is not None and thread.is_alive():
        thread.join(timeout=1.0)
