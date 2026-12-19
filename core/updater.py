"""Автообновление Athena из GitHub. Только стандартная библиотека.

Порядок работы check_and_update():
  1) узнать sha ветки через GitHub API и сравнить с data/version.json;
  2) скачать архив по sha (лимит 50 МБ) во временную папку;
  3) показать план (sha, коммит, новые/изменённые/удалённые файлы), спросить confirm();
  4) сделать бэкап кода в data/backups/<старый_sha>/;
  5) установить файлы; run.py и core/updater.py кладутся как *.new на следующий запуск;
  6) если менялся requirements.txt — предложить pip install -r requirements.txt;
  7) прогнать быстрые тесты python -m pytest -m smoke: упало -> откат из бэкапа,
     version.json не трогаем; docs-тесты (README и т.п.) идут отдельно — их падение
     только предупреждение, без отката;
  8) прошло -> обновить data/version.json.

Защищённые пути (PROTECTED) не перезаписываются и не удаляются никогда.
Любая сетевая ошибка не роняет Athena: пишем в лог и запускаем как есть.
"""

import hashlib
import json
import os
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from core import safety
from core.log import log_event as _log_event

try:  # запасной набор корневых сертификатов (нужен на Windows)
    import certifi
except ImportError:  # без certifi работаем только с системным набором
    certifi = None

log_event = _log_event  # тесты могут подменить updater.log_event

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
VERSION_FILE = DATA_DIR / "version.json"
BACKUPS_DIR = DATA_DIR / "backups"
TESTS_LOG_FILE = DATA_DIR / "logs" / "update_tests.log"

TIMEOUT = 10
MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
KEEP_BACKUPS = 3
# Сколько файлов показывать в каждом списке плана (полный список — в лог).
PLAN_MAX_ITEMS = 5
# Сколько упавших тестов показывать в консоли (остальные — в лог).
MAX_SHOWN_FAILURES = 5
TESTS_LOG = Path("data") / "logs" / "update_tests.log"  # путь относительно корня проекта
NO_TESTS_CODE = 5  # pytest: ни один тест не выбран (например, нет smoke-тестов)
# Последний итог _run_pytest: {"smoke": (код, итог), "docs": (код, итог)}.
# Нужен, чтобы показать упавший тест и причину в сообщении об откате.
LAST_TESTS = {}

DEFAULT_UPDATE = {
    "repo": "i-dont-know-dev/athena_cli",
    "branch": "arena/e1d6918f-athena-cli",
}

# Эти папки никогда не перезаписываются и не удаляются обновлением.
PROTECTED = ("data", "workspace", ".venv", ".git")
# В models/ защищено всё, чего нет в новом архиве (свои модели пользователя).
MODELS_DIR = "models"
# run.py и core/updater.py не заменяем во время работы: кладём рядом как *.new.
SELF_FILES = ("run.py", "core/updater.py")

# Файлы кода проекта, которые вообще рассматриваются как «файлы версии».
ROOT_FILES = ("athena.py", "run.py", "README.md", "requirements.txt", ".gitignore")
SKIP_DIR_NAMES = {"__pycache__", ".pytest_cache"}
SKIP_SUFFIXES = (".pyc", ".pyo", ".new")

DRIVE = re.compile(r"^[A-Za-z]:")


class UpdateError(Exception):
    """Ошибка обновления: печатаем, пишем в лог, запускаем Athena как есть."""


def _short(sha) -> str:
    """Короткий sha — только для плана в консоли."""
    return str(sha)[:7] if sha and sha != "unknown" else "неизвестна"


def _full(sha) -> str:
    """Полный sha — для лога и сообщений об установке."""
    return str(sha) if sha else "unknown"


def log_update(sha, message: str) -> None:
    """Запись апдейтера в лог начинается с полного sha: «<sha> updater: ...»."""
    log_event(f"{_full(sha)} updater: {message}")


def _mb(limit: int) -> str:
    return f"{limit / (1024 * 1024):g}"


# ---------- настройки и version.json ----------

def load_settings(root=ROOT) -> dict:
    """Читает repo и branch из data/config.json (секция update)."""
    settings = dict(DEFAULT_UPDATE)
    try:
        data = json.loads((Path(root) / "data" / "config.json").read_text(encoding="utf-8"))
        section = data.get("update") if isinstance(data, dict) else None
        if isinstance(section, dict):
            if section.get("repo"):
                settings["repo"] = str(section["repo"])
            if section.get("branch"):
                settings["branch"] = str(section["branch"])
    except (OSError, ValueError):
        pass
    return settings


def read_version(root=ROOT):
    """Читает data/version.json. Возвращает (версия или None, текст ошибки или None)."""
    path = _version_path(root)
    if not path.exists():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not str(data.get("sha") or "").strip():
            raise ValueError("нет поля sha")
        return {"sha": str(data["sha"]), "updated_at": str(data.get("updated_at", ""))}, None
    except (OSError, ValueError) as exc:
        return None, f"data/version.json повреждён ({exc})"


def write_version(root, sha) -> None:
    """Записывает data/version.json с новым sha и временем обновления."""
    path = _version_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"sha": str(sha), "updated_at": datetime.now().isoformat(timespec="seconds")}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ---------- сеть ----------

def _strict_context():
    """Основной контекст: системный набор корневых сертификатов (строгий)."""
    return ssl.create_default_context()


def _certifi_context():
    """Запасной контекст: корневые сертификаты из certifi (часто нужен на Windows)."""
    if certifi is None:
        raise UpdateError("certifi не установлен: pip install -r requirements.txt")
    return ssl.create_default_context(cafile=certifi.where())


def _is_cert_error(exc: BaseException) -> bool:
    """True для ошибки проверки сертификата (urllib заворачивает её в URLError)."""
    if isinstance(exc, ssl.SSLCertVerificationError):
        return True
    return isinstance(exc, URLError) and isinstance(exc.reason, ssl.SSLCertVerificationError)


def _cert_error_message(url: str) -> str:
    """Понятное сообщение, если не подошли ни системные корни, ни certifi."""
    host = urlsplit(url).hostname or url
    return (f"не удалось проверить сертификат {host}: не подошли ни системные корневые "
            "сертификаты, ни набор certifi. Возможные причины: антивирус или прокси "
            "проверяет HTTPS и подменяет сертификат, в системе нет нужного корневого "
            "сертификата, неверные дата/время на компьютере")


def _open_url(request, timeout=TIMEOUT):
    """urlopen с HTTPS: системные корни, затем ровно один повтор с certifi.

    Проверка сертификата и имени хоста не отключается: оба контекста строгие
    (CERT_REQUIRED, check_hostname). Для http запрос идёт как раньше.
    """
    url = request.full_url
    if urlsplit(url).scheme.lower() != "https":
        return urlopen(request, timeout=timeout)
    try:
        return urlopen(request, timeout=timeout, context=_strict_context())
    except Exception as exc:  # noqa: BLE001 — разбираем только ошибку сертификата
        if not _is_cert_error(exc):
            raise
    # Одна повторная попытка с корнями certifi.
    try:
        return urlopen(request, timeout=timeout, context=_certifi_context())
    except Exception as exc:  # noqa: BLE001
        if _is_cert_error(exc):
            raise UpdateError(_cert_error_message(url)) from exc
        raise


def commits_url(repo: str, branch: str) -> str:
    """URL проверки версии. Имя ветки кодируется целиком: «/» -> %2F, пробелы и т.п."""
    return f"https://api.github.com/repos/{repo}/commits/{quote(str(branch), safe='')}"


def _error_body(exc: HTTPError) -> str:
    """Текст ответа GitHub (поле message из JSON, иначе сырой текст)."""
    try:
        raw = exc.read()
    except Exception:  # noqa: BLE001 — тела может не быть
        return ""
    if not raw:
        return ""
    text = raw.decode("utf-8", errors="replace").strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict) and data.get("message"):
            return str(data["message"]).strip()
    except ValueError:
        pass
    return " ".join(text.split())[:200]


def _http_error_text(exc: HTTPError, url: str) -> str:
    """«HTTP 404 для <url>: сообщение GitHub» — код, полный URL и ответ GitHub."""
    body = _error_body(exc)
    text = f"HTTP {exc.code} для {url}"
    return f"{text}: {body}" if body else text


def fetch_latest(repo: str, branch: str) -> dict:
    """GET .../commits/{branch}: возвращает {'sha', 'message'} или бросает UpdateError.

    В тексте ошибки всегда есть полный URL запроса, код ответа и сообщение GitHub.
    """
    url = commits_url(repo, branch)
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "athena-updater",
    })
    try:
        with _open_url(request, timeout=TIMEOUT) as response:
            raw = response.read()
    except HTTPError as exc:
        raise UpdateError(_http_error_text(exc, url)) from exc
    except UpdateError:
        raise
    except (URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise UpdateError(f"ошибка сети для {url}: {reason}") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
        sha = str(data["sha"])
        message = str(((data.get("commit") or {}).get("message")) or "")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise UpdateError(f"GitHub вернул непонятный ответ для {url}") from exc
    return {"sha": sha, "message": message}


def _content_length(response):
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    value = headers.get("Content-Length")
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def archive_urls(repo: str, sha: str) -> list:
    """URL архива по sha: основной и запасной (codeload — тот же архив)."""
    return [
        f"https://github.com/{repo}/archive/{sha}.zip",
        f"https://codeload.github.com/{repo}/zip/{sha}",
    ]


def download_archive(repo: str, sha: str, dest_dir, max_bytes=MAX_ARCHIVE_BYTES) -> Path:
    """Скачивает архив по sha с лимитом размера; при 404 пробует запасной URL."""
    target = Path(dest_dir) / f"{sha}.zip"
    too_big = UpdateError(f"архив больше лимита {_mb(max_bytes)} МБ")
    last_error = None
    for url in archive_urls(repo, sha):
        request = Request(url, headers={"User-Agent": "athena-updater"})
        try:
            with _open_url(request, timeout=TIMEOUT) as response:
                length = _content_length(response)
                if length is not None and length > max_bytes:
                    raise too_big
                total = 0
                with target.open("wb") as fh:
                    while True:
                        chunk = response.read(64 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes:
                            raise too_big
                        fh.write(chunk)
            return target
        except HTTPError as exc:
            # 404 на основном URL (например, приватный репозиторий) — пробуем запасной.
            last_error = UpdateError(f"не удалось скачать архив: {_http_error_text(exc, url)}")
            if exc.code == 404:
                continue
            raise last_error from exc
        except UpdateError as exc:
            raise UpdateError(f"не удалось скачать архив: {exc}") from exc
        except (URLError, TimeoutError) as exc:
            reason = getattr(exc, "reason", None) or exc
            raise UpdateError(f"не удалось скачать архив: ошибка сети для {url}: {reason}") from exc
        except OSError as exc:
            raise UpdateError(f"не удалось сохранить архив: {exc}") from exc
    raise last_error or UpdateError("не удалось скачать архив")


# ---------- архив и план ----------

def _member_parts(raw_name: str) -> list:
    """Разбирает имя файла из zip; любой выход за корень проекта — UpdateError."""
    name = raw_name.replace("\\", "/")
    if "\x00" in name:
        raise UpdateError(f"недопустимый путь в архиве: {raw_name!r}")
    if name.startswith("/") or DRIVE.match(name):
        raise UpdateError(f"путь в архиве выходит за корень проекта: {raw_name!r}")
    parts = [part for part in name.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise UpdateError(f"путь в архиве выходит за корень проекта: {raw_name!r}")
    return parts


def read_archive(zip_path, max_bytes=MAX_ARCHIVE_BYTES) -> dict:
    """Читает zip в память: {путь в проекте: bytes}. Защита от zip-slip."""
    try:
        archive = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise UpdateError(f"архив повреждён: {exc}") from exc

    files = {}
    total = 0
    with archive:
        parsed = []
        for info in archive.infolist():
            parts = _member_parts(info.filename)
            if parts:
                parsed.append((info, parts))

        # GitHub кладёт всё в одну верхнюю папку вида repo-sha/ — убираем её.
        first_parts = {parts[0] for _, parts in parsed}
        files_only = [parts for info, parts in parsed if not info.is_dir()]
        strip_top = len(first_parts) == 1 and bool(files_only) and all(len(p) > 1 for p in files_only)

        for info, parts in parsed:
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                continue  # симлинки из архива не распаковываем
            rel_parts = parts[1:] if strip_top else parts
            if not rel_parts:
                continue
            rel = "/".join(rel_parts)
            total += info.file_size
            if total > max_bytes:
                raise UpdateError(f"архив больше лимита {_mb(max_bytes)} МБ")
            try:
                files[rel] = archive.read(info)
            except Exception as exc:  # noqa: BLE001 — битые данные в zip
                raise UpdateError(f"архив повреждён: {exc}") from exc
    return files


def list_project_files(root=ROOT) -> dict:
    """Файлы кода проекта на диске: {относительный путь: Path}."""
    root = Path(root)
    files = {}
    for name in ROOT_FILES:
        path = root / name
        if path.is_file():
            files[name] = path
    for top in sorted(root.iterdir()):
        if not top.is_dir() or top.name in PROTECTED or top.name in SKIP_DIR_NAMES:
            continue
        if top.name.startswith("."):
            continue
        for path in sorted(top.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            if any(part in SKIP_DIR_NAMES for part in rel.parts):
                continue
            if path.name.endswith(SKIP_SUFFIXES):
                continue
            files[rel.as_posix()] = path
    return files


def build_plan(root: Path, archive_files: dict) -> dict:
    """Сравнивает архив с диском: новые, изменённые, удалённые файлы."""
    root = Path(root)
    plan = {"new": [], "changed": [], "deleted": [], "skipped_protected": []}
    for rel in sorted(archive_files):
        if _is_protected(rel):
            plan["skipped_protected"].append(rel)
            continue
        path = root / rel
        if not path.is_file():
            plan["new"].append(rel)
            continue
        try:
            same = path.read_bytes() == archive_files[rel]
        except OSError:
            same = False
        if not same:
            plan["changed"].append(rel)

    for rel in sorted(list_project_files(root)):
        if rel in archive_files or _is_protected(rel):
            continue
        # Свои модели пользователя (которых нет в новом архиве) не удаляем.
        if rel.split("/", 1)[0] == MODELS_DIR:
            continue
        plan["deleted"].append(rel)
    return plan


def _is_protected(rel: str) -> bool:
    parts = Path(rel).parts
    return not parts or parts[0] in PROTECTED


def _brief_list(items: list, max_items: int = PLAN_MAX_ITEMS) -> str:
    """Первые max_items имён, дальше «и ещё N» (полный список пишется в лог)."""
    if not items:
        return "—"
    shown = ", ".join(items[:max_items])
    rest = len(items) - max_items
    return f"{shown} и ещё {rest}" if rest > 0 else shown


def format_plan(old_sha, new_sha, message: str, plan: dict) -> str:
    """Текст для показа человеку перед установкой обновления (кратко)."""
    first_line = (message or "").strip().splitlines()[0] if (message or "").strip() else "(без сообщения)"
    lines = [
        "Доступно обновление Athena:",
        f"  старая версия: {_short(old_sha)}",
        f"  новая версия:  {_short(new_sha)}",
        f"  коммит: {first_line}",
    ]
    for title, key in (("новые", "new"), ("изменённые", "changed"), ("удалённые", "deleted")):
        items = plan.get(key, [])
        lines.append(f"  {title} файлы ({len(items)}): {_brief_list(items)}")
    self_changed = [rel for rel in plan.get("new", []) + plan.get("changed", []) if rel in SELF_FILES]
    if self_changed:
        lines.append("  run.py / core/updater.py будут применены при следующем запуске (*.new).")
    return "\n".join(lines)


def log_plan(old_sha, new_sha, plan: dict) -> None:
    """Полные списки файлов плана — в лог (в консоли показываем только первые 5)."""
    log_update(
        new_sha,
        f"план {_full(old_sha)} -> {_full(new_sha)}: "
        f"новые ({len(plan.get('new', []))}): {', '.join(plan.get('new', [])) or '—'}; "
        f"изменённые ({len(plan.get('changed', []))}): {', '.join(plan.get('changed', [])) or '—'}; "
        f"удалённые ({len(plan.get('deleted', []))}): {', '.join(plan.get('deleted', [])) or '—'}"
    )


# ---------- бэкап, установка, откат ----------

def _unique_dir(path: Path) -> Path:
    if not path.exists():
        return path
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = path.with_name(f"{path.name}-{stamp}")
    counter = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.name}-{stamp}-{counter}")
        counter += 1
    return candidate


def backups_root_for(root) -> Path:
    """Папка бэкапов: для корня проекта — BACKUPS_DIR (тесты могут подменить)."""
    return Path(BACKUPS_DIR) if Path(root) == ROOT else Path(root) / "data" / "backups"


def prune_backups(root, keep=KEEP_BACKUPS, protect=None) -> list:
    """Оставляет последние keep бэкапов в data/backups/, старые удаляет."""
    backups_root = backups_root_for(root)
    if not backups_root.is_dir():
        return []
    dirs = [p for p in backups_root.iterdir() if p.is_dir()]
    dirs.sort(key=lambda p: (p.stat().st_mtime_ns, p.name))
    removed = []
    while len(dirs) > keep:
        victim = None
        for candidate in dirs:
            if protect is None or candidate != Path(protect):
                victim = candidate
                break
        if victim is None:
            break
        dirs.remove(victim)
        shutil.rmtree(victim, ignore_errors=True)
        removed.append(victim.name)
    return removed


# Повторный бэкап того же sha получает суффикс «-20261220-004238» (или «-1»).
DUP_SUFFIX = re.compile(r"(?:-\d{8}-\d{6}(?:-\d+)?|-\d+)$")


def _backup_base(name: str) -> str:
    """Имя бэкапа без суффикса времени: «<sha>-20261220-004238» -> «<sha>»."""
    return DUP_SUFFIX.sub("", name)


def cleanup_junk_backups(root, keep=KEEP_BACKUPS) -> list:
    """Убирает мусор из data/backups/: дубли бэкапов одного sha и лишние старые.

    Дубли («<sha>-20261220-004238») появляются, когда бэкап того же sha
    делается повторно: внутри лежат копии test_*.py, и pytest падал на них
    с «import file mismatch». Оставляем бэкап с чистым именем «<sha>»
    (или самый свежий, если чистого нет) и не больше keep штук всего.
    Возвращает список удалённых папок.
    """
    backups_root = backups_root_for(root)
    if not backups_root.is_dir():
        return []
    dirs = [p for p in backups_root.iterdir() if p.is_dir()]
    dirs.sort(key=lambda p: (p.stat().st_mtime_ns, p.name))
    # Если есть бэкап с чистым именем «<sha>», оставляем его, а копии с
    # суффиксом времени — мусор. Если чистого нет — остаётся самый свежий.
    keep_by_base = {}
    for folder in dirs:
        base = _backup_base(folder.name)
        if folder.name == base:
            keep_by_base[base] = folder
    for folder in reversed(dirs):
        keep_by_base.setdefault(_backup_base(folder.name), folder)
    removed = []
    for folder in dirs:
        if folder != keep_by_base[_backup_base(folder.name)]:
            shutil.rmtree(folder, ignore_errors=True)
            removed.append(folder.name)
    removed += prune_backups(root, keep=keep)
    return removed


def make_backup(root, old_sha, plan: dict) -> Path:
    """Копирует изменяемые и удаляемые файлы в data/backups/<старый_sha>/."""
    root = Path(root)
    name = str(old_sha) if old_sha and old_sha != "unknown" else "unknown"
    backup_dir = _unique_dir(backups_root_for(root) / name)
    backup_dir.mkdir(parents=True, exist_ok=True)
    for rel in list(plan.get("changed", [])) + list(plan.get("deleted", [])):
        source = root / rel
        if source.is_file():
            target = backup_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    prune_backups(root, protect=backup_dir)
    return backup_dir


def _remove_empty_parents(folder: Path, root: Path) -> None:
    """Убирает опустевшие папки после удаления файлов (не выше корня)."""
    folder = folder.resolve()
    root = root.resolve()
    while folder != root and folder.is_relative_to(root) and folder.parent != folder:
        try:
            folder.rmdir()
        except OSError:
            break
        folder = folder.parent


def _version_path(root) -> Path:
    """Путь к version.json: для корня проекта — VERSION_FILE (тесты могут подменить)."""
    return Path(VERSION_FILE) if Path(root) == ROOT else Path(root) / "data" / "version.json"


def _tests_log_path(root) -> Path:
    """Путь к логу тестов: для корня проекта — TESTS_LOG_FILE (тесты могут подменить)."""
    return Path(TESTS_LOG_FILE) if Path(root) == ROOT else Path(root) / TESTS_LOG


class InstallError(Exception):
    """Файл не удалось записать или он не совпал с архивом после записи."""

    def __init__(self, rel: str, reason: str = "", message: str = ""):
        self.rel = rel
        super().__init__(message or f"не удалось записать: {rel}" + (f" ({reason})" if reason else ""))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def apply_plan(root, archive_files: dict, plan: dict) -> list:
    """Копирует новые/изменённые файлы, удаляет лишние и сверяет sha256 на диске.

    Возвращает список установленных файлов. Не совпало — InstallError.
    """
    root = Path(root)
    written = []
    for rel in plan.get("new", []) + plan.get("changed", []):
        target = root / rel
        if rel in SELF_FILES:
            # Работающие run.py и core/updater.py не трогаем: кладём *.new.
            target = target.with_name(target.name + ".new")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive_files[rel])
            on_disk = hashlib.sha256(target.read_bytes()).hexdigest()
        except OSError as exc:
            raise InstallError(rel, str(exc), message=f"не удалось записать: {rel} ({exc})") from exc
        # Сверяем то, что реально лежит на диске, с тем, что было в архиве.
        if on_disk != _sha256(archive_files[rel]):
            raise InstallError(rel, "sha256 не совпал",
                               message=f"не удалось записать: {rel} (sha256 не совпал)")
        written.append(rel)
    for rel in plan.get("deleted", []):
        target = root / rel
        if target.is_file():
            target.unlink()
        _remove_empty_parents(target.parent, root)
    return written


def _stage_self_files_for_tests(root, plan: dict) -> dict:
    """Временно ставит новые run.py / core/updater.py на место старых.

    Нужно, чтобы тесты после установки гонялись против НОВОГО кода: сам
    апдейтер запускает их в отдельном процессе, а там импортируется файл с
    диска. Без этого новые тесты падали бы на функциях, которых нет в старом
    core/updater.py (модуль в текущем процессе остаётся старым).
    Возвращает {путь: старые байты или None} для отката.
    """
    root = Path(root)
    saved = {}
    for rel in plan.get("new", []) + plan.get("changed", []):
        if rel not in SELF_FILES:
            continue
        target = root / rel
        pending = target.with_name(target.name + ".new")
        if not pending.is_file():
            continue
        saved[rel] = target.read_bytes() if target.is_file() else None
        os.replace(pending, target)
    return saved


def _restore_self_files_after_tests(root, saved: dict) -> None:
    """Возвращает старые run.py / core/updater.py, а новые — обратно в *.new."""
    root = Path(root)
    for rel, old in saved.items():
        target = root / rel
        pending = target.with_name(target.name + ".new")
        new_bytes = target.read_bytes() if target.is_file() else None
        try:
            if old is None:
                target.unlink(missing_ok=True)
            else:
                target.write_bytes(old)
            if new_bytes is not None:
                pending.write_bytes(new_bytes)
        except OSError:
            pass


def verify_installed(root, archive_files: dict, installed: list) -> int:
    """Проверяет sha256 каждого установленного файла на диске. Возвращает число OK."""
    root = Path(root)
    for rel in installed:
        target = root / rel
        if rel in SELF_FILES:
            target = target.with_name(target.name + ".new")
        try:
            on_disk = hashlib.sha256(target.read_bytes()).hexdigest()
        except OSError as exc:
            raise InstallError(rel, str(exc)) from exc
        if on_disk != _sha256(archive_files[rel]):
            raise InstallError(rel, "sha256 не совпал",
                               message=f"не удалось записать: {rel} (sha256 не совпал после установки)")
    return len(installed)


def rollback(root, backup_dir, plan: dict) -> None:
    """Откатывает установку: убирает новые файлы, возвращает старые из бэкапа."""
    root = Path(root)
    for rel in plan.get("new", []) + plan.get("changed", []):
        if rel in SELF_FILES:
            target = root / rel
            target.with_name(target.name + ".new").unlink(missing_ok=True)
    for rel in plan.get("new", []):
        if rel in SELF_FILES:
            continue
        target = root / rel
        if target.is_file():
            target.unlink()
        _remove_empty_parents(target.parent, root)
    for rel in plan.get("changed", []) + plan.get("deleted", []):
        source = Path(backup_dir) / rel
        if source.is_file():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


# ---------- зависимости и тесты ----------

# Итоговая строка pytest: «3 failed, 2 passed in 0.01s», «42 passed in 0.1s»,
# «1 error in 0.05s», «no tests ran in 0.01s».
PYTEST_SUMMARY = re.compile(
    r"^(?:=+ )?(?:.*\b)?(\d+ (?:passed|failed|error|errors|skipped|xfailed|xpassed|deselected|warnings?)"
    r"|no tests ran)\b.* in [\d.]+s\b"
)
PYTEST_COUNT = re.compile(r"(\d+) (passed|failed|errors?)")


def _parse_pytest_output(output: str) -> dict:
    """Достаёт из вывода pytest итоги и список упавших тестов с причиной."""
    passed = failed = 0
    for line in reversed(output.splitlines()):
        stripped = line.strip()
        if not PYTEST_SUMMARY.match(stripped):
            continue
        for count, kind in PYTEST_COUNT.findall(stripped):
            if kind == "passed":
                passed += int(count)
            else:
                failed += int(count)
        break

    failed_tests = []
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped.startswith(("FAILED ", "ERROR ")):
            continue
        rest = stripped.split(" ", 1)[1]
        if " - " in rest:
            name, reason = rest.split(" - ", 1)
        else:
            name, reason = rest, ""
        failed_tests.append((name.strip(), " ".join(reason.split())))
    return {"passed": passed, "failed": failed, "failed_tests": failed_tests}


def _pytest_command(marker: str) -> list:
    """Команда pytest: тихий вывод, короткая причина падения, только свои тесты.

    Предупреждение о неизвестном маркере глушим: маркеры задаёт conftest.py проекта,
    а в старом проекте (до этого обновления) его ещё нет.
    """
    return [sys.executable, "-m", "pytest", "-q", "--tb=line",
            "--ignore=data/backups", "--ignore=.venv", "-m", marker,
            "-W", "ignore::pytest.PytestUnknownMarkWarning"]


def _run_pytest_marker(root, marker: str, quiet: bool = False,
                       save_log: bool = True) -> tuple:
    """Один прогон pytest с маркером: печатает итог, возвращает (код, итог).

    quiet=True — в консоль ничего не печатаем (docs-тесты: там своё предупреждение).
    save_log=False — не перезаписываем data/logs/update_tests.log, если docs-тесты
    прошли (или их нет): лог остаётся от smoke-прогона.
    Полный вывод pytest пишется в data/logs/update_tests.log.
    """
    root = Path(root)
    process = subprocess.run(
        # data/backups/ и .venv/ пропускаем: в бэкапах лежат копии тестов,
        # и pytest падал бы на дублирующихся модулях (import file mismatch).
        _pytest_command(marker),
        cwd=str(root), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    parts = [(process.stdout or "").strip(), (process.stderr or "").strip()]
    output = "\n".join(part for part in parts if part)

    summary = _parse_pytest_output(output)
    if process.returncode == NO_TESTS_CODE and not quiet:
        # Ни один тест не выбран маркером — это не поломка.
        print("Проверка тестов: подходящих тестов нет")
        return process.returncode, summary

    # Полный вывод pytest — в data/logs/update_tests.log (UTF-8).
    log_path = _tests_log_path(root)
    saved = True
    if save_log or process.returncode not in (0, NO_TESTS_CODE):
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(output + "\n", encoding="utf-8")
        except OSError:
            saved = False

    if quiet:
        return process.returncode, summary
    if process.returncode == 0:
        print(f"Проверка тестов: OK ({summary['passed']} passed)")
        return 0, summary

    print(f"Проверка тестов: ПРОВАЛ ({summary['failed']} failed)")
    failing = summary["failed_tests"]
    if failing:
        # Только имена упавших тестов (не больше 5) и одна строка с причиной каждого.
        for name, reason in failing[:MAX_SHOWN_FAILURES]:
            print(f"  - {name}: {reason}" if reason else f"  - {name}")
        rest = len(failing) - MAX_SHOWN_FAILURES
        if rest > 0:
            print(f"  ... и ещё {rest}")
    else:
        # pytest не дошёл до списка тестов (например, упал при запуске) — показываем хвост.
        for line in [l for l in output.splitlines() if l.strip()][-3:]:
            print(f"  {line}")
    print(f"Полный вывод: {TESTS_LOG.as_posix()}" if saved else "Не удалось записать лог тестов.")
    return process.returncode, summary


def _run_pytest(root) -> int:
    """Быстрые тесты после обновления (маркер smoke) + отдельный прогон docs.

    Возвращает код smoke-прогона: 0 — можно обновляться. Падение docs-теста
    (README и подобные) обновление не откатывает — печатается предупреждение.
    """
    LAST_TESTS.clear()
    smoke_code, smoke = _run_pytest_marker(root, "smoke")
    LAST_TESTS["smoke"] = (smoke_code, smoke)
    # Нет smoke-тестов (код 5, «deselected») — это не поломка обновления.
    if smoke_code not in (0, NO_TESTS_CODE):
        return smoke_code
    if smoke_code == NO_TESTS_CODE:
        return 0

    docs_code, docs = _run_pytest_marker(root, "docs", quiet=True, save_log=False)
    LAST_TESTS["docs"] = (docs_code, docs)
    if docs_code not in (0, NO_TESTS_CODE):
        # Падение docs-теста (README и подобные) — только предупреждение, без отката.
        print(f"Предупреждение: проблема в README (см. {TESTS_LOG.as_posix()})")
    return smoke_code


def _failure_reason() -> str:
    """Первая причина падения из последнего прогона: «<тест>: <assert ...>»."""
    for marker in ("smoke", "docs"):
        code, summary = LAST_TESTS.get(marker, (0, {}))
        if code and code != NO_TESTS_CODE and summary.get("failed_tests"):
            name, reason = summary["failed_tests"][0]
            return f"{name}: {reason}" if reason else name
    return ""


def _pip_install(root) -> int:
    """pip install -r requirements.txt текущим python (из .venv)."""
    process = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-r", "requirements.txt"],
        cwd=str(root),
    )
    return process.returncode


def _show_requirements_change(old_text: str, new_text: str) -> None:
    print("Изменился requirements.txt:")
    old_lines = (old_text or "").splitlines()
    new_lines = (new_text or "").splitlines()
    for line in new_lines:
        if line.strip() and line not in old_lines:
            print(f"  + {line}")
    for line in old_lines:
        if line.strip() and line not in new_lines:
            print(f"  - {line}")


# ---------- основной сценарий ----------

def check_and_update(root=ROOT, auto=False, max_bytes=MAX_ARCHIVE_BYTES,
                     runner=None, confirm_func=None) -> dict:
    """Проверяет обновление и при согласии устанавливает его.

    runner(root) -> код возврата тестов (по умолчанию pytest);
    confirm_func(действие) -> bool (по умолчанию core.safety.confirm()).
    Возвращает словарь со статусом: no_update / updated / declined / skipped /
    failed / rolled_back / base_recorded.
    """
    root = Path(root)
    confirm = confirm_func or safety.confirm
    runner = runner or _run_pytest
    LAST_TESTS.clear()

    # Аварийная чистка: старые бэкапы-дубли ломали pytest («import file
    # mismatch» на копиях test_*.py) и занимали место. Делаем до сети, чтобы
    # чистка прошла даже без интернета.
    removed = cleanup_junk_backups(root)
    if removed:
        print(f"Удалены старые бэкапы: {len(removed)} (data/backups): {_brief_list(removed)}")
        log_event(f"updater: удалены старые бэкапы: {', '.join(removed)}")

    settings = load_settings(root)
    repo, branch = settings["repo"], settings["branch"]

    version, version_error = read_version(root)
    if version_error:
        print(version_error)
        log_event(f"updater: {version_error}")

    try:
        latest = fetch_latest(repo, branch)
    except UpdateError as exc:
        # Ошибка проверки — это не «обновлений нет»: показываем URL, код и ответ GitHub.
        log_event(f"updater: не удалось проверить обновления: {exc}")
        print(f"Не удалось проверить обновления: {exc}. Запускаю текущую версию.")
        return {"status": "skipped", "error": str(exc)}

    new_sha = latest["sha"]

    if version is None:
        # Первый запуск: версия неизвестна. При --auto вопрос пропущен — считаем
        # ответ «да» на безопасный вариант: записать текущую версию как базовую.
        question = f"записать текущую версию как базовую (sha {_short(new_sha)})"
        if auto or confirm(question):
            write_version(root, new_sha)
            log_update(new_sha, "версия записана как базовая")
            print(f"Версия {_short(new_sha)} записана как базовая.")
            return {"status": "base_recorded", "sha": new_sha}
        old_sha = "unknown"
    else:
        old_sha = version["sha"]
        if old_sha == new_sha:
            print("Обновлений нет.")
            return {"status": "no_update", "sha": new_sha}

    with tempfile.TemporaryDirectory(prefix="athena_update_") as tmp:
        try:
            zip_path = download_archive(repo, new_sha, tmp, max_bytes=max_bytes)
            archive_files = read_archive(zip_path, max_bytes=max_bytes)
        except UpdateError as exc:
            log_update(new_sha, f"обновление отменено: {exc}")
            print(f"Обновление отменено: {exc}")
            return {"status": "failed", "error": str(exc)}

        plan = build_plan(root, archive_files)
        log_plan(old_sha, new_sha, plan)  # полный список файлов — в лог
        print(format_plan(old_sha, new_sha, latest["message"], plan))

        if not auto and not confirm(f"обновить Athena до {_short(new_sha)}"):
            print("Обновление отменено, запускаю текущую версию.")
            return {"status": "declined", "sha": new_sha}

        backup_dir = make_backup(root, old_sha, plan)
        old_requirements = ""
        req_path = root / "requirements.txt"
        if req_path.is_file():
            old_requirements = req_path.read_text(encoding="utf-8", errors="replace")

        test_code = 1
        installed = []
        staged = {}
        try:
            installed = apply_plan(root, archive_files, plan)
            # После копирования сверяем sha256 каждого установленного файла на диске.
            checked = verify_installed(root, archive_files, installed)
            print(f"Установлено файлов: {len(installed)}, проверено: {checked} OK")
            print(f"Корень проекта: {root.resolve()}")
            requirements_changed = any(
                rel == "requirements.txt" for rel in plan["new"] + plan["changed"]
            )
            if requirements_changed:
                new_requirements = archive_files.get("requirements.txt", b"").decode("utf-8", errors="replace")
                _show_requirements_change(old_requirements, new_requirements)
                if auto or confirm("установить зависимости (pip install -r requirements.txt)"):
                    code = _pip_install(root)
                    if code != 0:
                        print(f"pip install завершился с кодом {code}.")
                else:
                    print("Зависимости не устанавливались.")
            # Тесты должны видеть новый updater/run.py, а не старые файлы:
            # временно подставляем *.new на место до прогона, после — вернём.
            staged = _stage_self_files_for_tests(root, plan)
            test_code = runner(root)
        except InstallError as exc:
            # Файл не записался или sha256 не совпал — откат и понятное сообщение.
            log_update(new_sha, str(exc))
            print(str(exc))
            log_update(new_sha, "установка не удалась, выполнен откат")
            rollback(root, backup_dir, plan)
            print("Установка не удалась — версия откатана к прежней. version.json не изменён.")
            return {"status": "rolled_back", "sha": old_sha, "failed_sha": new_sha,
                    "plan": plan, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 — сбой установки тоже откатываем
            print(f"Ошибка при обновлении: {exc}")
            log_update(new_sha, f"ошибка при обновлении: {exc!r}")
            test_code = 1
        finally:
            _restore_self_files_after_tests(root, staged)

        if test_code != 0:
            rollback(root, backup_dir, plan)
            reason = _failure_reason()
            log_update(new_sha, f"тесты/установка не прошли, выполнен откат: {reason}" if reason
                       else "тесты/установка не прошли, выполнен откат")
            print("Тесты после обновления не прошли — версия откатана к прежней. version.json не изменён.")
            if reason:
                print(f"Упал тест: {reason}")
            return {"status": "rolled_back", "sha": old_sha, "failed_sha": new_sha,
                    "plan": plan, "failed_test": reason}

        write_version(root, new_sha)
        log_update(new_sha, f"Athena обновлена до {_full(new_sha)}")
        print(f"Athena обновлена до {_short(new_sha)}.")
        if any(rel in SELF_FILES for rel in plan["new"] + plan["changed"]):
            print("Новые run.py / core/updater.py вступят в силу при следующем запуске.")
        return {"status": "updated", "sha": new_sha, "plan": plan, "backup": str(backup_dir)}
