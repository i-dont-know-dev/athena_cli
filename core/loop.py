"""Агентный цикл: think -> модуль -> результат в state -> think -> ... -> final."""

from pathlib import Path

from core.loader import discover_models
from core.registry import Registry, load_modules
from core.router import Router

ROOT = Path(__file__).resolve().parent.parent
COMMON_MODULES = ROOT / "modules"
MODELS_DIR = ROOT / "models"


def build_registry(model=None) -> Registry:
    """Общие модули + модули активной модели (при конфликте имён побеждает модель)."""
    registry = Registry()
    load_modules(registry, COMMON_MODULES, origin="common")
    if model is not None:
        load_modules(registry, model.folder / "modules", origin="model")
    return registry


class Agent:
    """Связывает модель, роутер и реестр. Модель можно менять на лету."""

    def __init__(self, models_dir=MODELS_DIR, active_model="rules_v0", max_steps=10):
        self.models_dir = Path(models_dir)
        self.max_steps = max_steps
        self.models = discover_models(self.models_dir)
        self.model = None
        self.registry = Registry()
        self.router = Router(self.registry)
        self.set_model(active_model)

    def set_model(self, name: str) -> bool:
        """Переключает модель. Возвращает False, если такой модели нет."""
        model = self.models.get(name)
        if model is None:
            return False
        self.model = model
        self.registry = build_registry(model)
        self.router = Router(self.registry)
        return True

    def ask(self, user_input: str, history=None) -> dict:
        """Отвечает на запрос. Возвращает {'final', 'steps', 'trace'}."""
        history = list(history or [])
        history.append({"role": "user", "content": user_input})
        state = {
            "input": user_input,
            "history": history,
            "results": [],   # результаты вызовов модулей за этот запрос
            "step": 0,
            "model": self.model.name if self.model else None,
        }
        trace = []

        if self.model is None:
            return {
                "final": "Нет доступной модели. Проверьте папку models/ и data/logs/athena.log.",
                "steps": 0,
                "trace": trace,
            }

        for step in range(1, self.max_steps + 1):
            state["step"] = step
            action = self.model.think(state)
            if not isinstance(action, dict):
                return {"final": f"Мозг вернул некорректное действие: {action!r}",
                        "steps": step, "trace": trace}

            if "final" in action:
                return {"final": str(action["final"]), "steps": step, "trace": trace}

            if "call" in action:
                module_name = str(action["call"])
                module_input = str(action.get("input", ""))
                response = self.router.call(module_name, module_input)
                state["results"].append({
                    "module": module_name,
                    "input": module_input,
                    "response": response,
                })
                trace.append({"step": step, "call": module_name, "input": module_input})
                continue

            return {"final": f"Мозг вернул неизвестное действие: {action!r}",
                    "steps": step, "trace": trace}

        return {
            "final": f"Лимит шагов ({self.max_steps}) исчерпан: не удалось прийти к ответу.",
            "steps": self.max_steps,
            "trace": trace,
        }
