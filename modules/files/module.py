"""Модуль files: файловые операции внутри песочницы workspace/.

Вход (строка), первое слово — действие:
  "list [папка]"              — список файлов и папок
  "read <файл>"               — прочитать файл
  "write <файл> <текст>"      — создать файл; текст можно писать со следующей
                                строки: "write a.txt\\nстрока 1\\nстрока 2"
  "delete <файл>"             — удалить файл
Все пути проходят через core.safety.safe_path(). Перезапись существующего
файла и удаление выполняются только после подтверждения confirm().
"""

from pathlib import Path

from core import safety

ACTIONS = ("list", "read", "write", "delete")


def _strip_quotes(text: str) -> str:
    """Снимает внешние кавычки: "a b.txt", 'a b.txt', «a b.txt»."""
    text = text.strip()
    pairs = {'"': '"', "'": "'", "«": "»", "`": "`"}
    if len(text) >= 2 and text[0] in pairs and text[-1] == pairs[text[0]]:
        return text[1:-1]
    return text


def _split_path_and_content(tail: str):
    """Делит "путь текст" на путь и текст; путь в кавычках может содержать пробелы."""
    tail = tail.strip()
    if not tail:
        return "", ""
    if tail[0] in "\"'«`":
        close = "»" if tail[0] == "«" else tail[0]
        end = tail.find(close, 1)
        if end > 0:
            return tail[1:end], tail[end + 1:].strip()
    parts = tail.split(maxsplit=1)
    return parts[0], parts[1] if len(parts) > 1 else ""


def _rel(target: Path, root: Path) -> str:
    """Путь файла относительно workspace/ в виде a/b.txt."""
    return target.relative_to(root).as_posix() or "."


def _list(path: str) -> str:
    """Список файлов и папок в workspace/ (или в подпапке)."""
    root = safety.workspace_root()
    target = safety.safe_path(path)
    if not target.exists():
        raise ValueError(f"папка не найдена: {path}")
    if not target.is_dir():
        raise ValueError(f"это не папка: {path}")
    entries = sorted(target.iterdir(), key=lambda p: p.name)
    names = [f"{p.name}/" if p.is_dir() else p.name for p in entries]
    return ", ".join(names) if names else "пусто"


def _read(path: str) -> str:
    """Читает текстовый файл из workspace/."""
    if not path:
        raise ValueError("не указан файл")
    target = safety.safe_path(path)
    if target.is_dir():
        raise ValueError(f"это папка, а не файл: {path}")
    if not target.is_file():
        raise ValueError(f"файл не найден: {path}")
    text = target.read_text(encoding="utf-8", errors="replace").rstrip("\n")
    return text if text else "(пустой файл)"


def _write(path: str, content: str) -> str:
    """Создаёт файл; существующий перезаписывает только после confirm()."""
    if not path:
        raise ValueError("не указан файл")
    root = safety.workspace_root()
    target = safety.safe_path(path)
    if target == root:
        raise ValueError("нельзя записать в корень workspace")
    if target.is_dir():
        raise ValueError(f"это папка, а не файл: {path}")

    existed = target.exists()
    if existed:
        # Перезапись — только с разрешения человека.
        if not safety.confirm(f"перезаписать файл {_rel(target, root)}"):
            raise ValueError("отменено пользователем")

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    verb = "перезаписано" if existed else "записано"
    return f"{verb}: {_rel(target, root)}"


def _delete(path: str) -> str:
    """Удаляет файл только после confirm()."""
    if not path:
        raise ValueError("не указан файл")
    root = safety.workspace_root()
    target = safety.safe_path(path)
    if target.is_dir():
        raise ValueError(f"нельзя удалить папку: {path}")
    if not target.exists():
        raise ValueError(f"файл не найден: {path}")

    # Удаление — только с разрешения человека.
    if not safety.confirm(f"удалить файл {_rel(target, root)}"):
        raise ValueError("отменено пользователем")
    target.unlink()
    return f"удалено: {_rel(target, root)}"


def _dispatch(input_text: str) -> str:
    """Разбирает строку ввода и выполняет действие."""
    text = (input_text or "").strip()
    if not text:
        raise ValueError("пустой ввод: доступны действия list, read, write, delete")

    first_line, _, rest = text.partition("\n")
    parts = first_line.split(maxsplit=1)
    action = parts[0].lower()
    tail = parts[1].strip() if len(parts) > 1 else ""

    if action == "list":
        return _list(_strip_quotes(tail))
    if action == "read":
        return _read(_strip_quotes(tail))
    if action == "delete":
        return _delete(_strip_quotes(tail))
    if action == "write":
        path, inline = _split_path_and_content(tail)
        # Текст может быть в той же строке и/или на следующих строках.
        content = inline
        if rest.strip("\n"):
            content = f"{inline}\n{rest}" if inline else rest
        return _write(path, content)
    raise ValueError(f"неизвестное действие {action!r}: доступны {', '.join(ACTIONS)}")


def run(input_text: str) -> dict:
    """Точка входа модуля по протоколу."""
    try:
        return {"ok": True, "result": _dispatch(input_text), "error": None}
    except Exception as exc:  # noqa: BLE001 — ошибки отдаём по протоколу
        return {"ok": False, "result": None, "error": str(exc)}
