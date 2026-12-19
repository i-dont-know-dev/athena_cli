"""Общие фикстуры pytest для всего проекта Athena.

Главное: тесты НИКОГДА не пишут в настоящие data/logs/athena.log,
data/version.json, data/backups/ и data/logs/update_tests.log — все эти пути
перенаправляются во временную папку tmp_path каждого теста.
"""

import hashlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import log as athena_log  # noqa: E402
from core import memory as athena_memory  # noqa: E402
from core import updater  # noqa: E402


# Даже без pytest.ini pytest не должен собирать копии тестов из data/
# (бэкапы обновлений) и файлы пользователя из workspace/.
collect_ignore_glob = ["data/*", "workspace/*"]


def pytest_configure(config):
    """Регистрирует маркеры, чтобы pytest не ругался на неизвестные."""
    config.addinivalue_line(
        "markers", "smoke: быстрые проверки ядра (protocol, router, loader, safety, math, files)"
    )
    config.addinivalue_line("markers", "docs: проверка текстов README и других документов")

# Настоящие пути на диске: нужны тесту, который проверяет их неизменность.
REAL_LOG_FILE = ROOT / "data" / "logs" / "athena.log"
REAL_VERSION_FILE = ROOT / "data" / "version.json"
REAL_BACKUPS_DIR = ROOT / "data" / "backups"
REAL_TESTS_LOG = ROOT / "data" / "logs" / "update_tests.log"


def _fingerprint(path: Path):
    """Слепок файла: (есть ли, размер, sha256). None — файла нет."""
    if not path.exists():
        return None
    data = path.read_bytes()
    return (len(data), hashlib.sha256(data).hexdigest())


def _snapshot():
    """Слепок настоящей data/: лог, version.json, backups, update_tests.log."""
    return {
        "log": _fingerprint(REAL_LOG_FILE),
        "version": _fingerprint(REAL_VERSION_FILE),
        "backups": sorted(p.name for p in REAL_BACKUPS_DIR.iterdir()) if REAL_BACKUPS_DIR.is_dir() else None,
        "tests_log": _fingerprint(REAL_TESTS_LOG),
    }


@pytest.fixture(scope="session", autouse=True)
def real_data_snapshot():
    """Слепок настоящей data/ до прогона тестов + контроль после всех тестов."""
    before = _snapshot()
    yield before
    after = _snapshot()
    if after != before:
        pytest.fail(f"Тесты изменили настоящую data/: было {before}, стало {after}", pytrace=False)


@pytest.fixture(autouse=True)
def isolated_data(tmp_path, monkeypatch):
    """Перенаправляет все пути записи data/ во временную папку теста.

    Автоматически для каждого теста: реальные data/logs/athena.log,
    data/version.json, data/backups/ и data/logs/update_tests.log не трогаются.
    """
    data_dir = tmp_path / "isolated_data"
    logs_dir = data_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)

    version_path = data_dir / "version.json"
    backups_dir = data_dir / "backups"
    tests_log_path = logs_dir / "update_tests.log"
    memory_file = data_dir / "memory" / "history.json"

    monkeypatch.setattr(athena_log, "LOG_FILE", logs_dir / "athena.log")
    monkeypatch.setattr(athena_memory, "MEMORY_FILE", memory_file)
    monkeypatch.setattr(athena_memory, "MEMORY_DIR", memory_file.parent)
    monkeypatch.setattr(updater, "VERSION_FILE", version_path)
    monkeypatch.setattr(updater, "BACKUPS_DIR", backups_dir)
    monkeypatch.setattr(updater, "TESTS_LOG_FILE", tests_log_path)
    # Для временных проектов (root != ROOT) пути считаются от их корня как обычно,
    # а для настоящего корня проекта — перенаправляются в tmp_path.
    def _version_path(root):
        return version_path if Path(root) == updater.ROOT else Path(root) / "data" / "version.json"

    def _tests_log_path(root):
        return tests_log_path if Path(root) == updater.ROOT else Path(root) / updater.TESTS_LOG

    def _backups_root_for(root):
        return backups_dir if Path(root) == updater.ROOT else Path(root) / "data" / "backups"

    monkeypatch.setattr(updater, "_version_path", _version_path)
    monkeypatch.setattr(updater, "_tests_log_path", _tests_log_path)
    monkeypatch.setattr(updater, "backups_root_for", _backups_root_for)
    return data_dir
