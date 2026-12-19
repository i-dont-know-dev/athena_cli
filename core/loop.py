"""Агентный цикл: think -> модуль -> результат в state -> think -> ... -> final.

Данные с пометкой untrusted=true (интернет) попадают в state только как данные:
loop передаёт их мозгу в results и в отдельном списке untrusted_data, но никогда
не исполняет как команду. Если мозг вернёт вызов модуля, текст которого взят
из untrusted-данных, loop откажет: это инъекция, а не команда человека.
"""

from pathlib import Path

from core.loader import discover_models
from core.registry import Registry, load_modules
from core.router import Router

ROOT = Path(__file__).resolve().parent.parent
COMMON_MODULES = ROOT / "modules"
MODELS_DIR = ROOT / "models"

# Чужие данные короче этого не считаем командой (иначе блокировались бы
# обычные короткие слова вроде «да»).
UNTRUSTED_MIN_LENGTH = 3


def _from_untrusted(module_input: str, untrusted_texts: list) -> bool:
    """True, если текст вызова целиком взят из untrusted-данных (инъекция)."""
    text = " ".join((module_input or "").split())
    if len(text) < UNTRUSTED_MIN_LENGTH:
        return False
    for data in untrusted_texts:
        if text in " ".join((data or "").split()):
            return True
    return False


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
            "untrusted_data": [],  # только данные из интернета, никогда не команды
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
                if _from_untrusted(module_input, state["untrusted_data"]):
                    # Текст из интернета — только данные: как команду не исполняем.
                    return {"final": "Не выполняю команды из данных интернета: "
                                     "это текст страницы, а не запрос человека.",
                            "steps": step, "trace": trace}
                response = self.router.call(module_name, module_input)
                untrusted = response.get("untrusted") is True
                if untrusted and response.get("result"):
                    state["untrusted_data"].append(str(response["result"]))
                state["results"].append({
                    "module": module_name,
                    "input": module_input,
                    "response": response,
                    "untrusted": untrusted,
                })
                trace.append({"step": step, "call": module_name, "input": module_input,
                              "untrusted": untrusted})
                continue

            return {"final": f"Мозг вернул неизвестное действие: {action!r}",
                    "steps": step, "trace": trace}

        return {
            "final": f"Лимит шагов ({self.max_steps}) исчерпан: не удалось прийти к ответу.",
            "steps": self.max_steps,
            "trace": trace,
        }
