"""Реестр модулей и загрузка модулей из папок.

Модуль — папка с manifest.json и module.py, где есть run(input: str) -> dict.
"""

import importlib.util
import json
from pathlib import Path

from core.log import log_event


class Registry:
    """Хранит модули по имени. У каждого: функция run, манифест и источник."""

    def __init__(self):
        self._modules = {}

    def register(self, name, run, manifest=None, origin="common", path=None):
        """Регистрирует модуль. Повторная регистрация перезаписывает старый."""
        if not callable(run):
            raise TypeError(f"модуль {name}: run не функция")
        self._modules[name] = {
            "run": run,
            "manifest": manifest or {},
            "origin": origin,
            "path": str(path) if path else None,
        }

    def get(self, name):
        """Возвращает запись модуля или None."""
        return self._modules.get(name)

    def has(self, name) -> bool:
        return name in self._modules

    def names(self) -> list:
        return sorted(self._modules)

    def copy(self) -> "Registry":
        """Копия реестра: правки копии не трогают оригинал."""
        clone = Registry()
        clone._modules = dict(self._modules)
        return clone


def _load_run(module_path: Path, unique_name: str):
    """Импортирует module.py по пути и возвращает функцию run."""
    spec = importlib.util.spec_from_file_location(unique_name, module_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"не удалось загрузить {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    run = getattr(module, "run", None)
    if not callable(run):
        raise AttributeError(f"{module_path} не содержит функцию run(input)")
    return run


def load_modules(registry: Registry, folder: Path, origin="common") -> None:
    """Сканирует подпапки folder и регистрирует рабочие модули.

    Сломанный модуль пропускается и попадает в лог, Athena продолжает работу.
    """
    folder = Path(folder)
    if not folder.is_dir():
        return
    for sub in sorted(folder.iterdir(), key=lambda p: p.name):
        if not sub.is_dir() or sub.name.startswith(("_", ".")):
            continue
        manifest_path = sub / "manifest.json"
        module_path = sub / "module.py"
        if not manifest_path.exists() or not module_path.exists():
            log_event(f"модуль {sub} пропущен: нет manifest.json или module.py")
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            name = str(manifest.get("name") or sub.name)
            run = _load_run(module_path, f"athena_module_{origin}_{name}")
            registry.register(name, run, manifest, origin, sub)
        except Exception as exc:  # noqa: BLE001 — любой сбой модуля не должен ронять Athena
            log_event(f"модуль {sub} сломан и пропущен: {exc}")
