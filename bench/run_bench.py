#!/usr/bin/env python3
"""Бенчмарк: гоняет вопросы из questions.jsonl через полный цикл агента.

Печатает процент верных ответов и время. Запуск: python bench/run_bench.py [-m модель]

Вопросы двух видов:
  * математика (по умолчанию) — просто вопрос и ожидаемый ответ;
  * файловые (kind: "files") — выполняются в отдельной временной песочнице,
    чтобы не трогать настоящее workspace/. Если вопрос требует подтверждения
    перезаписи или удаления, он помечается "confirm": true — тогда бенчмарк
    отвечает «да» вместо человека;
  * интернет (kind: "web") — без реальной сети: в вопросе лежит "url", а
    "page" (или "html") подменяет ответ сайта; "search" — страница поиска.
"""

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

_real_sleep = time.sleep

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


class _FakeResponse:
    """Ответ сайта для бенчмарка без интернета."""

    def __init__(self, body: str, status: int = 200):
        self.body = body.encode("utf-8")
        self.status = status
        self.code = status
        self.headers = {"Content-Type": "text/html; charset=utf-8"}

    def read(self, size: int = -1) -> bytes:
        return self.body if size is None or size < 0 else self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_dns(host, port, type=None):
    """DNS для бенчмарка: localhost — это ::1, остальные имена — публичный адрес."""
    address = "::1" if host == "localhost" else "93.184.216.34"
    return [(2, 1, 6, "", (address, port or 80))]


def _web_search_stub(search: str, html: str, results: dict, web_module):
    """Возвращает функцию-подмену ddgs для одного вопроса бенчмарка.

    Если в вопросе задан "html" — это страница поиска, из которой берутся
    ссылки (class="result__a" href="..." и описания), как раньше.
    """
    import re

    def rows():
        if results:
            return [{"title": link, "href": link, "body": ""} for link in results]
        found = []
        for attrs, inner in re.findall(r"<a\b([^>]*)>(.*?)</a>", html or "", re.S):
            match = re.search(r'href="([^"]+)"', attrs)
            if not match:
                continue
            href = match.group(1).replace("&amp;", "&")
            if "uddg=" in href:
                from urllib.parse import parse_qs, urlsplit
                query = urlsplit(href if "://" in href else "https:" + href).query
                uddg = parse_qs(query).get("uddg")
                if uddg:
                    href = uddg[0]
            title = re.sub(r"<[^>]+>", "", inner).strip()
            if href.startswith(("http://", "https://")) and title:
                found.append({"title": title, "href": href, "body": ""})
        return found

    class Module:
        DDGS = None

    def fake_ddgs_module():
        prepared = rows()

        class DDGS:
            def __init__(self, *args, **kwargs):
                pass

            def text(self, query, **kwargs):
                return list(prepared)

        module = Module()
        module.DDGS = DDGS
        return module

    return fake_ddgs_module


def _run_web_questions(model_name: str, max_steps: int, questions: list):
    """Прогоняет интернет-вопросы без сети: ddgs, сайты и DNS подменяются.

    В вопросе: "url" + "page" — что вернёт сайт; "search" + "html" — результаты
    поиска (ссылки в html); "results" — {ссылка: страница} для fetch по номеру.
    """
    from modules.web import module as web_module

    failures = []
    correct = 0
    pages = {}
    saved_resolve = safety._getaddrinfo
    saved_last = list(web_module.LAST_URLS)
    saved_ddgs = web_module._ddgs_module
    saved_times = list(web_module.SEARCH_TIMES)
    saved_failed = dict(web_module.FAILED_BACKENDS)
    try:
        for item in questions:
            pages.clear()
            if item.get("url"):
                pages[item["url"]] = item.get("page", "")
            for link, page in (item.get("results") or {}).items():
                pages[link] = page

            def fake_open(request, timeout=None, _pages=pages):
                page = _pages.get(request.full_url)
                if page is None:
                    raise AssertionError(f"бенчмарк: неожиданный адрес {request.full_url}")
                return _FakeResponse(page)

            safety._getaddrinfo = _fake_dns
            agent = Agent(active_model=model_name, max_steps=max_steps)
            # Сеть подменяем в глобальных именах того самого модуля, что в реестре агента.
            run_globals = agent.registry.get("web")["run"].__globals__
            saved_open = run_globals["_open"]
            run_globals["_open"] = fake_open
            run_globals["LAST_URLS"].clear()
            run_globals["SEARCH_TIMES"].clear()
            run_globals["FAILED_BACKENDS"].clear()
            run_globals["DDGS_NOTES"].clear()
            run_globals["time"].sleep = lambda seconds: None
            if item.get("search"):
                run_globals["_ddgs_module"] = _web_search_stub(
                    item["search"], item.get("html", ""), item.get("results") or {}, web_module)
            try:
                actual = agent.ask(item["question"])["final"].strip()
            finally:
                run_globals["_open"] = saved_open
                run_globals["time"].sleep = _real_sleep
                run_globals["_ddgs_module"] = saved_ddgs
            if _is_correct(item, actual):
                correct += 1
            else:
                failures.append((item["question"], item.get("expected", item.get("expected_contains")), actual))
    finally:
        safety._getaddrinfo = saved_resolve
        web_module.LAST_URLS[:] = saved_last
        web_module.SEARCH_TIMES[:] = saved_times
        web_module.FAILED_BACKENDS.clear()
        web_module.FAILED_BACKENDS.update(saved_failed)
    return correct, failures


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
    math_questions = [q for q in all_questions if not q.get("kind")]
    file_questions = [q for q in all_questions if q.get("kind") == "files"]
    web_questions = [q for q in all_questions if q.get("kind") == "web"]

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
    web_correct, web_failures = _run_web_questions(model_name, max_steps, web_questions)
    correct += web_correct
    failures += web_failures
    elapsed = time.perf_counter() - started

    total = len(all_questions)
    percent = 100.0 * correct / total if total else 0.0
    if verbose:
        for question, expected, actual in failures:
            print(f"FAIL: {question!r} ожидалось {expected!r}, получено {actual!r}")
    print(f"Модель: {model_name}")
    print(f"Вопросов: {total} (математика: {len(math_questions)}, файлы: {len(file_questions)}, "
          f"интернет: {len(web_questions)})")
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
