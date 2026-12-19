"""Тесты модуля files и песочницы core.safety (pytest)."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import safety  # noqa: E402
from core.safety import SandboxError, confirm, safe_path  # noqa: E402

_MODULE_PATH = Path(__file__).with_name("module.py")
_spec = importlib.util.spec_from_file_location("files_module_under_test", _MODULE_PATH)
files_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(files_module)
run = files_module.run

# Быстрые проверки: только эти тесты запускаются после обновления.
pytestmark = pytest.mark.smoke


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Изолированная песочница workspace/ на время теста."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    monkeypatch.setattr(safety, "WORKSPACE", ws)
    return ws


@pytest.fixture
def asked(monkeypatch):
    """Управляет ответом confirm() и записывает заданные вопросы."""
    calls = []

    def fake_confirm(action, ask=None):
        calls.append(action)
        return fake_confirm.answer

    fake_confirm.answer = False
    fake_confirm.calls = calls
    monkeypatch.setattr(safety, "confirm", fake_confirm)
    return fake_confirm


# ---------- обычные операции ----------

def test_write_creates_file_without_confirmation(sandbox, asked):
    response = run("write notes.txt привет мир")
    assert response == {"ok": True, "result": "записано: notes.txt", "error": None}
    assert (sandbox / "notes.txt").read_text(encoding="utf-8") == "привет мир"
    assert asked.calls == []  # новый файл — подтверждение не нужно


def test_write_multiline_and_empty(sandbox):
    run("write a.txt\nстрока 1\nстрока 2")
    assert (sandbox / "a.txt").read_text(encoding="utf-8") == "строка 1\nстрока 2"
    run("write empty.txt")
    assert (sandbox / "empty.txt").read_text(encoding="utf-8") == ""


def test_write_quoted_name_with_spaces(sandbox):
    response = run('write "мой отчет.txt" итог')
    assert response["ok"] is True
    assert (sandbox / "мой отчет.txt").read_text(encoding="utf-8") == "итог"
    assert run('read "мой отчет.txt"')["result"] == "итог"


def test_write_nested_creates_folders(sandbox):
    response = run("write sub/dir/x.txt данные")
    assert response["ok"] is True
    assert (sandbox / "sub" / "dir" / "x.txt").read_text(encoding="utf-8") == "данные"


def test_read_file(sandbox):
    (sandbox / "a.txt").write_text("строка\n", encoding="utf-8")
    assert run("read a.txt")["result"] == "строка"


def test_read_empty_file(sandbox):
    (sandbox / "e.txt").write_text("", encoding="utf-8")
    assert run("read e.txt")["result"] == "(пустой файл)"


def test_read_missing_and_directory(sandbox):
    assert run("read nope.txt")["ok"] is False
    (sandbox / "dir").mkdir()
    assert run("read dir")["ok"] is False


def test_list_empty_and_filled(sandbox):
    assert run("list")["result"] == "пусто"
    (sandbox / "b.txt").write_text("x", encoding="utf-8")
    (sandbox / "a.txt").write_text("x", encoding="utf-8")
    (sandbox / "sub").mkdir()
    assert run("list")["result"] == "a.txt, b.txt, sub/"


def test_list_subfolder_and_missing(sandbox):
    (sandbox / "sub").mkdir()
    (sandbox / "sub" / "x.txt").write_text("x", encoding="utf-8")
    assert run("list sub")["result"] == "x.txt"
    assert run("list nope")["ok"] is False


def test_overwrite_requires_confirm(sandbox, asked):
    (sandbox / "a.txt").write_text("старое", encoding="utf-8")
    asked.answer = False
    response = run("write a.txt новое")
    assert response["ok"] is False and "отменено" in response["error"]
    assert (sandbox / "a.txt").read_text(encoding="utf-8") == "старое"
    assert asked.calls and "a.txt" in asked.calls[0]

    asked.answer = True
    response = run("write a.txt новое")
    assert response["ok"] is True
    assert (sandbox / "a.txt").read_text(encoding="utf-8") == "новое"


def test_delete_requires_confirm(sandbox, asked):
    (sandbox / "a.txt").write_text("x", encoding="utf-8")
    asked.answer = False
    assert run("delete a.txt")["ok"] is False
    assert (sandbox / "a.txt").exists()

    asked.answer = True
    response = run("delete a.txt")
    assert response["ok"] is True
    assert not (sandbox / "a.txt").exists()


def test_delete_missing_and_directory(sandbox, asked):
    asked.answer = True
    assert run("delete nope.txt")["ok"] is False
    (sandbox / "dir").mkdir()
    assert run("delete dir")["ok"] is False
    assert (sandbox / "dir").exists()


def test_unknown_action_and_empty_input(sandbox):
    assert run("")["ok"] is False
    assert run("копируй a.txt b.txt")["ok"] is False


# ---------- попытки выхода из песочницы ----------

@pytest.mark.parametrize(
    "bad_path",
    [
        "../x",
        "..\\x",
        "../x.txt",
        "sub/../../x",
        "..",
        "workspace/../data/config.json",
        "workspace/../../etc/passwd",
        "C:\\Windows",
        "c:/Windows/System32",
        "C:\\Windows\\System32\\cmd.exe",
        "/etc/passwd",
        "\\\\server\\share\\x",
        "//server/share/x",
    ],
)
def test_safe_path_blocks_escape(sandbox, bad_path):
    # Проверяем только тип исключения: текст ошибки зависит от ОС.
    with pytest.raises(SandboxError):
        safe_path(bad_path)


@pytest.mark.parametrize(
    "command",
    [
        "read ../x",
        "write ../x данные",
        "delete ../x",
        "list ..",
        "read C:\\Windows\\win.ini",
        "write C:\\Windows\\evil.txt данные",
        "read workspace/../data/config.json",
        "write workspace/../data/config.json {}",
        "read /etc/passwd",
        "delete workspace/../data/config.json",
    ],
)
def test_module_blocks_escape(sandbox, asked, command):
    asked.answer = True  # даже с подтверждением выход запрещён
    response = run(command)
    assert response["ok"] is False
    assert response["error"]  # текст зависит от ОС, важен сам отказ


def test_full_path_inside_workspace_is_allowed(sandbox):
    """Полный путь, который лежит внутри workspace/, разрешён на любой ОС."""
    target = sandbox / "sub" / "a.txt"
    assert safe_path(str(target)) == target
    assert safe_path(str(sandbox)) == sandbox


def test_full_path_outside_workspace_is_blocked(sandbox):
    """Полный путь вне workspace/ блокируется на любой ОС."""
    outside = sandbox.parent / "outside.txt"
    with pytest.raises(SandboxError):
        safe_path(str(outside))
    with pytest.raises(SandboxError):
        safe_path(str(sandbox.parent))


def test_windows_style_abs_path_inside_and_outside(sandbox):
    """Путь с диском: внутри workspace можно, C:\\Windows — нельзя (логика _check_prefix)."""
    from core import safety

    inside = r"C:\Users\user\athena\workspace\a.txt"
    outside = r"C:\Windows\System32\cmd.exe"
    if safety.IS_WINDOWS:
        # На Windows ранняя проверка диска не срабатывает: решает resolve().
        safety._check_prefix(inside, inside)  # не должно бросить
        safety._check_prefix(outside, outside)  # тоже не бросает — решит resolve()
        with pytest.raises(SandboxError):
            safe_path(outside)
    else:
        # На не-Windows путь с диском отсекается сразу.
        with pytest.raises(SandboxError):
            safe_path(inside)
        with pytest.raises(SandboxError):
            safe_path(outside)
        # А симуляция Windows-режима: шаблон диска не мешает ранней проверке.
        old = safety.IS_WINDOWS
        safety.IS_WINDOWS = True
        try:
            safety._check_prefix(inside, inside)
        finally:
            safety.IS_WINDOWS = old


def test_safe_path_inside_and_normalization(sandbox):
    assert safe_path("a.txt") == sandbox / "a.txt"
    assert safe_path("sub/../a.txt") == sandbox / "a.txt"
    assert safe_path("workspace/a.txt") == sandbox / "a.txt"
    assert safe_path(str(sandbox / "a.txt")) == sandbox / "a.txt"


def test_safe_path_empty_means_workspace_root(sandbox):
    assert safe_path("") == sandbox
    assert safe_path(".") == sandbox


def test_symlink_file_outside_is_blocked(sandbox, asked):
    outside = sandbox.parent / "secret.txt"
    outside.write_text("секрет", encoding="utf-8")
    link = sandbox / "link.txt"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("симлинки недоступны")
    with pytest.raises(SandboxError):
        safe_path("link.txt")
    assert run("read link.txt")["ok"] is False
    asked.answer = True
    assert run("write link.txt взлом")["ok"] is False
    assert outside.read_text(encoding="utf-8") == "секрет"


def test_symlink_dir_outside_is_blocked(sandbox, asked):
    outside_dir = sandbox.parent / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "x.txt").write_text("секрет", encoding="utf-8")
    link = sandbox / "linkdir"
    try:
        link.symlink_to(outside_dir, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("симлинки недоступны")
    with pytest.raises(SandboxError):
        safe_path("linkdir/x.txt")
    assert run("list linkdir")["ok"] is False
    assert run("read linkdir/x.txt")["ok"] is False
    assert run("write linkdir/new.txt данные")["ok"] is False
    assert not (outside_dir / "new.txt").exists()


def test_symlink_inside_workspace_allowed(sandbox):
    (sandbox / "real.txt").write_text("ок", encoding="utf-8")
    try:
        (sandbox / "alias.txt").symlink_to(sandbox / "real.txt")
    except (OSError, NotImplementedError):
        pytest.skip("симлинки недоступны")
    assert run("read alias.txt")["result"] == "ок"


# ---------- confirm() ----------

def test_confirm_parses_yes_and_no():
    assert confirm("удалить a.txt", ask=lambda _: "y") is True
    assert confirm("удалить a.txt", ask=lambda _: "Y") is True
    assert confirm("удалить a.txt", ask=lambda _: " да ") is True
    assert confirm("удалить a.txt", ask=lambda _: "n") is False
    assert confirm("удалить a.txt", ask=lambda _: "") is False


def test_confirm_eof_means_no():
    def boom(_):
        raise EOFError

    assert confirm("удалить a.txt", ask=boom) is False


def test_confirm_uses_input_by_default(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _prompt: "y")
    assert safety.confirm("удалить a.txt") is True
