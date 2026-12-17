#!/usr/bin/env python3
"""Бенчмарк: гоняет вопросы из questions.jsonl через полный цикл агента.

Печатает процент верных ответов и время. Запуск: python bench/run_bench.py [-m модель]

Вопросы двух видов:
  * математика (по умолчанию) — просто вопрос и ожидаемый ответ;
  * файловые (kind: "files") — выполняются в отдельной временной песочнице,
    чтобы не трогать настоящее workspace/. Если вопрос требует подтверждения
    перезаписи или удаления, он помечается "confirm": true — тогда бенчмарк
    отвечает «да» вместо человека.
"""

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import safety  # noqa: E402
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


def _is_correct(item: dict, actual: str) -> bool:
    """Сверяет ответ: точно или по подстроке (expected_contains)."""
    if "expected_contains" in item:
        return str(item["expected_contains"]) in actual
    return actual == str(item.get("expected", "")).strip()


def _run_file_questions(model_name: str, max_steps: int, questions: list):
    """Прогоняет файловые вопросы в изолированной временной песочнице."""
    failures = []
    correct = 0
    with tempfile.TemporaryDirectory(prefix="athena_bench_") as tmp:
        sandbox = Path(tmp) / "workspace"
        sandbox.mkdir()
        saved = (safety.WORKSPACE, safety.confirm)
        safety.WORKSPACE = sandbox
        try:
            for item in questions:
                # Подтверждение выдаём только там, где вопрос это явно разрешает.
                answer = bool(item.get("confirm", False))
                safety.confirm = lambda action, ask=None, _a=answer: _a
                agent = Agent(active_model=model_name, max_steps=max_steps)
                actual = agent.ask(item["question"])["final"].strip()
                if _is_correct(item, actual):
                    correct += 1
                else:
                    failures.append((item["question"], item.get("expected", item.get("expected_contains")), actual))
        finally:
            safety.WORKSPACE, safety.confirm = saved
    return correct, failures


def run_bench(model_name=None, verbose=False) -> dict:
    """Прогоняет все вопросы и возвращает статистику."""
    config = load_config()
    model_name = model_name or config.get("active_model", "rules_v0")
    max_steps = int(config.get("max_steps", 10))
    agent = Agent(active_model=model_name, max_steps=max_steps)
    all_questions = load_questions(QUESTIONS)
    math_questions = [q for q in all_questions if q.get("kind") != "files"]
    file_questions = [q for q in all_questions if q.get("kind") == "files"]

    correct = 0
    failures = []
    started = time.perf_counter()
    for item in math_questions:
        actual = agent.ask(item["question"])["final"].strip()
        if _is_correct(item, actual):
            correct += 1
        else:
            failures.append((item["question"], item.get("expected", item.get("expected_contains")), actual))

    file_correct, file_failures = _run_file_questions(model_name, max_steps, file_questions)
    correct += file_correct
    failures += file_failures
    elapsed = time.perf_counter() - started

    total = len(all_questions)
    percent = 100.0 * correct / total if total else 0.0
    if verbose:
        for question, expected, actual in failures:
            print(f"FAIL: {question!r} ожидалось {expected!r}, получено {actual!r}")
    print(f"Модель: {model_name}")
    print(f"Вопросов: {total} (математика: {len(math_questions)}, файлы: {len(file_questions)})")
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
