"""Тесты памяти между сессиями (core/memory.py): без настоящей data/ (conftest)."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import memory  # noqa: E402

pytestmark = pytest.mark.smoke


def test_load_history_without_file_is_empty():
    assert memory.load_history() == []


def test_save_and_load_roundtrip():
    messages = [{"role": "user", "content": "привет"},
                {"role": "assistant", "content": "здравствуйте"}]
    memory.save_history(messages)

    assert memory.load_history() == messages
    data = json.loads(memory.MEMORY_FILE.read_text(encoding="utf-8"))
    assert data["messages"] == messages
    assert "saved_at" in data


def test_history_is_limited_to_max_messages():
    messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"реплика {i}"}
                for i in range(memory.MAX_MESSAGES + 15)]

    memory.save_history(messages)
    loaded = memory.load_history()

    assert len(loaded) == memory.MAX_MESSAGES == 40
    # Храним последние сообщения, а не первые.
    assert loaded[-1]["content"] == f"реплика {memory.MAX_MESSAGES + 14}"
    assert loaded[0]["content"] == "реплика 15"


def test_broken_or_foreign_history_is_ignored():
    memory.MEMORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    memory.MEMORY_FILE.write_text("{не json", encoding="utf-8")
    assert memory.load_history() == []

    memory.MEMORY_FILE.write_text(json.dumps({"messages": "не список"}), encoding="utf-8")
    assert memory.load_history() == []

    # Мусорные записи отбрасываются, хорошие остаются.
    memory.MEMORY_FILE.write_text(json.dumps([
        {"role": "user", "content": "норм"},
        {"role": "system", "content": "нельзя"},
        {"role": "assistant", "content": ""},
        "строка",
        {"role": "assistant", "content": "ответ"},
    ]), encoding="utf-8")
    assert memory.load_history() == [
        {"role": "user", "content": "норм"},
        {"role": "assistant", "content": "ответ"},
    ]


def test_clear_history_removes_file():
    memory.save_history([{"role": "user", "content": "забудь"}])
    assert memory.MEMORY_FILE.is_file()

    memory.clear_history()

    assert not memory.MEMORY_FILE.exists()
    assert memory.load_history() == []


def test_memory_errors_never_break_athena(monkeypatch, tmp_path):
    """Ошибка записи (например, нет прав) не роняет Athena."""
    blocker = tmp_path / "file-not-dir"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(memory, "MEMORY_FILE", blocker / "history.json")

    memory.save_history([{"role": "user", "content": "привет"}])  # не должно упасть
    assert memory.load_history() == []


def test_tests_never_write_real_memory():
    """Память тестами пишется в tmp_path, а не в настоящую data/memory/."""
    assert memory.MEMORY_FILE.name == "history.json"
    assert memory.MEMORY_FILE.is_absolute()
    assert memory.MEMORY_FILE.parent.name == "memory"
    assert not str(memory.MEMORY_FILE).startswith(str(ROOT / "data" / "memory"))
