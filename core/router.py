"""Роутер: вызывает модуль по имени и ловит любые его исключения."""

from core.log import log_event
from core.protocol import error, normalize


class Router:
    """Единая точка вызова модулей."""

    def __init__(self, registry):
        self.registry = registry

    def call(self, module_name: str, input_text: str) -> dict:
        """Вызывает модуль и всегда возвращает ответ по протоколу."""
        entry = self.registry.get(module_name)
        if entry is None:
            return error(f"модуль '{module_name}' не найден")
        try:
            response = entry["run"](input_text)
        except Exception as exc:  # noqa: BLE001 — падение модуля не роняет Athena
            log_event(f"ошибка модуля {module_name} на входе {input_text!r}: {exc!r}")
            return error(f"ошибка модуля {module_name}: {exc}")
        return normalize(response)
