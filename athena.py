#!/usr/bin/env python3
"""Точка входа Athena.

Запуск: python athena.py            — интерактивный режим
        python athena.py -q "реши x+3=11" — один запрос
        python athena.py --no-memory    — начать с чистого листа (без data/memory/)
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import load_config  # noqa: E402
from core.loop import Agent  # noqa: E402
from interface.cli import Cli  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Athena — локальный ИИ-агент «мозг + модули»")
    parser.add_argument("-q", "--query", help="выполнить один запрос и выйти")
    parser.add_argument("-m", "--model", help="модель на этот запуск (например rules_v0)")
    parser.add_argument("--no-memory", action="store_true",
                        help="не загружать историю разговора из data/memory/")
    args = parser.parse_args()

    if args.no_memory:
        from core import memory

        memory.clear_history()

    config = load_config()
    model_name = args.model or config.get("active_model", "rules_v0")
    max_steps = int(config.get("max_steps", 10))
    agent = Agent(active_model=model_name, max_steps=max_steps)

    if args.model and agent.model is None:
        print(f"Модель '{args.model}' не найдена. Доступные: {', '.join(sorted(agent.models)) or 'нет'}")
        return 1

    if args.query:
        outcome = agent.ask(args.query)
        print(outcome["final"])
        return 0

    Cli(agent, config).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
