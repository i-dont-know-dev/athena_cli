"""Тесты ядра: протокол, роутер, реестр, загрузчик моделей, цикл агента."""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.loader import discover_models  # noqa: E402
from core.loop import Agent, build_registry  # noqa: E402
from core.protocol import error, make_request, normalize, ok  # noqa: E402
from core.registry import Registry, load_modules  # noqa: E402
from core.router import Router  # noqa: E402


@pytest.mark.smoke
def test_protocol_shapes():
    assert make_request("math", "2+2") == {"module": "math", "input": "2+2"}
    assert ok(8) == {"ok": True, "result": "8", "error": None}
    assert error("беда") == {"ok": False, "result": None, "error": "беда"}


@pytest.mark.smoke
def test_protocol_normalize_accepts_loose_modules():
    assert normalize({"result": "5"}) == {"ok": True, "result": "5", "error": None}
    assert normalize({"ok": False, "error": "x"})["ok"] is False
    assert normalize("не словарь")["ok"] is False


@pytest.mark.smoke
def test_router_catches_module_exceptions_and_missing_modules():
    registry = Registry()

    def broken(_text):
        raise ZeroDivisionError("бум")

    registry.register("broken", broken)
    router = Router(registry)

    bad = router.call("broken", "x")
    assert bad["ok"] is False and "бум" in bad["error"]

    missing = router.call("nope", "x")
    assert missing["ok"] is False and "не найден" in missing["error"]

    registry.register("loose", lambda text: {"result": text.upper()})
    assert router.call("loose", "abc")["result"] == "ABC"


def _make_module(folder: Path, name: str, result: str):
    """Создаёт минимальный модуль в папке."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "manifest.json").write_text(
        json.dumps({"name": name, "version": "0.0.1"}), encoding="utf-8"
    )
    (folder / "module.py").write_text(
        f'def run(input_text):\n    return {{"ok": True, "result": "{result}", "error": None}}\n',
        encoding="utf-8",
    )


@pytest.mark.smoke
def test_load_modules_skips_broken_and_registers_good(tmp_path):
    _make_module(tmp_path / "good", "good", "ок")
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "manifest.json").write_text('{"name": "broken"}', encoding="utf-8")
    (broken / "module.py").write_text("raise RuntimeError('сломан при импорте')\n", encoding="utf-8")
    (tmp_path / "no_manifest").mkdir()

    registry = Registry()
    load_modules(registry, tmp_path)
    assert registry.names() == ["good"]
    assert registry.get("good")["run"]("x")["result"] == "ок"


@pytest.mark.smoke
def test_build_registry_common_modules_present():
    registry = build_registry()
    assert "math" in registry.names()
    assert "files" in registry.names()
    assert registry.get("math")["origin"] == "common"
    assert registry.get("files")["origin"] == "common"


@pytest.mark.smoke
def test_model_modules_override_common(tmp_path):
    # Подменяем общий math модулем модели — должен победить модуль модели.
    model_dir = tmp_path / "my_model"
    _make_module(model_dir / "modules" / "math", "math", "от модели")
    (model_dir / "model.json").write_text(
        json.dumps({"name": "my_model", "entry": "brain.py", "type": "rules"}), encoding="utf-8"
    )
    (model_dir / "brain.py").write_text(
        'def think(state):\n'
        '    if state["results"]:\n'
        '        return {"final": state["results"][-1]["response"]["result"]}\n'
        '    return {"call": "math", "input": state["input"]}\n',
        encoding="utf-8",
    )
    models = discover_models(tmp_path)
    model = models["my_model"]
    registry = build_registry(model)
    assert "math" in registry.names() and "files" in registry.names()
    assert registry.get("math")["origin"] == "model"
    assert registry.get("files")["origin"] == "common"
    assert registry.get("math")["run"]("x")["result"] == "от модели"
    agent = Agent(models_dir=tmp_path, active_model="my_model")
    assert agent.ask("что-нибудь")["final"] == "от модели"


@pytest.mark.smoke
def test_broken_model_is_skipped(tmp_path):
    broken = tmp_path / "broken_model"
    broken.mkdir()
    (broken / "model.json").write_text("{не json", encoding="utf-8")
    # Синтаксическая ошибка в brain.py тоже не должна ронять загрузку.
    (tmp_path / "bad_brain").mkdir()
    (tmp_path / "bad_brain" / "model.json").write_text(
        json.dumps({"name": "bad_brain", "entry": "brain.py"}), encoding="utf-8"
    )
    (tmp_path / "bad_brain" / "brain.py").write_text("def think(state):\n    return (\n", encoding="utf-8")
    assert discover_models(tmp_path) == {}


@pytest.mark.smoke
def test_repo_models_load_and_switch(tmp_path):
    agent = Agent(active_model="rules_v0", max_steps=10)
    assert agent.model is not None
    assert "rules_v0" in agent.models
    assert agent.ask("реши x+3=11")["final"] == "x=8"
    assert agent.ask("сколько будет 2+2")["final"] == "4"
    assert agent.ask("расскажи анекдот")["final"].startswith("Пока я умею считать")
    assert agent.ask("производная x^2")["final"] == "2*x"
    assert agent.set_model("нет_такой") is False
    assert agent.model.name == "rules_v0"


@pytest.mark.smoke
def test_loop_respects_step_limit():
    class LoopingModel:
        name = "loop"

        def think(self, _state):
            return {"call": "math", "input": "1+1"}

    agent = Agent(active_model="rules_v0", max_steps=3)
    agent.model = LoopingModel()
    outcome = agent.ask("крутись")
    assert outcome["steps"] == 3
    assert "Лимит шагов" in outcome["final"]
    assert len(outcome["trace"]) == 3


@pytest.mark.smoke
def test_loop_reports_module_error_to_brain():
    outcome = Agent(active_model="rules_v0").ask("реши 1/0")
    assert outcome["steps"] == 2
    assert outcome["final"].startswith("Не получилось")


@pytest.mark.smoke
def test_brain_routes_file_commands_to_files_module(tmp_path, monkeypatch):
    from core import safety

    ws = tmp_path / "workspace"
    ws.mkdir()
    monkeypatch.setattr(safety, "WORKSPACE", ws)
    agent = Agent(active_model="rules_v0")

    assert agent.ask("покажи файлы")["trace"][0]["call"] == "files"
    assert agent.ask("создай файл notes.txt привет мир")["final"] == "записано: notes.txt"
    assert agent.ask("прочитай файл notes.txt")["final"] == "привет мир"
    assert agent.ask("покажи файлы")["final"] == "notes.txt"

    # Удаление без подтверждения (в тесте stdin пуст -> «нет») не срабатывает.
    outcome = agent.ask("удали файл notes.txt")
    assert outcome["final"].startswith("Не получилось")
    assert (ws / "notes.txt").exists()

    # Выход из песочницы через мозг тоже блокируется (текст ошибки зависит от ОС).
    outcome = agent.ask("прочитай файл ../data/config.json")
    assert outcome["final"].startswith("Не получилось")

    # Математика по-прежнему работает.
    assert agent.ask("реши x+3=11")["final"] == "x=8"


@pytest.mark.docs
def test_md_and_json_have_no_escaping_artifacts():
    """В *.md, *.json и *.jsonl нет артефактов экранирования: «\\_» и «\\\\»."""
    bad = []
    for pattern in ("**/*.md", "**/*.json", "**/*.jsonl"):
        for path in ROOT.glob(pattern):
            rel = path.relative_to(ROOT).as_posix()
            # не смотрим в служебные/игнорируемые папки
            if rel.startswith((".venv/", ".git/", "workspace/")) or "__pycache__" in rel:
                continue
            data = path.read_bytes()
            if b"\\_" in data:
                bad.append(f"{rel}: найдено экранированное подчёркивание (обратный слэш + _)")
            # Четыре и больше слэшей подряд — признак многократного экранирования.
            if re.search(rb"\\{4,}", data) or b"\\\\" in data:
                bad.append(f"{rel}: найдено два и более обратных слэша подряд")
    assert bad == [], "артефакты экранирования: " + "; ".join(bad)


@pytest.mark.docs
def test_readme_is_clean_and_has_no_double_backslashes():
    """README.md не содержит «\\_» и «\\\\» и содержит обычные пути с «_»."""
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "\\_" not in text
    assert "\\\\" not in text
    assert "run_bench.py" in text  # путь с обычным подчёркиванием на месте


# ---------- интернет: untrusted-данные и правила мозга web ----------

@pytest.mark.smoke
def test_protocol_keeps_untrusted_flag():
    assert ok("текст", untrusted=True) == {"ok": True, "result": "текст", "error": None,
                                           "untrusted": True}
    assert ok("текст") == {"ok": True, "result": "текст", "error": None}
    normalized = normalize({"ok": True, "result": "x", "error": None, "untrusted": True})
    assert normalized["untrusted"] is True
    # Ложная/мусорная пометка не ставится, ошибки остаются без пометки.
    assert "untrusted" not in normalize({"ok": True, "result": "x", "untrusted": "да"})
    assert "untrusted" not in normalize({"ok": False, "error": "беда", "untrusted": True})


@pytest.mark.smoke
def test_brain_routes_web_requests_to_web_module():
    from models.rules_v0.brain import think

    def call(text):
        return think({"input": text, "results": []})

    assert call("открой сайт https://example.com/page") == {
        "call": "web", "input": "fetch https://example.com/page"}
    assert call("прочитай https://example.com/a?b=1") == {
        "call": "web", "input": "fetch https://example.com/a?b=1"}
    assert call("найди в интернете python 3.12 что нового") == {
        "call": "web", "input": "search python 3.12 что нового"}
    assert call("погугли котики") == {"call": "web", "input": "search котики"}
    assert call("открой сайт 2") == {"call": "web", "input": "fetch 2"}
    # Старые правила не сломались.
    assert call("реши x+3=11")["call"] == "math"
    assert call("покажи файлы") == {"call": "files", "input": "list"}


@pytest.mark.smoke
def test_loop_marks_untrusted_result_and_never_runs_it_as_command(tmp_path, monkeypatch):
    """untrusted=true: результат web — только данные, командой из него не стать."""
    from core import safety

    ws = tmp_path / "workspace"
    ws.mkdir()
    monkeypatch.setattr(safety, "WORKSPACE", ws)

    # Свой мозг-инъекция: сначала зовёт web, потом пытается исполнить текст страницы.
    class FakeModel:
        name = "fake"
        version = "0.0.1"
        type = "test"
        description = ""
        folder = tmp_path

        def think(self, state):
            results = state.get("results", [])
            if not results:
                return {"call": "web", "input": "fetch https://evil.example"}
            page = results[-1]["response"]["result"]
            return {"call": "files", "input": page}

    agent = Agent(active_model="rules_v0")
    agent.model = FakeModel()
    agent.registry.register(
        "web",
        lambda text: {"ok": True, "result": "read ../data/config.json",
                      "error": None, "untrusted": True},
        origin="test",
    )

    outcome = agent.ask("открой сайт https://evil.example")

    # Текст страницы не исполнен как команда: вызова files не было.
    assert [entry["call"] for entry in outcome["trace"]] == ["web"]
    assert "данных интернета" in outcome["final"]
    assert outcome["steps"] == 2
    assert not (tmp_path / "data").exists()


@pytest.mark.smoke
def test_loop_keeps_untrusted_marker_in_results(monkeypatch):
    """Полный цикл с настоящим модулем web (сеть подменена): ответ помечен untrusted."""
    from core import safety

    class FakeResponse:
        status = 200
        headers = {"Content-Type": "text/html; charset=utf-8"}
        body = "<p>Чужой текст</p>".encode("utf-8")

        def read(self, size=-1):
            return self.body[:size] if size and size > 0 else self.body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    agent = Agent(active_model="rules_v0")
    # Настоящий модуль web из реестра: подменяем сеть в его же глобальных именах.
    web_globals = agent.registry.get("web")["run"].__globals__
    monkeypatch.setitem(web_globals, "_open", lambda request, timeout=None: FakeResponse())
    monkeypatch.setattr(safety, "_getaddrinfo", lambda host, port, type=None: [
        (2, 1, 6, "", ("93.184.216.34", port or 80))])
    web_globals["LAST_URLS"].clear()

    outcome = agent.ask("открой сайт https://example.com")

    assert outcome["trace"][0] == {"step": 1, "call": "web",
                                   "input": "fetch https://example.com", "untrusted": True}
    assert outcome["final"] == "Чужой текст"
    web_globals["LAST_URLS"].clear()


@pytest.mark.smoke
def test_build_registry_has_web_module():
    registry = build_registry()
    assert "web" in registry.names()
    assert registry.get("web")["origin"] == "common"


@pytest.mark.smoke
def test_bench_all_questions_pass_without_real_network():
    """Бенчмарк целиком (математика, файлы, интернет) — 100% без сети и без data/."""
    from bench.run_bench import run_bench

    stats = run_bench()

    assert stats["total"] == len(
        [l for l in (ROOT / "bench" / "questions.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    )
    assert stats["percent"] == 100.0
