"""Консольный интерфейс Athena.

Команды: /help, /models, /model <имя>, /history, /clear, /update, /exit.
История разговора сохраняется между сессиями в data/memory/history.json.
"""

from core import memory
from core.config import save_config
from core.log import log_event
from core.loop import Agent

HELP = ("Команды: /help — эта справка, /models — список моделей, /model <имя> — переключить, "
        "/history — последние реплики, /clear — забыть историю, /update — проверить обновления, "
        "/think on|off — мысли вслух, /journal — конспект «что узнал», /exit — выход")


class Cli:
    """REPL поверх Agent. История разговора живёт и после выхода (data/memory/)."""

    def __init__(self, agent: Agent, config: dict):
        self.agent = agent
        self.config = config
        self.history = memory.load_history()
        self.think = None  # None — как решит мозг (mind_v1 по умолчанию думает вслух)
        self._background_started = False

    def _print_history(self) -> None:
        """Показывает последние реплики разговора."""
        if not self.history:
            print("История пуста.")
            return
        for item in self.history[-memory.SHOW_LAST:]:
            who = "Вы" if item["role"] == "user" else "Athena"
            text = " ".join(str(item["content"]).split())
            if len(text) > 200:
                text = text[:200] + "…"
            print(f"{who}: {text}")

    def _run_update(self) -> None:
        """Ручная проверка обновлений из CLI (как в run.py, но без запуска Athena)."""
        try:
            from core import updater
        except ImportError as exc:  # pragma: no cover — updater есть в проекте
            print(f"Обновление недоступно: {exc}")
            return
        try:
            result = updater.check_and_update()
        except Exception as exc:  # noqa: BLE001 — сбой обновления не должен ронять Athena
            log_event(f"обновление из CLI не удалось: {exc!r}")
            print(f"Обновление не выполнено: {exc}")
            return
        status = (result or {}).get("status")
        if status == "no_update":
            print("Обновлений нет.")
        elif status == "updated":
            print("Готово. Если менялись run.py или core/updater.py — перезапустите Athena.")
        elif status == "declined":
            print("Обновление отменено.")

    def handle_command(self, line: str) -> bool:
        """Обрабатывает команду. Возвращает False, если пора выходить."""
        parts = line.strip().split(maxsplit=1)
        command = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if command in ("/exit", "/quit"):
            return False

        if command == "/help":
            print(HELP)
            return True

        if command == "/history":
            self._print_history()
            return True

        if command == "/clear":
            self.history.clear()
            memory.clear_history()
            print("История очищена.")
            return True

        if command == "/update":
            self._run_update()
            return True

        if command == "/think":
            self._set_think(arg)
            return True

        if command == "/journal":
            self._print_journal()
            return True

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
        self._note_input()
        outcome = self.agent.ask(line, self.history)
        self._print_thoughts(outcome)
        self.history.append({"role": "user", "content": line})
        self.history.append({"role": "assistant", "content": outcome["final"]})
        memory.save_history(self.history)
        print(outcome["final"])
        return True

    # ---------- режим размышлений и фоновый конспект ----------

    def _note_input(self) -> None:
        """Сообщает мозгу и фоновому конспекту, что человек только что написал."""
        try:
            from core.mind import journal
            journal.note_input()
        except Exception:  # noqa: BLE001 — фон не должен мешать диалогу
            pass
        try:
            brain = getattr(getattr(self.agent, "model", None), "think", None)
            payload = getattr(brain, "__globals__", {}).get("set_think")
            if callable(payload) and self.think is not None:
                payload(self.think)
        except Exception:  # noqa: BLE001
            pass

    def _print_thoughts(self, outcome: dict) -> None:
        """Печатает мысли мозга, если режим размышлений включён."""
        if self.think is False:
            return
        for thought in outcome.get("thoughts") or []:
            print(f"  💭 {thought}")

    def _set_think(self, arg: str) -> None:
        value = (arg or "").strip().lower()
        if value in ("off", "выкл", "0", "нет", "false"):
            self.think = False
            print("Мысли вслух выключены.")
        elif value in ("on", "вкл", "1", "да", "true"):
            self.think = True
            print("Мысли вслух включены.")
        else:
            state = "как решит мозг"
            if self.think is True:
                state = "включены"
            elif self.think is False:
                state = "выключены"
            print(f"Мысли вслух: {state}. Использование: /think on|off")
        try:
            brain = getattr(getattr(self.agent, "model", None), "think", None)
            setter = getattr(brain, "__globals__", {}).get("set_think")
            if callable(setter) and self.think is not None:
                setter(self.think)
        except Exception:  # noqa: BLE001
            pass

    def _print_journal(self) -> None:
        """Показывает конспект: что мозг узнал нового (в т.ч. в фоне)."""
        try:
            from core.mind import journal
        except ImportError:  # pragma: no cover
            print("Конспект недоступен.")
            return
        entries = journal.load_journal()
        if not entries:
            print("Конспект пуст: пока я ничего нового не узнал.")
            return
        for entry in entries[-10:]:
            when = str(entry.get("at", ""))[11:16]
            topic = str(entry.get("topic", "")).strip()
            text = str(entry.get("text", "")).strip()
            mark = " (фон)" if entry.get("background") else ""
            prefix = f"[{when}]{mark} " if when else ""
            print(f"{prefix}{text}" + (f"  — тема: {topic}" if topic else ""))

    def _start_background(self) -> None:
        """Запускает фоновый конспект (один раз, не мешает диалогу)."""
        if self._background_started:
            return
        self._background_started = True
        try:
            from core.mind import journal
            if callable(getattr(self.agent.model, "think", None)) and \
                    "set_think" in getattr(self.agent.model.think, "__globals__", {}):
                journal.start()
        except Exception:  # noqa: BLE001 — без фона Athena работает как обычно
            pass

    def _stop_background(self) -> None:
        try:
            from core.mind import journal
            journal.stop()
        except Exception:  # noqa: BLE001
            pass

    def run(self) -> None:
        """Цикл чтения команд из консоли."""
        current = self.agent.model.name if self.agent.model else "нет"
        self._start_background()
        print(f"Athena готова. Модель: {current}")
        if self.history:
            print(f"Помню прошлый разговор: сообщений {len(self.history)} (/history — посмотреть, "
                  "/clear — забыть).")
        print(HELP)
        while True:
            try:
                line = input("athena> ")
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not self.handle_input(line):
                break
        self._stop_background()
