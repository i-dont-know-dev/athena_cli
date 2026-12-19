"""Загрузчик моделей из models/.

Модель — папка с model.json и brain.py (функция think(state) -> action).
Сломанная модель пропускается и пишется в лог.
"""

import importlib.util
import json
from pathlib import Path

from core.log import log_event

VALID_TYPES = ("rules", "neural", "external")


class Model:
    """Загруженная модель."""

    def __init__(self, name, meta, think, folder):
        self.name = name
        self.meta = meta
        self.think = think
        self.folder = Path(folder)

    @property
    def description(self) -> str:
        return str(self.meta.get("description", ""))

    @property
    def version(self) -> str:
        return str(self.meta.get("version", ""))

    @property
    def type(self) -> str:
        return str(self.meta.get("type", "rules"))


def _import_think(brain_path: Path, unique_name: str):
    """Импортирует brain.py и возвращает функцию think."""
    spec = importlib.util.spec_from_file_location(unique_name, brain_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"не удалось загрузить {brain_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    think = getattr(module, "think", None)
    if not callable(think):
        raise AttributeError("в brain.py нет функции think(state)")
    return think


def load_model(folder: Path):
    """Загружает одну модель. Возвращает Model или None (с записью в лог)."""
    folder = Path(folder)
    meta_path = folder / "model.json"
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            raise ValueError("model.json должен быть объектом")
        entry = meta.get("entry") or "brain.py"
        brain_path = folder / entry
        if not brain_path.is_file():
            raise FileNotFoundError(f"нет файла мозга {entry}")
        think = _import_think(brain_path, f"athena_model_{folder.name}")
        name = str(meta.get("name") or folder.name)
        return Model(name, meta, think, folder)
    except Exception as exc:  # noqa: BLE001 — сломанная модель не должна ронять Athena
        log_event(f"модель {folder} пропущена: {exc!r}")
        return None


def discover_models(models_dir: Path) -> dict:
    """Сканирует models/ и возвращает {имя: Model}. Порядок — по имени папки."""
    models_dir = Path(models_dir)
    models = {}
    if not models_dir.is_dir():
        return models
    for sub in sorted(models_dir.iterdir(), key=lambda p: p.name):
        if not sub.is_dir() or sub.name.startswith(("_", ".")):
            continue
        model = load_model(sub)
        if model is not None:
            models[model.name] = model
    return models
