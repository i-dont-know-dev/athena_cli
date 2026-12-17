"""Безопасность Athena: песочница workspace/ и подтверждение опасных действий.

safe_path(path) — единственный способ получить путь к файлу: любой выход
за пределы workspace/ (../, абсолютные пути, диски C:\, UNC, симлинки наружу)
блокируется исключением SandboxError.
confirm(действие) — спрашивает у человека y/n в консоли.
"""

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Тесты и бенчмарк могут подменить WORKSPACE на временную папку.
WORKSPACE = ROOT / "workspace"

# Диск C:\..., UNC \\server\share и //server/share.
DRIVE = re.compile(r"^[A-Za-z]:")
UNC = re.compile(r"^(\\\\|//)")
# На Windows абсолютный путь с диском может лежать и внутри workspace/,
# поэтому там решает resolve() + проверка границ, а не шаблон.
IS_WINDOWS = os.name == "nt"

YES = ("y", "yes", "д", "да")


class SandboxError(ValueError):
    """Попытка выйти за пределы workspace/."""


def workspace_root() -> Path:
    """Абсолютный путь к корню песочницы (создаёт папку при необходимости)."""
    root = Path(WORKSPACE).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _inside(path: Path, root: Path) -> bool:
    """True, если путь лежит внутри root (или равен ему)."""
    return path == root or path.is_relative_to(root)


def _check_prefix(text: str, raw: str) -> None:
    """Ранняя проверка опасных шаблонов пути (до resolve).

    UNC-пути запрещены всегда. Шаблон диска (C:\...) отсекается только на
    не-Windows: там «C:\Windows» — просто хитрое имя файла. На Windows это
    настоящий абсолютный путь, и его судьбу решает resolve() + проверка
    границ workspace (C:\Windows -> SandboxError, C:\...\workspace\a.txt -> ок).
    """
    if UNC.match(text):
        raise SandboxError(f"сетевые пути запрещены: {raw}")
    if DRIVE.match(text) and not IS_WINDOWS:
        raise SandboxError(f"пути с диском запрещены: {raw}")


def _is_windows_abs(text: str) -> bool:
    """На Windows путь вида C:\... или C:/... — абсолютный (его проверяет resolve)."""
    return IS_WINDOWS and bool(DRIVE.match(text))


def safe_path(path, workspace=None) -> Path:
    """Превращает путь в абсолютный внутри workspace/ и проверяет границы.

    Относительный путь считается от workspace/. Абсолютный путь разрешён,
    только если после разрешения симлинков он остаётся внутри workspace/.
    Всё остальное — SandboxError.
    """
    raw = "" if path is None else str(path)
    text = raw.strip()

    if "\x00" in text:
        raise SandboxError("путь содержит недопустимый символ")
    _check_prefix(text, raw)

    root = Path(workspace).resolve() if workspace is not None else workspace_root()
    normalized = text.replace("\\", "/")  # Windows-разделители понимаем одинаково

    if normalized.startswith("/") or _is_windows_abs(text):
        # Абсолютный путь — можно, только если он уже внутри workspace/.
        # На Windows Path("C:/...") разбирается как путь с диском, а resolve()
        # раскрывает ".." и симлинки.
        candidate = Path(text) if _is_windows_abs(text) else Path(normalized)
        resolved = candidate.resolve()
        if not _inside(resolved, root):
            raise SandboxError(f"путь вне workspace запрещён: {raw}")
        return resolved

    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    # "workspace/a.txt" — путь написан от корня проекта, убираем лишний префикс.
    if parts and parts[0] == "workspace":
        parts = parts[1:]
    candidate = root / "/".join(parts)
    # Проверяем весь хвост, а не только итог: "workspace/../data/config.json"
    # отсекается сразу, а не после схлопывания "..".
    probe = root
    for part in parts:
        probe = (probe / part).resolve()  # resolve() раскрывает ".." и симлинки
        if not _inside(probe, root):
            raise SandboxError(f"путь вне workspace запрещён: {raw}")
    resolved = candidate.resolve()
    if not _inside(resolved, root):
        raise SandboxError(f"путь вне workspace запрещён: {raw}")
    return resolved


def confirm(action: str, ask=None) -> bool:
    """Спрашивает подтверждение y/n в консоли. Без ответа (EOF) — отказ."""
    ask = ask or input
    try:
        answer = ask(f"Подтвердить действие «{action}»? (y/n): ")
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().lower() in YES
