"""Тесты консольного интерфейса (interface/cli.py): команды и память сессий."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import memory  # noqa: E402
from core.loop import Agent  # noqa: E402
from interface.cli import HELP, Cli  # noqa: E402

pytestmark = pytest.mark.smoke


@pytest.fixture
def cli():
    agent = Agent(active_model="rules_v0", max_steps=10)
    return Cli(agent, {"active_model": "rules_v0"})


def test_help_lists_all_commands(cli, capsys):
    assert cli.handle_command("/help") is True
    out = capsys.readouterr().out
    assert out.strip() == HELP
    for command in ("/help", "/models", "/model", "/history", "/clear", "/update", "/exit"):
        assert command in out


def test_unknown_command_shows_help(cli, capsys):
    assert cli.handle_command("/нет-такой") is True
    assert "Неизвестная команда" in capsys.readouterr().out


def test_history_shows_recent_lines(cli, capsys):
    cli.handle_command("/history")
    assert capsys.readouterr().out.strip() == "История пуста."

    cli.handle_input("реши x+3=11")
    cli.handle_command("/history")
    out = capsys.readouterr().out
    assert "Вы: реши x+3=11" in out
    assert "Athena: x=8" in out


def test_conversation_is_remembered_between_sessions(capsys):
    first = Cli(Agent(active_model="rules_v0"), {"active_model": "rules_v0"})
    first.handle_input("реши x+3=11")
    capsys.readouterr()

    # Новый запуск: история подхватывается из data/memory/history.json.
    second = Cli(Agent(active_model="rules_v0"), {"active_model": "rules_v0"})
    assert second.history[-2:] == [
        {"role": "user", "content": "реши x+3=11"},
        {"role": "assistant", "content": "x=8"},
    ]
    # Прошлые реплики доходят до мозга в state["history"].
    seen = {}
    real_think = second.agent.model.think

    def spy(state):
        seen["history"] = list(state.get("history", []))
        return real_think(state)

    second.agent.model.think = spy
    second.handle_input("реши 2+2")
    assert {"role": "user", "content": "реши x+3=11"} in seen["history"]
    assert {"role": "assistant", "content": "x=8"} in seen["history"]
    assert {"role": "user", "content": "реши 2+2"} in seen["history"]


def test_clear_forgets_history_and_file(cli, capsys):
    cli.handle_input("реши 2+2")
    capsys.readouterr()
    assert memory.MEMORY_FILE.is_file()

    cli.handle_command("/clear")

    assert capsys.readouterr().out.strip() == "История очищена."
    assert cli.history == []
    assert not memory.MEMORY_FILE.exists()


def test_update_command_calls_updater(cli, capsys, monkeypatch):
    from core import updater

    calls = []
    monkeypatch.setattr(updater, "check_and_update",
                        lambda *args, **kwargs: calls.append(True) or {"status": "no_update"})

    cli.handle_command("/update")

    assert calls == [True]
    assert "Обновлений нет." in capsys.readouterr().out


def test_update_command_handles_updater_failure(cli, capsys, monkeypatch):
    from core import updater

    def boom(*args, **kwargs):
        raise RuntimeError("сеть недоступна")

    monkeypatch.setattr(updater, "check_and_update", boom)

    assert cli.handle_command("/update") is True  # CLI не падает
    assert "Обновление не выполнено" in capsys.readouterr().out


def test_update_command_reports_updated(cli, capsys, monkeypatch):
    from core import updater

    monkeypatch.setattr(updater, "check_and_update", lambda *a, **k: {"status": "updated"})
    cli.handle_command("/update")
    assert "перезапустите Athena" in capsys.readouterr().out


def test_exit_returns_false(cli):
    assert cli.handle_command("/exit") is False
    assert cli.handle_command("/quit") is False


def test_run_bat_exists_and_launches_run_py():
    bat = ROOT / "run.bat"
    assert bat.is_file()
    raw = bat.read_bytes()
    text = raw.decode("utf-8")
    assert "run.py" in text
    assert ".venv" in text  # использует venv, если он есть
    assert b"\r\n" in raw  # CRLF для Windows


def test_no_memory_flag_is_supported():
    source = (ROOT / "athena.py").read_text(encoding="utf-8")
    assert "--no-memory" in source
