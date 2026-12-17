"""Консольный интерфейс Athena.

Команды: /model <имя>, /models, /exit.
"""

from core.config import load_config, save_config
from core.log import log_event
from core.loop import Agent

HELP = "Команды: /models — список моделей, /model <имя> — переключить, /exit — выход"


class Cli:
    """REPL поверх Agent."""

    def __init__(self, agent: Agent, config: dict):
        self.agent = agent
        self.config = config
        self.history = []

    def handle_command(self, line: str) -> bool:
        """Обрабатывает команду. Возвращает False, если пора выходить."""
        parts = line.strip().split(maxsplit=1)
        command = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if command in ("/exit", "/quit"):
            return False

        if command == "/models":
            if not self.agent.models:
                print("Моделей нет. Положите папку с моделью в models/.")
            for name, model in sorted(self.agent.models.items()):
                mark = "*" if self.agent.model and name == self.agent.model.name else " "
                print(f"{mark} {name} (v{model.version}, {model.type}) — {model.description}")
            return True

        if command == "/model":
            if not arg:
                current = self.agent.model.name if self.agent.model else "нет"
                print(f"Активная модель: {current}. Использование: /model <имя>")
                return True
            if self.agent.set_model(arg):
                self.config["active_model"] = arg
                save_config(self.config)
                log_event(f"активная модель переключена на {arg}")
                print(f"Модель переключена на {arg}")
            else:
                print(f"Модель '{arg}' не найдена. Доступные: {', '.join(sorted(self.agent.models)) or 'нет'}")
            return True

        print(f"Неизвестная команда {command}. {HELP}")
        return True

    def handle_input(self, line: str) -> bool:
        """Обрабатывает одну строку ввода. False — выход."""
        line = line.strip()
        if not line:
            return True
        if line.startswith("/"):
            return self.handle_command(line)
        outcome = self.agent.ask(line, self.history)
        self.history.append({"role": "user", "content": line})
        self.history.append({"role": "assistant", "content": outcome["final"]})
        print(outcome["final"])
        return True

    def run(self) -> None:
        """Цикл чтения команд из консоли."""
        current = self.agent.model.name if self.agent.model else "нет"
        print(f"Athena готова. Модель: {current}")
        print(HELP)
        while True:
            try:
                line = input("athena> ")
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not self.handle_input(line):
                break
