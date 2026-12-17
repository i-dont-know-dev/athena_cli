#!/usr/bin/env python3
"""Бенчмарк: гоняет вопросы из questions.jsonl через полный цикл агента.

Печатает процент верных ответов и время. Запуск: python bench/run_bench.py [-m модель]
"""

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import load_config  # noqa: E402
from core.loop import Agent  # noqa: E402

QUESTIONS = Path(__file__).with_name("questions.jsonl")


def load_questions(path: Path) -> list:
    """Читает вопросы: одна JSON-строка на вопрос."""
    items = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if raw:
            items.append(json.loads(raw))
    return items


def run_bench(model_name=None, verbose=False) -> dict:
    """Прогоняет все вопросы и возвращает статистику."""
    config = load_config()
    model_name = model_name or config.get("active_model", "rules_v0")
    agent = Agent(active_model=model_name, max_steps=int(config.get("max_steps", 10)))
    questions = load_questions(QUESTIONS)

    correct = 0
    failures = []
    started = time.perf_counter()
    for item in questions:
        outcome = agent.ask(item["question"])
        actual = outcome["final"].strip()
        expected = str(item["expected"]).strip()
        if actual == expected:
            correct += 1
        else:
            failures.append((item["question"], expected, actual))
    elapsed = time.perf_counter() - started

    total = len(questions)
    percent = 100.0 * correct / total if total else 0.0
    if verbose:
        for question, expected, actual in failures:
            print(f"FAIL: {question!r} ожидалось {expected!r}, получено {actual!r}")
    print(f"Модель: {model_name}")
    print(f"Верных ответов: {correct}/{total} ({percent:.1f}%)")
    print(f"Время: {elapsed:.3f} с, в среднем {1000 * elapsed / total:.1f} мс на вопрос")
    return {"correct": correct, "total": total, "percent": percent, "seconds": elapsed}


def main() -> int:
    parser = argparse.ArgumentParser(description="Бенчмарк Athena")
    parser.add_argument("-m", "--model", help="модель для бенчмарка")
    parser.add_argument("-v", "--verbose", action="store_true", help="показывать ошибки")
    args = parser.parse_args()
    run_bench(args.model, args.verbose)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
