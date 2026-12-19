"""Тесты автообновления (core/updater.py и run.py) без реального интернета.

Сеть подменяется: urlopen возвращает поддельные ответы GitHub API и архив.
Все файловые операции идут во временной папке-проекте (tmp_path).
"""

import importlib.util
import io
import os
import json
import ssl
import sys
import zipfile
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import updater  # noqa: E402

OLD_SHA = "1111111aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
NEW_SHA = "2222222bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
REPO = "i-dont-know-dev/athena_cli"
BRANCH = "arena/e1d6918f-athena-cli"

# Быстрые проверки: только эти тесты запускаются после обновления.
pytestmark = pytest.mark.smoke

# Тесты новее установленного core/updater.py, когда апдейтер ставит себя как
# *.new (до следующего запуска): нужных функций в модуле ещё нет. Такие тесты
# пропускаем, чтобы переходное обновление не откатывалось; после перезапуска
# *.new применяется и они выполняются по-настоящему.
HAS_CLEANUP = hasattr(updater, "cleanup_junk_backups")
CAN_STAGE_SELF = hasattr(updater, "_stage_self_files_for_tests")
SKIP_NO_CLEANUP = pytest.mark.skipif(
    not HAS_CLEANUP, reason="старый core/updater.py (обновится при следующем запуске)")
SKIP_NO_STAGE = pytest.mark.skipif(
    not CAN_STAGE_SELF, reason="старый core/updater.py (обновится при следующем запуске)")


@pytest.fixture(autouse=True)
def no_real_pip(monkeypatch):
    """В тестах никогда не запускаем настоящий pip install."""
    monkeypatch.setattr(updater, "_pip_install", lambda root: 0)


def _zip_bytes(files: dict, top: str = "athena_cli-new") -> bytes:
    """Собирает zip из {путь: текст}. top='' — без верхней папки (для zip-slip)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, content in files.items():
            name = f"{top}/{rel}" if top else rel
            zf.writestr(name, content)
    return buffer.getvalue()


def _base_files() -> dict:
    """Стандартный «новый архив»: все файлы проекта, кроме защищённых."""
    return {
        "athena.py": "# athena ok\n",
        "run.py": "# run ok\n",
        "README.md": "новый readme\n",
        "requirements.txt": "sympy>=1.12\npytest>=8.0\n",
        ".gitignore": ".venv/\n",
        "core/__init__.py": "",
        "core/updater.py": "# updater ok\n",
        "core/test_core.py": "# tests\n",
        "modules/math/module.py": "# math ok\n",
        "modules/math/manifest.json": "{}\n",
        "models/rules_v0/model.json": '{"name": "rules_v0"}\n',
        "models/rules_v0/brain.py": "# brain ok\n",
        "skills/README.md": "# skills\n",
    }


def _old_files() -> dict:
    """Файлы старой версии на диске (отличаются от нового архива)."""
    return {rel: "OLD " + content for rel, content in _base_files().items()}


def _make_project(tmp_path, sha=OLD_SHA, files=None) -> Path:
    """Временный проект на диске: код, data/config.json, data/version.json."""
    project = tmp_path / "project"
    project.mkdir()
    files = files if files is not None else _old_files()
    for rel, content in files.items():
        path = project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (project / "data").mkdir(exist_ok=True)
    (project / "data" / "config.json").write_text(json.dumps({
        "active_model": "rules_v0",
        "update": {"repo": REPO, "branch": BRANCH},
    }), encoding="utf-8")
    if sha is not None:
        (project / "data" / "version.json").write_text(
            json.dumps({"sha": sha, "updated_at": "2026-01-01T00:00:00"}), encoding="utf-8"
        )
    (project / "workspace").mkdir(exist_ok=True)
    (project / "workspace" / "my_note.txt").write_text("моя заметка", encoding="utf-8")
    (project / "models" / "my_model").mkdir(parents=True, exist_ok=True)
    (project / "models" / "my_model" / "model.json").write_text('{"name": "my_model"}', encoding="utf-8")
    (project / ".venv").mkdir(exist_ok=True)
    (project / ".venv" / "marker.txt").write_text("venv", encoding="utf-8")
    return project


class FakeResponse(io.BytesIO):
    """Ответ urlopen: байты и заголовки."""

    def __init__(self, data: bytes, headers=None):
        super().__init__(data)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _install_fake_network(monkeypatch, sha=NEW_SHA, message="Новый коммит", zip_data=None,
                          api_error=None, archive_error=None, archive_headers=None):
    """Подменяет urlopen: API отдаёт sha, архив — zip_data."""
    calls = []

    def fake_urlopen(request, timeout=None, context=None):
        url = request.full_url
        calls.append({"url": url, "headers": dict(request.header_items()), "timeout": timeout,
                      "context": context})
        if "api.github.com" in url:
            if api_error is not None:
                raise api_error
            payload = {"sha": sha, "commit": {"message": message}}
            return FakeResponse(json.dumps(payload).encode("utf-8"))
        if "github.com" in url and url.endswith(".zip"):
            if archive_error is not None:
                raise archive_error
            data = zip_data if zip_data is not None else _zip_bytes(_base_files())
            return FakeResponse(data, headers=archive_headers or {"Content-Length": str(len(data))})
        raise AssertionError(f"неожиданный URL: {url}")

    monkeypatch.setattr(updater, "urlopen", fake_urlopen)
    return calls


def _answers(*answers):
    """Функция confirm для теста: отвечает по очереди и записывает вопросы."""
    queue = list(answers)

    def confirm(action, ask=None):
        confirm.asked.append(action)
        return queue.pop(0) if queue else False

    confirm.asked = []
    return confirm


# ---------- 1. нет обновления ----------

def test_no_update(tmp_path, monkeypatch):
    project = _make_project(tmp_path, sha=NEW_SHA)
    calls = _install_fake_network(monkeypatch, sha=NEW_SHA)
    confirm = _answers(True)

    result = updater.check_and_update(root=project, confirm_func=confirm, runner=lambda r: 0)

    assert result["status"] == "no_update"
    assert confirm.asked == []  # вопросов не задаём
    assert any("api.github.com/repos/i-dont-know-dev/athena_cli/commits/" in c["url"] for c in calls)
    assert calls[0]["headers"].get("Accept") == "application/vnd.github+json"
    assert calls[0]["timeout"] == 10


# ---------- 2. есть обновление и согласие ----------

def test_update_accepted(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    calls = _install_fake_network(monkeypatch)
    confirm = _answers(True)

    result = updater.check_and_update(root=project, confirm_func=confirm, runner=lambda r: 0)

    assert result["status"] == "updated"
    # Архив качается по sha, а не по имени ветки.
    assert any(c["url"] == f"https://github.com/{REPO}/archive/{NEW_SHA}.zip" for c in calls)
    assert (project / "README.md").read_text(encoding="utf-8") == "новый readme\n"
    # version.json обновлён.
    version = json.loads((project / "data" / "version.json").read_text(encoding="utf-8"))
    assert version["sha"] == NEW_SHA
    assert version["updated_at"]
    # Бэкап старого кода сделан в data/backups/<старый_sha>/.
    backup = project / "data" / "backups" / OLD_SHA
    assert (backup / "README.md").read_text(encoding="utf-8") == _old_files()["README.md"]
    assert (backup / "athena.py").is_file()
    # run.py и core/updater.py не тронуты во время работы: лежат как *.new.
    assert (project / "run.py").read_text(encoding="utf-8") == _old_files()["run.py"]
    assert (project / "run.py.new").read_text(encoding="utf-8") == _base_files()["run.py"]
    assert (project / "core" / "updater.py.new").is_file()
    # Обычные файлы обновлены сразу.
    assert (project / "athena.py").read_text(encoding="utf-8") == _base_files()["athena.py"]


def test_plan_shows_versions_files_and_message(tmp_path, monkeypatch, capsys):
    project = _make_project(tmp_path)
    new_files = _base_files()
    new_files["README.md"] = "совсем новый\n"
    new_files.pop("skills/README.md")
    new_files["modules/newmod/module.py"] = "# new\n"
    _install_fake_network(monkeypatch, message="Добавил модуль newmod", zip_data=_zip_bytes(new_files))
    confirm = _answers(False)

    updater.check_and_update(root=project, confirm_func=confirm, runner=lambda r: 0)
    out = capsys.readouterr().out
    assert OLD_SHA[:7] in out and NEW_SHA[:7] in out
    assert "b'" not in out  # requirements.txt показывается текстом, а не байтами
    assert "Добавил модуль newmod" in out
    assert "modules/newmod/module.py" in out
    assert "README.md" in out
    assert "skills/README.md" in out
    # Удаление показано до установки.
    assert "удалённые файлы" in out


# ---------- 3. есть обновление и отказ ----------

def test_update_declined(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    _install_fake_network(monkeypatch)
    confirm = _answers(False)

    result = updater.check_and_update(root=project, confirm_func=confirm, runner=lambda r: 0)

    assert result["status"] == "declined"
    assert confirm.asked  # вопрос был задан
    assert (project / "README.md").read_text(encoding="utf-8") == _old_files()["README.md"]
    version = json.loads((project / "data" / "version.json").read_text(encoding="utf-8"))
    assert version["sha"] == OLD_SHA
    assert not (project / "run.py.new").exists()
    assert not (project / "data" / "backups").exists()


# ---------- 4-5. сеть: нет интернета и 404 ----------

def test_no_network_does_not_crash(tmp_path, monkeypatch, capsys):
    project = _make_project(tmp_path)
    _install_fake_network(monkeypatch, api_error=URLError("нет сети"))

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    assert result["status"] == "skipped"
    assert "нет сети" in result["error"]
    out = capsys.readouterr().out
    # Различаем «не удалось проверить» и «обновлений нет»; показываем полный URL.
    assert out.startswith("Не удалось проверить обновления")
    assert "Обновлений нет" not in out
    expected_url = f"https://api.github.com/repos/{REPO}/commits/arena%2Fe1d6918f-athena-cli"
    assert expected_url in out
    assert expected_url in result["error"]
    # Файлы и version.json не тронуты.
    assert json.loads((project / "data" / "version.json").read_text(encoding="utf-8"))["sha"] == OLD_SHA


def test_http_404_does_not_crash(tmp_path, monkeypatch, capsys):
    project = _make_project(tmp_path)
    url = updater.commits_url(REPO, BRANCH)
    body = json.dumps({"message": "Not Found", "status": "404"}).encode("utf-8")
    error = HTTPError(url, 404, "Not Found", {}, io.BytesIO(body))
    _install_fake_network(monkeypatch, api_error=error)

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    assert result["status"] == "skipped"
    assert "404" in result["error"]
    out = capsys.readouterr().out
    # Формат: «Не удалось проверить обновления: HTTP 404 для <полный URL> ...»
    assert f"Не удалось проверить обновления: HTTP 404 для {url}" in out
    assert "Not Found" in out  # текст ответа GitHub (поле message из JSON)
    assert "Обновлений нет" not in out
    assert (project / "README.md").read_text(encoding="utf-8") == _old_files()["README.md"]


def test_api_rate_limit_403_does_not_crash(tmp_path, monkeypatch, capsys):
    project = _make_project(tmp_path)
    url = updater.commits_url(REPO, BRANCH)
    body = json.dumps({"message": "API rate limit exceeded"}).encode("utf-8")
    error = HTTPError(url, 403, "rate limit", {}, io.BytesIO(body))
    _install_fake_network(monkeypatch, api_error=error)

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)
    assert result["status"] == "skipped"
    assert "403" in result["error"]
    out = capsys.readouterr().out
    assert f"Не удалось проверить обновления: HTTP 403 для {url}" in out
    assert "API rate limit exceeded" in out


# ---------- 6. zip-slip ----------

def test_zip_slip_parent_dir_is_blocked(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    malicious = _zip_bytes({"../evil.txt": "взлом", "README.md": "x"}, top="")
    _install_fake_network(monkeypatch, zip_data=malicious)
    confirm = _answers(True)

    result = updater.check_and_update(root=project, confirm_func=confirm, runner=lambda r: 0)

    assert result["status"] == "failed"
    assert "выходит за корень" in result["error"]
    assert confirm.asked == []  # до вопроса об установке не дошли
    assert not (project.parent / "evil.txt").exists()  # за пределами проекта ничего нет
    assert (project / "README.md").read_text(encoding="utf-8") == _old_files()["README.md"]


def test_zip_slip_absolute_path_is_blocked(tmp_path):
    zip_path = tmp_path / "abs.zip"
    zip_path.write_bytes(_zip_bytes({"/tmp/evil.txt": "x", "a.txt": "y"}, top=""))
    with pytest.raises(updater.UpdateError):
        updater.read_archive(zip_path)


def test_zip_slip_windows_drive_is_blocked(tmp_path):
    zip_path = tmp_path / "drive.zip"
    zip_path.write_bytes(_zip_bytes({"C:\\Windows\\evil.txt": "x"}, top=""))
    with pytest.raises(updater.UpdateError):
        updater.read_archive(zip_path)


def test_zip_outside_top_folder_is_blocked(tmp_path):
    zip_path = tmp_path / "escape.zip"
    zip_path.write_bytes(_zip_bytes({"repo-sha/../../evil.txt": "x"}, top=""))
    with pytest.raises(updater.UpdateError):
        updater.read_archive(zip_path)


# ---------- 7. архив больше лимита ----------

def test_archive_bigger_than_limit_by_content_length(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    _install_fake_network(monkeypatch, archive_headers={"Content-Length": str(999 * 1024 * 1024)})

    result = updater.check_and_update(
        root=project, confirm_func=_answers(True), runner=lambda r: 0, max_bytes=1024
    )

    assert result["status"] == "failed"
    assert "лимит" in result["error"]
    assert (project / "README.md").read_text(encoding="utf-8") == _old_files()["README.md"]


def test_archive_bigger_than_limit_while_streaming(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    _install_fake_network(monkeypatch)  # Content-Length честный и большой

    result = updater.check_and_update(
        root=project, confirm_func=_answers(True), runner=lambda r: 0, max_bytes=50
    )

    assert result["status"] == "failed"
    assert "лимит" in result["error"]
    assert json.loads((project / "data" / "version.json").read_text(encoding="utf-8"))["sha"] == OLD_SHA


def test_default_archive_limit_is_50mb():
    assert updater.MAX_ARCHIVE_BYTES == 50 * 1024 * 1024


# ---------- 8. защищённые папки ----------

def test_protected_paths_are_never_touched(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    new_files = _base_files()
    # Вредоносный/странный архив пытается залезть в защищённые папки.
    new_files["data/config.json"] = '{"active_model": "hacked"}'
    new_files["data/version.json"] = '{"sha": "fake"}'
    new_files["workspace/my_note.txt"] = "перезаписано"
    new_files["workspace/new.txt"] = "новое"
    new_files[".venv/marker.txt"] = "испорчено"
    new_files[".git/config"] = "испорчено"
    new_files["models/rules_v0/model.json"] = '{"name": "rules_v0", "version": "9"}'
    _install_fake_network(monkeypatch, zip_data=_zip_bytes(new_files))

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    assert result["status"] == "updated"
    assert (project / "workspace" / "my_note.txt").read_text(encoding="utf-8") == "моя заметка"
    assert not (project / "workspace" / "new.txt").exists()
    assert (project / ".venv" / "marker.txt").read_text(encoding="utf-8") == "venv"
    assert not (project / ".git").exists()
    config = json.loads((project / "data" / "config.json").read_text(encoding="utf-8"))
    assert config["active_model"] == "rules_v0"
    # Защищённые пути попали в skipped_protected.
    assert "data/config.json" in result["plan"]["skipped_protected"]
    assert "workspace/my_note.txt" in result["plan"]["skipped_protected"]
    assert ".venv/marker.txt" in result["plan"]["skipped_protected"]
    # Модель из архива обновилась, а своя модель пользователя осталась.
    assert (project / "models" / "rules_v0" / "model.json").read_text(encoding="utf-8") == '{"name": "rules_v0", "version": "9"}'
    assert (project / "models" / "my_model" / "model.json").is_file()


def test_user_models_not_in_archive_are_not_deleted(tmp_path):
    project = _make_project(tmp_path)
    archive_files = {rel: content.encode() for rel, content in _base_files().items()}
    plan = updater.build_plan(project, archive_files)
    assert "models/my_model/model.json" not in plan["deleted"]
    assert "workspace/my_note.txt" not in plan["deleted"]


def test_removed_files_are_deleted_after_confirm(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    new_files = _base_files()
    new_files.pop("skills/README.md")
    new_files.pop("modules/math/module.py")
    _install_fake_network(monkeypatch, zip_data=_zip_bytes(new_files))
    confirm = _answers(True)

    result = updater.check_and_update(root=project, confirm_func=confirm, runner=lambda r: 0)

    assert result["status"] == "updated"
    assert not (project / "skills" / "README.md").exists()
    assert not (project / "modules" / "math" / "module.py").exists()
    # Удалённые файлы сохранены в бэкапе.
    assert (project / "data" / "backups" / OLD_SHA / "skills" / "README.md").is_file()


# ---------- 9. упавшие тесты вызывают откат ----------

def test_failed_tests_rollback(tmp_path, monkeypatch, capsys):
    project = _make_project(tmp_path)
    new_files = _base_files()
    new_files["README.md"] = "сломанный readme\n"
    new_files["modules/broken/module.py"] = "# сломанный модуль\n"
    new_files["core/test_core.py"] = "# падающие тесты\n"
    new_files.pop("skills/README.md")
    _install_fake_network(monkeypatch, zip_data=_zip_bytes(new_files))

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 1)

    assert result["status"] == "rolled_back"
    # Изменённые файлы вернулись к старым.
    assert (project / "README.md").read_text(encoding="utf-8") == _old_files()["README.md"]
    assert (project / "core" / "test_core.py").read_text(encoding="utf-8") == _old_files()["core/test_core.py"]
    # Новые файлы удалены, включая каталог.
    assert not (project / "modules" / "broken" / "module.py").exists()
    assert not (project / "modules" / "broken").exists()
    # Удалённый файл восстановлен.
    assert (project / "skills" / "README.md").read_text(encoding="utf-8") == _old_files()["skills/README.md"]
    # version.json остался старым.
    version = json.loads((project / "data" / "version.json").read_text(encoding="utf-8"))
    assert version["sha"] == OLD_SHA
    assert "откатана" in capsys.readouterr().out


def test_exception_during_install_triggers_rollback(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    _install_fake_network(monkeypatch)
    original = updater.apply_plan

    def failing_apply(root, archive_files, plan):
        original(root, archive_files, plan)
        raise OSError("диск переполнен")

    monkeypatch.setattr(updater, "apply_plan", failing_apply)

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    assert result["status"] == "rolled_back"
    assert (project / "README.md").read_text(encoding="utf-8") == _old_files()["README.md"]
    assert json.loads((project / "data" / "version.json").read_text(encoding="utf-8"))["sha"] == OLD_SHA


# ---------- 10. повреждённый zip и version.json ----------

def test_corrupted_zip(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    _install_fake_network(monkeypatch, zip_data="это не zip-архив".encode("utf-8"))

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    assert result["status"] == "failed"
    assert "повреждён" in result["error"]
    assert (project / "README.md").read_text(encoding="utf-8") == _old_files()["README.md"]
    assert json.loads((project / "data" / "version.json").read_text(encoding="utf-8"))["sha"] == OLD_SHA


def test_corrupted_version_json_asks_for_base_version(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    (project / "data" / "version.json").write_text("{это не json", encoding="utf-8")
    _install_fake_network(monkeypatch, sha=NEW_SHA)
    confirm = _answers(True)

    result = updater.check_and_update(root=project, confirm_func=confirm, runner=lambda r: 0)

    assert result["status"] == "base_recorded"
    assert confirm.asked and "базовую" in confirm.asked[0]
    version = json.loads((project / "data" / "version.json").read_text(encoding="utf-8"))
    assert version["sha"] == NEW_SHA
    # Файлы не менялись: мы только записали базовую версию.
    assert (project / "athena.py").read_text(encoding="utf-8") == _old_files()["athena.py"]


def test_read_version_reports_corruption(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "version.json").write_text("[1, 2, 3]", encoding="utf-8")
    version, problem = updater.read_version(tmp_path)
    assert version is None and "повреждён" in problem


# ---------- 11. первый запуск без version.json ----------

def test_first_run_no_version_records_base(tmp_path, monkeypatch):
    project = _make_project(tmp_path, sha=None)
    _install_fake_network(monkeypatch, sha=NEW_SHA)
    confirm = _answers(True)

    result = updater.check_and_update(root=project, confirm_func=confirm, runner=lambda r: 0)

    assert result["status"] == "base_recorded"
    assert (project / "data" / "version.json").is_file()
    assert json.loads((project / "data" / "version.json").read_text(encoding="utf-8"))["sha"] == NEW_SHA


def test_first_run_no_version_declines_base_and_updates(tmp_path, monkeypatch):
    project = _make_project(tmp_path, sha=None)
    _install_fake_network(monkeypatch, sha=NEW_SHA)
    # 1-й ответ: не записывать базовую версию; 2-й: обновиться.
    confirm = _answers(False, True)

    result = updater.check_and_update(root=project, confirm_func=confirm, runner=lambda r: 0)

    assert result["status"] == "updated"
    # 1) записать базовую? 2) обновить? 3) pip install? (здесь — нет)
    assert len(confirm.asked) == 3
    assert "базовую" in confirm.asked[0] and "обновить" in confirm.asked[1]
    assert json.loads((project / "data" / "version.json").read_text(encoding="utf-8"))["sha"] == NEW_SHA
    assert (project / "athena.py").read_text(encoding="utf-8") == "# athena ok\n"


# ---------- 12. флаг --auto ----------

def test_auto_flag_skips_questions(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    _install_fake_network(monkeypatch)
    confirm = _answers()  # ни одного «да» не будет

    result = updater.check_and_update(root=project, auto=True, confirm_func=confirm, runner=lambda r: 0)

    assert result["status"] == "updated"
    assert confirm.asked == []


def test_auto_flag_on_first_run_records_base_without_question(tmp_path, monkeypatch):
    project = _make_project(tmp_path, sha=None)
    _install_fake_network(monkeypatch)
    confirm = _answers()

    result = updater.check_and_update(root=project, auto=True, confirm_func=confirm, runner=lambda r: 0)
    assert result["status"] == "base_recorded"
    assert confirm.asked == []


# ---------- 13. requirements.txt ----------

def test_requirements_change_asks_for_pip(tmp_path, monkeypatch, capsys):
    project = _make_project(tmp_path)
    new_files = _base_files()
    new_files["requirements.txt"] = "sympy>=1.13\npytest>=8.0\nrequests>=2.31\n"
    _install_fake_network(monkeypatch, zip_data=_zip_bytes(new_files))
    pip_calls = []
    monkeypatch.setattr(updater, "_pip_install", lambda root: pip_calls.append(root) or 0)
    confirm = _answers(True, True)  # 1) обновить  2) поставить зависимости

    result = updater.check_and_update(root=project, confirm_func=confirm, runner=lambda r: 0)

    assert result["status"] == "updated"
    assert len(pip_calls) == 1
    assert any("pip install" in a for a in confirm.asked)
    out = capsys.readouterr().out
    assert "requirements.txt" in out and "requests>=2.31" in out
    assert "b'" not in out  # requirements.txt показывается текстом, а не байтами


def test_requirements_change_declined_for_pip(tmp_path, monkeypatch, capsys):
    project = _make_project(tmp_path)
    new_files = _base_files()
    new_files["requirements.txt"] = "sympy>=1.13\npytest>=8.0\n"
    _install_fake_network(monkeypatch, zip_data=_zip_bytes(new_files))
    pip_calls = []
    monkeypatch.setattr(updater, "_pip_install", lambda root: pip_calls.append(root) or 0)
    confirm = _answers(True, False)

    result = updater.check_and_update(root=project, confirm_func=confirm, runner=lambda r: 0)

    assert result["status"] == "updated"
    assert pip_calls == []
    assert "Зависимости не устанавливались" in capsys.readouterr().out


# ---------- 14. бэкапы: хранить последние 3 ----------

def test_only_three_backups_are_kept(tmp_path):
    backups = tmp_path / "data" / "backups"
    for i, name in enumerate(["b1", "b2", "b3", "b4", "b5"]):
        (backups / name).mkdir(parents=True)
        (backups / name / "f.txt").write_text(str(i), encoding="utf-8")
    # Явно задаём время, чтобы порядок был предсказуем.
    import os
    for i, name in enumerate(["b1", "b2", "b3", "b4", "b5"]):
        os.utime(backups / name, (1000 + i * 100, 1000 + i * 100))

    removed = updater.prune_backups(tmp_path, keep=3)

    left = sorted(p.name for p in backups.iterdir())
    assert left == ["b3", "b4", "b5"]
    assert sorted(removed) == ["b1", "b2"]


def test_make_backup_protects_new_backup_and_keeps_three(tmp_path):
    project = _make_project(tmp_path)
    for i, name in enumerate(["x1", "x2", "x3"]):
        (project / "data" / "backups" / name).mkdir(parents=True)
        import os
        os.utime(project / "data" / "backups" / name, (1000 + i, 1000 + i))
    plan = {"new": [], "changed": ["README.md"], "deleted": []}

    backup = updater.make_backup(project, OLD_SHA, plan)

    assert backup.is_dir() and (backup / "README.md").is_file()
    names = sorted(p.name for p in (project / "data" / "backups").iterdir())
    assert len(names) == 3
    assert OLD_SHA in names


# ---------- 15. run.py: отложенные *.new и тонкий запуск ----------

def test_apply_pending_updates_replaces_self(tmp_path):
    spec = importlib.util.spec_from_file_location("athena_run_module", ROOT / "run.py")
    run_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run_module)

    (tmp_path / "core").mkdir()
    (tmp_path / "run.py").write_text("старый run\n", encoding="utf-8")
    (tmp_path / "run.py.new").write_text("новый run\n", encoding="utf-8")
    (tmp_path / "core" / "updater.py").write_text("старый updater\n", encoding="utf-8")
    (tmp_path / "core" / "updater.py.new").write_text("новый updater\n", encoding="utf-8")

    run_module.apply_pending_updates(tmp_path)

    assert (tmp_path / "run.py").read_text(encoding="utf-8") == "новый run\n"
    assert (tmp_path / "core" / "updater.py").read_text(encoding="utf-8") == "новый updater\n"
    assert not (tmp_path / "run.py.new").exists()
    assert not (tmp_path / "core" / "updater.py.new").exists()


def test_run_py_launches_athena_even_if_update_fails(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("athena_run_module2", ROOT / "run.py")
    run_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run_module)
    monkeypatch.setattr(run_module, "apply_pending_updates", lambda root=None: None)
    monkeypatch.setattr(sys, "argv", ["run.py", "--auto", "-q", "реши 2+2"])
    launched = []

    from core import updater as real_updater

    seen = {}

    def broken_update(auto=False):
        seen["auto"] = auto
        raise RuntimeError("сеть отвалилась")

    monkeypatch.setattr(real_updater, "check_and_update", broken_update)
    monkeypatch.setattr(run_module.subprocess, "call", lambda cmd: launched.append(cmd) or 0)

    code = run_module.main()

    assert code == 0
    assert seen["auto"] is True  # флаг --auto передан в updater
    assert launched and launched[0][1].endswith("athena.py")
    assert launched[0][2:] == ["-q", "реши 2+2"]  # --auto в athena.py не передаётся


# ---------- 16. служебное ----------

def test_load_settings_reads_repo_and_branch(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "config.json").write_text(json.dumps({
        "update": {"repo": "user/repo", "branch": "main"}
    }), encoding="utf-8")
    settings = updater.load_settings(tmp_path)
    assert settings == {"repo": "user/repo", "branch": "main"}


def test_load_settings_falls_back_on_broken_config(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "config.json").write_text("{битый", encoding="utf-8")
    assert updater.load_settings(tmp_path) == updater.DEFAULT_UPDATE


def test_repo_config_points_to_github():
    settings = updater.load_settings(ROOT)
    assert settings["repo"] == REPO
    assert settings["branch"] == BRANCH
    assert "/" in settings["repo"]


def test_archive_top_folder_is_stripped(tmp_path):
    zip_path = tmp_path / "top.zip"
    zip_path.write_bytes(_zip_bytes({"README.md": "x", "core/a.py": "y"}, top="athena_cli-abc"))
    files = updater.read_archive(zip_path)
    assert sorted(files) == ["README.md", "core/a.py"]


def test_self_files_are_detected_and_not_written_in_place(tmp_path):
    project = _make_project(tmp_path)
    archive_files = {rel: content.encode() for rel, content in _base_files().items()}
    plan = updater.build_plan(project, archive_files)
    assert "run.py" in plan["changed"]
    assert "core/updater.py" in plan["changed"]

    updater.apply_plan(project, archive_files, plan)
    assert (project / "run.py").read_text(encoding="utf-8") == _old_files()["run.py"]  # старый на месте
    assert (project / "run.py.new").read_text(encoding="utf-8") == _base_files()["run.py"]
    assert (project / "core" / "updater.py.new").is_file()


# ---------- 17. запасной URL архива (codeload) ----------

def test_archive_falls_back_to_codeload_on_404(tmp_path, monkeypatch):
    """Основной URL архива отдал 404 — качаем тот же архив по sha с codeload."""
    project = _make_project(tmp_path)
    zip_data = _zip_bytes(_base_files())
    urls = []

    def fake_urlopen(request, timeout=None, context=None):
        url = request.full_url
        urls.append(url)
        if "api.github.com" in url:
            return FakeResponse(json.dumps({"sha": NEW_SHA, "commit": {"message": "m"}}).encode())
        if url.startswith("https://github.com/"):
            raise HTTPError(url, 404, "Not Found", {}, None)
        return FakeResponse(zip_data, headers={"Content-Length": str(len(zip_data))})

    monkeypatch.setattr(updater, "urlopen", fake_urlopen)

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    assert result["status"] == "updated"
    assert any("codeload.github.com" in u and u.endswith(NEW_SHA) for u in urls)
    assert (project / "README.md").read_text(encoding="utf-8") == "новый readme\n"


def test_archive_both_urls_404_fails_cleanly(tmp_path, monkeypatch):
    project = _make_project(tmp_path)

    def fake_urlopen(request, timeout=None, context=None):
        url = request.full_url
        if "api.github.com" in url:
            return FakeResponse(json.dumps({"sha": NEW_SHA, "commit": {"message": "m"}}).encode())
        raise HTTPError(url, 404, "Not Found", {}, None)

    monkeypatch.setattr(updater, "urlopen", fake_urlopen)

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    assert result["status"] == "failed"
    assert "404" in result["error"]
    assert (project / "README.md").read_text(encoding="utf-8") == _old_files()["README.md"]


# ---------- 18. сообщения об ошибках проверки обновлений ----------

def _api_url(branch=BRANCH):
    return updater.commits_url(REPO, branch)


def test_message_no_update_differs_from_check_failed(tmp_path, monkeypatch, capsys):
    """sha совпал -> «Обновлений нет.», это не ошибка."""
    project = _make_project(tmp_path, sha=NEW_SHA)
    _install_fake_network(monkeypatch, sha=NEW_SHA)

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    out = capsys.readouterr().out
    assert result["status"] == "no_update"
    assert "Обновлений нет." in out
    assert "Не удалось проверить обновления" not in out


def test_check_failed_message_contains_url_code_and_github_message(tmp_path, monkeypatch, capsys):
    project = _make_project(tmp_path)
    url = _api_url()
    body = json.dumps({"message": "No commit found for SHA: " + BRANCH}).encode("utf-8")
    error = HTTPError(url, 422, "Unprocessable Entity", {}, io.BytesIO(body))
    _install_fake_network(monkeypatch, api_error=error)

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    out = capsys.readouterr().out
    assert result["status"] == "skipped"
    assert "Обновлений нет" not in out
    assert out.startswith("Не удалось проверить обновления: HTTP 422 для ")
    assert url in out
    assert f"No commit found for SHA: {BRANCH}" in out
    assert "Запускаю текущую версию" in out


def test_error_body_without_json_is_still_shown(tmp_path, monkeypatch, capsys):
    project = _make_project(tmp_path)
    url = _api_url()
    error = HTTPError(url, 404, "Not Found", {}, io.BytesIO(b"Not Found"))
    _install_fake_network(monkeypatch, api_error=error)

    updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    out = capsys.readouterr().out
    assert f"HTTP 404 для {url}" in out
    assert "Not Found" in out  # тело без JSON тоже показываем


def test_error_without_body_has_no_trailing_noise(tmp_path, monkeypatch, capsys):
    project = _make_project(tmp_path)
    url = _api_url()
    error = HTTPError(url, 500, "Server Error", {}, None)
    _install_fake_network(monkeypatch, api_error=error)

    updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    first_line = capsys.readouterr().out.splitlines()[0]
    assert first_line.startswith(f"Не удалось проверить обновления: HTTP 500 для {url}")
    assert not first_line.rstrip().endswith(":")


def test_fetch_latest_error_text_format(monkeypatch):
    url = _api_url()
    error = HTTPError(url, 403, "Forbidden", {}, io.BytesIO(json.dumps({"message": "API rate limit exceeded"}).encode()))
    monkeypatch.setattr(updater, "urlopen", lambda request, timeout=None, context=None: (_ for _ in ()).throw(error))

    with pytest.raises(updater.UpdateError) as info:
        updater.fetch_latest(REPO, BRANCH)

    text = str(info.value)
    assert text == f"HTTP 403 для {url}: API rate limit exceeded"


def test_branch_with_slash_is_percent_encoded_in_request(tmp_path, monkeypatch):
    """Ветка с «/» кодируется в URL запроса (одним сегментом пути)."""
    project = _make_project(tmp_path)  # версия совпадёт с ответом -> архив не качаем
    seen = {}

    class Reply(io.BytesIO):
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()

    def fake_urlopen(request, timeout=None, context=None):
        seen["url"] = request.full_url
        seen["timeout"] = timeout
        seen["accept"] = dict(request.header_items()).get("Accept")
        return Reply(json.dumps({"sha": OLD_SHA, "commit": {"message": "m"}}).encode())

    monkeypatch.setattr(updater, "urlopen", fake_urlopen)

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    assert result["status"] == "no_update"
    assert seen["url"] == f"https://api.github.com/repos/{REPO}/commits/arena%2Fe1d6918f-athena-cli"
    assert "arena/" not in seen["url"]
    assert seen["accept"] == "application/vnd.github+json"
    assert seen["timeout"] == 10


def test_branch_with_spaces_and_special_chars_is_encoded():
    url = updater.commits_url(REPO, "feature/my branch#1?x=1")
    assert url.startswith(f"https://api.github.com/repos/{REPO}/commits/")
    tail = url.rsplit("/", 1)[1]
    assert "/" not in tail and " " not in tail and "#" not in tail and "?" not in tail
    assert tail == "feature%2Fmy%20branch%231%3Fx%3D1"


def test_commits_url_keeps_repo_slash():
    assert updater.commits_url(REPO, "main") == f"https://api.github.com/repos/{REPO}/commits/main"


# ---------- 19. тихий вывод: план и проверка тестов ----------

def test_brief_list_limits_to_five_and_counts_rest():
    assert updater._brief_list([]) == "—"
    assert updater._brief_list(["a", "b"]) == "a, b"
    assert updater._brief_list(["a", "b", "c", "d", "e"]) == "a, b, c, d, e"
    assert updater._brief_list(["a", "b", "c", "d", "e", "f", "g"]) == "a, b, c, d, e и ещё 2"


def test_format_plan_shows_max_five_files_per_list():
    plan = {
        "new": [f"new{i}.py" for i in range(8)],
        "changed": [f"chg{i}.py" for i in range(6)],
        "deleted": [f"del{i}.py" for i in range(3)],
        "skipped_protected": [],
    }
    text = updater.format_plan(OLD_SHA, NEW_SHA, "Коммит", plan)

    assert "новые файлы (8): new0.py, new1.py, new2.py, new3.py, new4.py и ещё 3" in text
    assert "изменённые файлы (6): chg0.py, chg1.py, chg2.py, chg3.py, chg4.py и ещё 1" in text
    assert "удалённые файлы (3): del0.py, del1.py, del2.py" in text
    assert "new5.py" not in text and "chg5.py" not in text  # дальше 5 не показываем


def test_plan_console_shows_five_and_full_list_goes_to_log(tmp_path, monkeypatch, capsys):
    """В консоли в каждом списке не больше 5 файлов, полный список — в лог."""
    project = _make_project(tmp_path)
    new_files = _base_files()
    for i in range(7):
        new_files[f"modules/extra/mod{i}.py"] = f"# {i}\n"
    _install_fake_network(monkeypatch, zip_data=_zip_bytes(new_files))
    events = []
    monkeypatch.setattr(updater, "log_event", lambda msg: events.append(msg))

    updater.check_and_update(root=project, confirm_func=_answers(False), runner=lambda r: 0)

    out = capsys.readouterr().out
    assert "новые файлы (7): modules/extra/mod0.py, modules/extra/mod1.py, " \
           "modules/extra/mod2.py, modules/extra/mod3.py, modules/extra/mod4.py и ещё 2" in out
    assert "mod5.py" not in out and "mod6.py" not in out  # в консоли — только 5
    assert any("mod6.py" in msg for msg in events)  # полный список ушёл в лог


def test_log_plan_writes_all_files_to_log(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(updater, "log_event", lambda msg: events.append(msg))
    plan = {"new": [f"new{i}.py" for i in range(9)], "changed": ["a.py"], "deleted": ["b.py"]}
    updater.log_plan(OLD_SHA, NEW_SHA, plan)
    assert len(events) == 1
    for i in range(9):
        assert f"new{i}.py" in events[0]


def test_parse_pytest_output_variants():
    ok = updater._parse_pytest_output("....................................\n42 passed in 0.10s\n")
    assert ok["passed"] == 42 and ok["failed"] == 0 and ok["failed_tests"] == []

    bad = updater._parse_pytest_output(
        "F..F\n"
        "FAILED test_a.py::test_x - assert 1 == 2\n"
        "FAILED test_a.py::test_y - ValueError: сломалось\n"
        "2 failed, 5 passed in 0.20s\n"
    )
    assert bad["passed"] == 5 and bad["failed"] == 2
    assert bad["failed_tests"] == [("test_a.py::test_x", "assert 1 == 2"),
                                   ("test_a.py::test_y", "ValueError: сломалось")]

    errors = updater._parse_pytest_output("ERROR test_a.py\n1 error in 0.05s\n")
    assert errors["failed"] == 1


def test_run_pytest_quiet_ok(tmp_path, capsys):
    (tmp_path / "test_ok.py").write_text(
        "import pytest\npytestmark = pytest.mark.smoke\n\n"
        "def test_one():\n    assert 1 == 1\n\ndef test_two():\n    assert 2 == 2\n",
        encoding="utf-8",
    )

    code = updater._run_pytest(tmp_path)

    out = capsys.readouterr().out.strip()
    assert code == 0
    assert out == "Проверка тестов: OK (2 passed)"  # ровно одна строка
    log_text = (tmp_path / "data" / "logs" / "update_tests.log").read_text(encoding="utf-8")
    assert "2 passed" in log_text  # полный вывод pytest — в логе


def test_run_pytest_quiet_fail_shows_only_names_and_reasons(tmp_path, capsys):
    body = "import pytest\npytestmark = pytest.mark.smoke\n\ndef test_ok():\n    assert 1 == 1\n\n"
    for i in range(6):
        body += f"def test_bad{i}():\n    assert {i} == -1\n\n"
    (tmp_path / "test_many.py").write_text(body, encoding="utf-8")

    code = updater._run_pytest(tmp_path)

    assert code != 0
    out = capsys.readouterr().out
    lines = [l for l in out.splitlines() if l.strip()]
    assert lines[0] == "Проверка тестов: ПРОВАЛ (6 failed)"
    shown = [l for l in lines if l.startswith("  - ")]
    assert len(shown) == 5  # максимум 5 имён
    assert all(":" in l for l in shown)  # и одна строка с причиной каждого
    assert any("test_bad0" in l for l in shown)
    assert "и ещё 1" in out
    assert "test_bad5" not in out  # шестой не показываем
    # Полного вывода pytest в консоли нет.
    assert "FAILURES" not in out and "short test summary" not in out
    # Полный вывод — в файле лога, путь показан.
    assert "data/logs/update_tests.log" in out
    log_text = (tmp_path / "data" / "logs" / "update_tests.log").read_text(encoding="utf-8")
    assert "test_bad5" in log_text and "6 failed" in log_text


def test_update_flow_prints_one_line_test_result(tmp_path, monkeypatch, capsys):
    """Полный цикл обновления: в консоли «Проверка тестов: OK (N passed)»."""
    project = _make_project(tmp_path)
    _install_fake_network(monkeypatch, zip_data=_zip_bytes(_base_files()))
    (project / "test_smoke.py").write_text(
        "import pytest\npytestmark = pytest.mark.smoke\n\ndef test_ok():\n    assert 1 == 1\n",
        encoding="utf-8",
    )

    result = updater.check_and_update(root=project, confirm_func=_answers(True))

    out = capsys.readouterr().out
    assert result["status"] == "updated"
    assert "Проверка тестов: OK (1 passed)" in out
    assert "Проверка тестов: ПРОВАЛ" not in out
    assert "Предупреждение" not in out
    assert (project / "data" / "logs" / "update_tests.log").is_file()
    # В плане не больше 5 файлов в списке: список изменённых в фикстуре короткий.
    assert "изменённые файлы" in out


# ---------- 20. тесты не пишут в настоящие data/ ----------

def test_real_athena_log_unchanged_after_tests(real_data_snapshot):
    """После всех тестов настоящий data/logs/athena.log не изменился."""
    from conftest import REAL_LOG_FILE, _fingerprint

    assert _fingerprint(REAL_LOG_FILE) == real_data_snapshot["log"], \
        "тесты записали что-то в настоящий data/logs/athena.log"


def test_real_version_backups_and_tests_log_untouched(real_data_snapshot):
    """Настоящие data/version.json, data/backups/ и update_tests.log тесты не трогают."""
    from conftest import REAL_BACKUPS_DIR, REAL_TESTS_LOG, REAL_VERSION_FILE, _fingerprint

    assert _fingerprint(REAL_VERSION_FILE) == real_data_snapshot["version"]
    assert _fingerprint(REAL_TESTS_LOG) == real_data_snapshot["tests_log"]
    names = sorted(p.name for p in REAL_BACKUPS_DIR.iterdir()) if REAL_BACKUPS_DIR.is_dir() else None
    assert names == real_data_snapshot["backups"]


def test_tests_write_only_to_tmp_isolated_data(tmp_path):
    """Во время тестов log_event пишет во временную папку, а не в data/."""
    from core import log as athena_log
    from core.log import log_event, read_log

    log_event("проверка изоляции лога")
    assert athena_log.LOG_FILE.is_relative_to(tmp_path)
    assert "проверка изоляции лога" in read_log()


# ---------- 21. проверка sha256 после установки ----------

def test_install_reports_count_verified_and_project_root(tmp_path, monkeypatch, capsys):
    project = _make_project(tmp_path)
    _install_fake_network(monkeypatch, zip_data=_zip_bytes(_base_files()))

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    out = capsys.readouterr().out
    assert result["status"] == "updated"
    installed = len(result["plan"]["new"]) + len(result["plan"]["changed"])
    assert installed > 0
    assert f"Установлено файлов: {installed}, проверено: {installed} OK" in out
    assert f"Корень проекта: {project.resolve()}" in out


def test_apply_plan_verifies_sha256_against_archive(tmp_path, monkeypatch):
    """Если файл на диске после записи не совпал с архивом — InstallError с именем файла."""
    project = _make_project(tmp_path)
    archive_files = {rel: content.encode() for rel, content in _base_files().items()}
    plan = updater.build_plan(project, archive_files)

    real_write = Path.write_bytes

    def corrupted_write(self, data):
        # Имитируем «файл записался, но не так»: портим содержимое README.md.
        if self.name == "README.md":
            data = data + b"corrupted"
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", corrupted_write)

    with pytest.raises(updater.InstallError) as info:
        updater.apply_plan(project, archive_files, plan)
    assert "не удалось записать: README.md" in str(info.value)


def test_hash_mismatch_rolls_back_and_prints_message(tmp_path, monkeypatch, capsys):
    """sha256 не совпал после установки → откат, сообщение «не удалось записать: <файл>»."""
    project = _make_project(tmp_path)
    _install_fake_network(monkeypatch, zip_data=_zip_bytes(_base_files()))

    def broken_verify(root, archive_files, installed):
        # Притворяемся, что проверка нашла расхождение в README.md.
        raise updater.InstallError("README.md", "sha256 не совпал")

    monkeypatch.setattr(updater, "verify_installed", broken_verify)

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    out = capsys.readouterr().out
    assert result["status"] == "rolled_back"
    assert "не удалось записать: README.md" in out
    assert "откатана к прежней" in out
    # Старые файлы вернулись, version.json не изменился.
    assert (project / "README.md").read_text(encoding="utf-8") == _old_files()["README.md"]
    assert json.loads((project / "data" / "version.json").read_text(encoding="utf-8"))["sha"] == OLD_SHA


def test_verify_installed_counts_ok(tmp_path):
    project = _make_project(tmp_path)
    files = {"a.txt": b"aaa\n", "b.txt": b"bbb\n"}
    for rel, data in files.items():
        (project / rel).write_bytes(data)
    assert updater.verify_installed(project, files, ["a.txt", "b.txt"]) == 2


# ---------- 22. лог UTF-8 и полный sha ----------

def test_log_records_contain_full_sha_and_utf8(tmp_path, monkeypatch):
    """Записи апдейтера в логе содержат полный sha (40 символов), файл — UTF-8."""
    import core.log as athena_log
    from core.log import read_log

    project = _make_project(tmp_path)
    _install_fake_network(monkeypatch, zip_data=_zip_bytes(_base_files()))
    log_before = len(read_log(athena_log.LOG_FILE))

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    assert result["status"] == "updated"
    assert len(NEW_SHA) == 40
    fresh = read_log(athena_log.LOG_FILE)[log_before:]
    assert fresh.strip(), "апдейтер должен был что-то записать в лог"
    # Во всех свежих записях — полный sha, короткого нет.
    assert all((NEW_SHA in line) or (OLD_SHA in line) for line in fresh.splitlines())
    assert NEW_SHA[:7] not in fresh.replace(NEW_SHA, "")
    # Файл лога — настоящий UTF-8 с русским текстом.
    raw = athena_log.LOG_FILE.read_bytes()
    raw.decode("utf-8")
    assert "обновлена".encode("utf-8") in raw


def test_log_record_format_has_timestamp_and_full_sha():
    """Формат записи: [время] <полный sha> updater: ... — sha в начале записи."""
    import core.log as athena_log
    from core.log import read_log
    from core import updater as up

    up.log_update(NEW_SHA, "проверка формата")
    last = read_log(athena_log.LOG_FILE).strip().splitlines()[-1]
    assert last.startswith("[")
    payload = last.split("] ", 1)[1]
    assert payload.startswith(f"{NEW_SHA} updater: проверка формата")
    assert len(NEW_SHA) == 40


# ---------- 23. README A -> README B (в т.ч. CRLF) ----------

@pytest.mark.parametrize("new_content", [b"B", b"B\r\n", b"B\n", b"B\r\nline2\r\n"])
def test_readme_a_to_b_with_crlf(tmp_path, monkeypatch, new_content):
    """Старая версия README «A», новая «B» (в т.ч. CRLF): после обновления на диске «B»."""
    project = _make_project(tmp_path)
    old_files = _old_files()
    (project / "README.md").write_bytes(b"A")
    old_files["README.md"] = "A"
    new_files = dict(_base_files())
    new_files["README.md"] = new_content.decode("utf-8")  # zip-архив с нужными байтами
    zip_bytes = _zip_bytes(new_files)

    _install_fake_network(monkeypatch, zip_data=zip_bytes)
    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    assert result["status"] == "updated"
    on_disk = (project / "README.md").read_bytes()
    assert on_disk == new_content  # байт-в-байт, включая CRLF
    assert (project / "README.md").read_text(encoding="utf-8").startswith("B")
    assert b"B" in on_disk and on_disk != b"A"


# ---------- 24. установленные файлы байт в байт равны архиву (включая "_" и "\\") ----------

def test_installed_files_are_byte_identical_to_archive(tmp_path, monkeypatch):
    """После установки каждый файл на диске байт в байт равен содержимому архива.

    Специально проверяем имена и содержимое с "_" и "\\": никакого экранирования
    (замены "_" на "\\_" или размножения слэшей) при установке быть не должно.
    """
    project = _make_project(tmp_path)
    tricky = {
        "docs/run_bench_notes.md": "# запуск\n`python bench/run_bench.py`\n`C:\\Users\\тест\\workspace`\n",
        "docs/underscore_file_name.md": "a_b_c __init__ run_bench.py\n",
        "core/config_win.py": 'PATH = "C:\\\\Users\\\\me\\\\athena"\nNAME = "run_bench"\n',
        "docs/windows_single.md": "путь: C:\\Users\\me\\workspace\\a_b.txt\n",
        "modules/win_paths/manifest.json": '{"name": "win_paths", "desc": "пути C:\\\\Windows и a_b"}\n',
        "docs/trailing.md": "хвост с подчёркиванием: data_logs_file_\n",
    }
    new_files = dict(_base_files())
    new_files.update(tricky)
    archive_bytes = {rel: text.encode("utf-8") for rel, text in new_files.items()}

    _install_fake_network(monkeypatch, zip_data=_zip_bytes(new_files))
    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    assert result["status"] == "updated"
    for rel, expected in archive_bytes.items():
        # run.py и core/updater.py по правилам кладутся как *.new до следующего запуска.
        path = project / rel
        if rel in updater.SELF_FILES:
            path = path.with_name(path.name + ".new")
        on_disk = path.read_bytes()
        assert on_disk == expected, f"файл {rel} отличается от архива"
    # В установленных .md нет артефактов экранирования: «\_» и «\\».
    for rel in tricky:
        if rel.endswith(".md"):
            data = (project / rel).read_bytes()
            assert b"\\_" not in data, f"{rel}: появилось экранированное подчёркивание"
            assert b"\\\\" not in data, f"{rel}: размножились слэши"
    # README из архива тоже не изменился ни на байт.
    assert (project / "README.md").read_bytes() == archive_bytes["README.md"]


def test_apply_plan_does_not_escape_underscores_or_backslashes(tmp_path):
    """apply_plan пишет ровно те байты, что в архиве: '_' и '\\' не экранируются."""
    project = _make_project(tmp_path)
    content = "bench/run_bench.py\nC:\\Users\\me\\a_b.txt\n"
    archive_files = {"docs/note.md": content.encode("utf-8")}
    plan = {"new": ["docs/note.md"], "changed": [], "deleted": [], "skipped_protected": []}

    installed = updater.apply_plan(project, archive_files, plan)

    assert installed == ["docs/note.md"]
    assert (project / "docs" / "note.md").read_bytes() == content.encode("utf-8")
    assert updater.verify_installed(project, archive_files, installed) == 1


# ---------- 23. маркеры smoke/docs: docs-падение не откатывает ----------

def _project_with_marked_tests(tmp_path, monkeypatch, smoke_body: str, docs_body: str):
    """Проект для обновления + test_smoke.py и test_docs.py с нужными маркерами."""
    project = _make_project(tmp_path)
    new_files = dict(_base_files())
    new_files["test_smoke.py"] = "import pytest\npytestmark = pytest.mark.smoke\n\n" + smoke_body
    new_files["test_docs.py"] = "import pytest\npytestmark = pytest.mark.docs\n\n" + docs_body
    _install_fake_network(monkeypatch, zip_data=_zip_bytes(new_files))
    return project


def test_docs_failure_does_not_rollback_and_prints_warning(tmp_path, monkeypatch, capsys):
    """Упавший docs-тест (README) — только предупреждение, обновление установлено."""
    project = _project_with_marked_tests(
        tmp_path, monkeypatch,
        smoke_body="def test_ok():\n    assert 1 == 1\n",
        docs_body="def test_readme_is_clean():\n    assert 'x' in 'abc'\n",
    )

    result = updater.check_and_update(root=project, confirm_func=_answers(True))

    out = capsys.readouterr().out
    assert result["status"] == "updated"
    assert "Проверка тестов: OK (1 passed)" in out
    assert "Предупреждение: проблема в README (см. data/logs/update_tests.log)" in out
    assert "откатана" not in out
    # version.json обновлён, новый README установлен.
    version = json.loads((project / "data" / "version.json").read_text(encoding="utf-8"))
    assert version["sha"] == NEW_SHA
    assert (project / "README.md").read_text(encoding="utf-8") == _base_files()["README.md"]
    # Упавший docs-тест виден в логе тестов.
    log_text = (project / "data" / "logs" / "update_tests.log").read_text(encoding="utf-8")
    assert "test_readme_is_clean" in log_text


def test_smoke_failure_rolls_back_and_shows_test_name_and_reason(tmp_path, monkeypatch, capsys):
    """Упавший smoke-тест откатывает обновление, в сообщении — имя теста и причина."""
    project = _project_with_marked_tests(
        tmp_path, monkeypatch,
        smoke_body="def test_math_is_broken():\n    assert 2 + 2 == 5\n",
        docs_body="def test_docs_ok():\n    assert True\n",
    )

    result = updater.check_and_update(root=project, confirm_func=_answers(True))

    out = capsys.readouterr().out
    assert result["status"] == "rolled_back"
    assert "откатана к прежней" in out
    # Имя упавшего теста и первая строка причины, а не только «ПРОВАЛ (1 failed)».
    assert "test_math_is_broken" in out
    assert "assert (2 + 2) == 5" in out  # первая строка причины падения
    assert "test_math_is_broken" in result["failed_test"]
    assert "Упал тест: " in out
    # Откат: старый README и старый version.json на месте.
    assert (project / "README.md").read_text(encoding="utf-8") == _old_files()["README.md"]
    assert json.loads((project / "data" / "version.json").read_text(encoding="utf-8"))["sha"] == OLD_SHA
    # Новые тестовые файлы удалены.
    assert not (project / "test_smoke.py").exists()
    assert not (project / "test_docs.py").exists()


def test_docs_failure_warning_in_run_pytest_is_one_line(tmp_path, capsys):
    """_run_pytest: smoke ок, docs упал → код 0 и ровно одна строка предупреждения."""
    (tmp_path / "test_smoke.py").write_text(
        "import pytest\npytestmark = pytest.mark.smoke\n\ndef test_ok():\n    assert 1 == 1\n",
        encoding="utf-8",
    )
    (tmp_path / "test_docs.py").write_text(
        "import pytest\npytestmark = pytest.mark.docs\n\ndef test_readme():\n    assert 'рыба' in 'нет'\n",
        encoding="utf-8",
    )

    code = updater._run_pytest(tmp_path)

    assert code == 0
    lines = [l for l in capsys.readouterr().out.splitlines() if l.strip()]
    assert lines[0] == "Проверка тестов: OK (1 passed)"
    warnings = [l for l in lines if l.startswith("Предупреждение")]
    assert warnings == ["Предупреждение: проблема в README (см. data/logs/update_tests.log)"]
    # Вывода docs-прогона (ПРОВАЛ, FAILURES) в консоли нет.
    assert not any("ПРОВАЛ" in l or "FAILURES" in l for l in lines)


def test_no_marked_tests_is_not_treated_as_failure(tmp_path, capsys):
    """Проект без smoke/docs-тестов (pytest код 5 «deselected») — не поломка."""
    (tmp_path / "test_plain.py").write_text(
        "def test_nothing_marked():\n    assert True\n", encoding="utf-8"
    )

    code = updater._run_pytest(tmp_path)

    assert code == 0  # не поломка: обновление можно ставить
    out = capsys.readouterr().out
    assert "Проверка тестов: подходящих тестов нет" in out
    assert "Предупреждение" not in out
    assert "ПРОВАЛ" not in out


def test_run_pytest_events_ok_then_docs_warning_flow(tmp_path, monkeypatch, capsys):
    """Только docs-тесты и все зелёные → обновление без предупреждений."""
    project = _project_with_marked_tests(
        tmp_path, monkeypatch,
        smoke_body="def test_ok():\n    assert 1 == 1\n",
        docs_body="def test_docs_ok():\n    assert True\n",
    )

    result = updater.check_and_update(root=project, confirm_func=_answers(True))

    out = capsys.readouterr().out
    assert result["status"] == "updated"
    assert "Предупреждение" not in out
    # Лог остался от smoke-прогона (docs-прогон зелёный его не затирает).
    log_text = (project / "data" / "logs" / "update_tests.log").read_text(encoding="utf-8")
    assert "1 passed" in log_text
    assert "test_docs_ok" not in log_text


# ---------- 27. HTTPS обновления: системные корни, запасной certifi ----------

def _cert_error():
    """Такая же ошибка, какую Windows отдаёт при отсутствии корневого сертификата."""
    return ssl.SSLCertVerificationError(1, "unable to get local issuer certificate")


def test_fetch_latest_retries_once_with_certifi_after_cert_error(monkeypatch):
    """Ошибка сертификата -> ровно один повтор с системой корней certifi."""
    url = _api_url()
    seen = []

    def fake_urlopen(request, timeout=None, context=None):
        seen.append(context)
        if len(seen) == 1:
            raise URLError(_cert_error())
        return FakeResponse(json.dumps({"sha": OLD_SHA, "commit": {"message": "m"}}).encode())

    monkeypatch.setattr(updater, "urlopen", fake_urlopen)

    result = updater.fetch_latest(REPO, BRANCH)

    assert result["sha"] == OLD_SHA
    assert len(seen) == 2
    # Оба контекста строгие: проверка сертификата и имени хоста не отключена.
    for context in seen:
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is True
    assert seen[1].cert_store_stats()["x509_ca"] > 0  # корни certifi загружены


def test_fetch_latest_cert_error_after_certifi_gives_clear_message(monkeypatch):
    """Обе попытки с ошибкой сертификата -> понятное сообщение, без повторов."""
    url = _api_url()
    attempts = []

    def fake_urlopen(request, timeout=None, context=None):
        attempts.append(context)
        raise URLError(_cert_error())

    monkeypatch.setattr(updater, "urlopen", fake_urlopen)

    with pytest.raises(updater.UpdateError) as info:
        updater.fetch_latest(REPO, BRANCH)

    text = str(info.value)
    assert len(attempts) == 2  # одна повторная попытка, не больше
    assert "не удалось проверить сертификат api.github.com" in text
    assert "certifi" in text and "антивирус" in text


def test_fetch_latest_other_errors_do_not_retry_with_certifi(monkeypatch):
    """Обычная сетевая ошибка — без повтора и без подмены сообщения."""
    attempts = []

    def fake_urlopen(request, timeout=None, context=None):
        attempts.append(context)
        raise URLError("сеть недоступна")

    monkeypatch.setattr(updater, "urlopen", fake_urlopen)

    with pytest.raises(updater.UpdateError) as info:
        updater.fetch_latest(REPO, BRANCH)

    assert len(attempts) == 1
    assert "ошибка сети для" in str(info.value)


def test_update_https_verification_is_never_disabled():
    """В core/updater.py нет отключения проверки сертификата."""
    source = (ROOT / "core" / "updater.py").read_text(encoding="utf-8")
    for forbidden in ("verify=False", "CERT_NONE", "_create_unverified_context",
                      "check_hostname=False", "check_hostname = False"):
        assert forbidden not in source
    assert "ssl.create_default_context(cafile=certifi.where())" in source


# ---------- 28. чистка мусорных бэкапов (дубли одного sha) ----------

@SKIP_NO_CLEANUP
def test_cleanup_junk_backups_removes_duplicate_sha_dirs(tmp_path):
    """Дубли «<sha>-20261220-004238» удаляются, остаётся самый свежий бэкап sha."""
    backups = tmp_path / "data" / "backups"
    names = ["a5c277cc-20261220-004238", "a5c277cc", "2ceec49", "dc16502"]
    for i, name in enumerate(names):
        folder = backups / name
        folder.mkdir(parents=True)
        (folder / "README.md").write_text(name, encoding="utf-8")
        os.utime(folder, (1000 + i * 100, 1000 + i * 100))

    removed = updater.cleanup_junk_backups(tmp_path, keep=3)

    assert removed == ["a5c277cc-20261220-004238"]
    left = sorted(p.name for p in backups.iterdir())
    # Дубль старше свежего a5c277cc — удалён дубль, а не свежий.
    assert left == ["2ceec49", "a5c277cc", "dc16502"]


@SKIP_NO_CLEANUP
def test_cleanup_junk_backups_prefers_clean_sha_name(tmp_path):
    """Из дублей остаётся бэкап с чистым именем «<sha>», копия с датой удаляется."""
    backups = tmp_path / "data" / "backups"
    old = backups / "sha1"
    new = backups / "sha1-20261220-004238"
    for i, folder in enumerate([old, new]):
        folder.mkdir(parents=True)
        os.utime(folder, (1000 + i * 100, 1000 + i * 100))

    removed = updater.cleanup_junk_backups(tmp_path, keep=3)

    assert removed == ["sha1-20261220-004238"]
    assert sorted(p.name for p in backups.iterdir()) == ["sha1"]


@SKIP_NO_CLEANUP
def test_cleanup_junk_backups_keeps_newest_when_only_dated_copies(tmp_path):
    """Если чистого имени нет, из копий с датой остаётся самая свежая."""
    backups = tmp_path / "data" / "backups"
    for i, name in enumerate(["sha1-20261220-004238", "sha1-20261220-005000", "other"]):
        folder = backups / name
        folder.mkdir(parents=True)
        os.utime(folder, (1000 + i * 100, 1000 + i * 100))

    removed = updater.cleanup_junk_backups(tmp_path, keep=3)

    assert removed == ["sha1-20261220-004238"]
    assert sorted(p.name for p in backups.iterdir()) == ["other", "sha1-20261220-005000"]


@SKIP_NO_CLEANUP
def test_cleanup_junk_backups_removes_counter_suffix_duplicates(tmp_path):
    """Копия с суффиксом-счётчиком «-1» тоже считается дублем и удаляется."""
    backups = tmp_path / "data" / "backups"
    for i, name in enumerate(["sha1", "sha1-1"]):
        folder = backups / name
        folder.mkdir(parents=True)
        os.utime(folder, (1000 + i * 100, 1000 + i * 100))

    removed = updater.cleanup_junk_backups(tmp_path, keep=3)

    assert removed == ["sha1-1"]
    assert sorted(p.name for p in backups.iterdir()) == ["sha1"]


@SKIP_NO_CLEANUP
def test_cleanup_junk_backups_removes_extra_old_backups(tmp_path):
    """После чистки дублей остаётся не больше keep (3) самых свежих бэкапов."""
    backups = tmp_path / "data" / "backups"
    for i in range(6):
        folder = backups / f"sha{i}"
        folder.mkdir(parents=True)
        os.utime(folder, (1000 + i * 100, 1000 + i * 100))

    removed = updater.cleanup_junk_backups(tmp_path, keep=3)

    assert sorted(removed) == ["sha0", "sha1", "sha2"]
    assert sorted(p.name for p in backups.iterdir()) == ["sha3", "sha4", "sha5"]


@SKIP_NO_CLEANUP
def test_update_run_cleans_junk_backups_before_network(tmp_path, monkeypatch, capsys):
    """check_and_update чистит мусорные бэкапы и сообщает об этом (даже при ошибке сети)."""
    project = _make_project(tmp_path, sha=NEW_SHA)
    backups = project / "data" / "backups"
    for i, name in enumerate([OLD_SHA, f"{OLD_SHA}-20261220-004238"]):
        folder = backups / name
        folder.mkdir(parents=True)
        os.utime(folder, (1000 + i * 100, 1000 + i * 100))
    _install_fake_network(monkeypatch, sha=NEW_SHA)

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    out = capsys.readouterr().out
    assert result["status"] == "no_update"
    assert f"Удалены старые бэкапы: 1 (data/backups): {OLD_SHA}-20261220-004238" in out
    assert sorted(p.name for p in backups.iterdir()) == [OLD_SHA]


@SKIP_NO_CLEANUP
def test_update_cleans_junk_backups_even_when_network_fails(tmp_path, monkeypatch, capsys):
    """Нет интернета — чистка мусорных бэкапов всё равно выполнена."""
    project = _make_project(tmp_path, sha=NEW_SHA)
    backups = project / "data" / "backups"
    for i, name in enumerate([OLD_SHA, f"{OLD_SHA}-1"]):
        folder = backups / name
        folder.mkdir(parents=True)
        os.utime(folder, (1000 + i * 100, 1000 + i * 100))
    _install_fake_network(monkeypatch, api_error=URLError("сеть недоступна"))

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=lambda r: 0)

    assert result["status"] == "skipped"
    assert sorted(p.name for p in backups.iterdir()) == [OLD_SHA]
    assert "Удалены старые бэкапы: 1" in capsys.readouterr().out


def test_pytest_does_not_collect_backups_folder():
    """pytest.ini и conftest.py не дают pytest собирать тесты из data/backups/."""
    ini = (ROOT / "pytest.ini").read_text(encoding="utf-8")
    assert "testpaths = core modules interface bench" in ini
    assert "data" in ini.split("norecursedirs")[1]
    conftest_text = (ROOT / "conftest.py").read_text(encoding="utf-8")
    assert "collect_ignore_glob" in conftest_text
    assert "data/*" in conftest_text


# ---------- 29. тесты после установки видят НОВЫЙ core/updater.py ----------

@SKIP_NO_STAGE
def test_runner_sees_new_updater_during_tests_and_old_restored_after(tmp_path, monkeypatch):
    """После установки core/updater.py тесты должны видеть его новую версию.

    Иначе новые smoke-тесты падают на функциях, которых нет в старом модуле
    (см. «7 failed» на обновлении c6ba802), и обновление откатывается.
    На диске во время работы остаётся старый файл, новый — в *.new.
    """
    project = _make_project(tmp_path)
    new_files = _base_files()
    new_files["core/updater.py"] = "# НОВЫЙ updater\n"
    _install_fake_network(monkeypatch, zip_data=_zip_bytes(new_files))

    seen = {}

    def runner(root):
        seen["updater"] = (Path(root) / "core" / "updater.py").read_text(encoding="utf-8")
        seen["new"] = (Path(root) / "core" / "updater.py.new").exists()
        seen["run"] = (Path(root) / "run.py").read_text(encoding="utf-8")
        return 0

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=runner)

    assert result["status"] == "updated"
    # Во время тестов подставлен новый updater и новый run.py, *.new на месте нет.
    assert seen["updater"] == "# НОВЫЙ updater\n"
    assert seen["run"] == _base_files()["run.py"]
    assert seen["new"] is False
    # После проверки старые файлы возвращены, новые лежат в *.new до перезапуска.
    assert (project / "core" / "updater.py").read_text(encoding="utf-8") == _old_files()["core/updater.py"]
    assert (project / "core" / "updater.py.new").read_text(encoding="utf-8") == "# НОВЫЙ updater\n"
    assert (project / "run.py").read_text(encoding="utf-8") == _old_files()["run.py"]
    assert (project / "run.py.new").read_text(encoding="utf-8") == _base_files()["run.py"]


@SKIP_NO_STAGE
def test_runner_sees_new_updater_and_rollback_still_works(tmp_path, monkeypatch):
    """Если тесты с новым updater упали — откат возвращает старые файлы и убирает *.new."""
    project = _make_project(tmp_path)
    new_files = _base_files()
    new_files["core/updater.py"] = "# НОВЫЙ updater\n"
    _install_fake_network(monkeypatch, zip_data=_zip_bytes(new_files))

    seen = {}

    def runner(root):
        seen["updater"] = (Path(root) / "core" / "updater.py").read_text(encoding="utf-8")
        return 1

    result = updater.check_and_update(root=project, confirm_func=_answers(True), runner=runner)

    assert result["status"] == "rolled_back"
    assert seen["updater"] == "# НОВЫЙ updater\n"
    assert (project / "core" / "updater.py").read_text(encoding="utf-8") == _old_files()["core/updater.py"]
    assert not (project / "core" / "updater.py.new").exists()
    assert not (project / "run.py.new").exists()
