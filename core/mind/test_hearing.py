"""Тесты «идеального слуха» mind_v1: опечатки, грамматика, эхо без ошибок."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import memory  # noqa: E402
from core.loop import Agent  # noqa: E402
from core.mind import grammar_check, spelling  # noqa: E402

pytestmark = pytest.mark.smoke


@pytest.fixture(autouse=True)
def clean_memory():
    memory.MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    for name in ("knowledge.json", "mind_state.json", "journal.jsonl"):
        (Path(memory.MEMORY_DIR) / name).unlink(missing_ok=True)


@pytest.fixture
def checker():
    return spelling.SpellChecker()


# ---------- словарь и исправление опечаток ----------

def test_common_typos_are_fixed(checker):
    cases = {
        "превет": "привет",
        "приыет": "привет",
        "сабака": "собака",
        "кампьютер": "компьютер",
        "чилавек": "человек",
        "здраствуй": "здравствуй",
        "учитиль": "учитель",
        "пажалуста": "пожалуйста",
        "малако": "молоко",
        "животнае": "животное",
        "дила": "дела",
        "кат": "кот",
    }
    for wrong, right in cases.items():
        result = checker.fix_word(wrong)
        assert result["fixed"] == right, f"{wrong}: {result}"
        assert result["changed"] is True
        assert result["hints"]


def test_correct_words_are_not_changed(checker):
    for word in ("привет", "кот", "кошка", "животное", "колбаса", "молоко", "Барсик"):
        result = checker.fix_word(word)
        assert result["changed"] is False, f"{word}: {result}"
        assert result["fixed"] == word


def test_unknown_short_words_are_not_invented(checker):
    # Короткое слово, которого нет в словаре: не переписываем наобум.
    for word in ("кщщщ", "ыыы", "фыва"):
        result = checker.fix_word(word)
        assert result["changed"] is False


def test_cyrillic_word_with_latin_lookalike_letters(checker):
    result = checker.fix_word("кошкa")
    assert result["changed"] is True
    assert result["fixed"] == "кошка"
    assert "латинские" in result["reason"]


def test_capital_letter_is_kept_for_proper_names(checker):
    # Имя собственное («Барсик», «Лев») не переписываем даже при опечатке.
    assert checker.fix_word("Барсик")["changed"] is False
    assert checker.fix_word("Лев")["fixed"] == "Лев"
    assert checker.fix_word("Лев")["changed"] is False


def test_fix_text_returns_corrections_and_keeps_punctuation(checker):
    result = checker.fix_text("превет, как дила?")
    assert result["fixed"] == "привет, как дела?"
    assert [(c["original"], c["fixed"]) for c in result["corrections"]] == [
        ("превет", "привет"), ("дила", "дела")]
    assert result["changed"] is True


# ---------- грамматика и пунктуация ----------

def test_grammar_fixes_punctuation_and_capital():
    result = grammar_check.check_text("привет , как дела")
    assert result["fixed"] == "Привет, как дела."
    rules = {issue["rule"] for issue in result["issues"]}
    assert "space_before_punctuation" in rules
    assert "sentence_capital" in rules
    assert "missing_final_punctuation" in rules


def test_grammar_fixes_missing_space_after_comma():
    result = grammar_check.check_text("привет,как дела?")
    assert result["fixed"] == "Привет, как дела?"
    assert any(i["rule"] == "space_after_punctuation" for i in result["issues"])


def test_grammar_collapses_repeated_punctuation():
    assert grammar_check.check_text("Привет!!!")["fixed"] == "Привет!"
    assert grammar_check.check_text("Что??")["fixed"] == "Что?"


def test_tasks_are_not_beautified():
    # Команды-задачи не трогаем: «реши x+3=11» не должно стать «Реши x+3=11.»
    for task in ("реши x+3=11", "покажи файлы", "сколько будет 2+2"):
        result = grammar_check.check_text(task)
        assert result["fixed"] == task
        assert result["issues"] == []


def test_comma_before_what_is_hinted():
    result = grammar_check.check_text("Я думаю что это так")
    assert any(i["rule"] == "comma_before_that" for i in result["issues"])


# ---------- мозг: «напиши с ошибками — ответь без ошибок» ----------

def _agent():
    return Agent(active_model="mind_v1", max_steps=6)


def test_echoes_the_same_phrase_without_typos():
    outcome = _agent().ask("превет, как дила")
    final = outcome["final"]
    assert final.startswith("Привет, как дела.")
    assert "Исправил: превет -> привет, дила -> дела." in final
    # Ответ короткий: сама фраза + одна строка «Исправил», без лекции о пунктуации.
    assert len(final.splitlines()) == 2


def test_think_reports_what_was_misheard():
    outcome = _agent().ask("приыет")
    assert outcome["final"].startswith("Привет")
    assert any("Услышал:" in t and "приыет -> привет" in t for t in outcome["thoughts"])


def test_explicit_fix_request():
    outcome = _agent().ask("исправь: превет, как дила")
    assert outcome["final"].startswith("Привет, как дела.")
    assert "Исправил: превет -> привет, дила -> дела." in outcome["final"]


def test_fix_request_without_errors_says_clean():
    outcome = _agent().ask("исправь: Привет, как дела?")
    assert "Ошибок нет." in outcome["final"]


def test_typo_fact_is_understood_and_remembered():
    agent = _agent()
    outcome = agent.ask("кат — это жывотное")
    assert outcome["final"].startswith("Кот — это животное.")
    assert "Запомнил" in outcome["final"]
    assert "животное" in agent.ask("Кто такой кот?")["final"]


def test_clean_fact_is_remembered_without_echo():
    outcome = _agent().ask("Кот — это животное")
    assert outcome["final"] == "Запомнил: Кот — это животное."


def test_typo_in_math_task_is_fixed_and_solved():
    # «сколько будeт 2+2» (латинская e) -> «сколько будет 2+2» -> 4
    outcome = _agent().ask("сколько будeт 2+2")
    assert "сколько будет 2+2" in outcome["final"] or outcome["final"] == "4"


def test_math_task_is_not_rewritten():
    outcome = _agent().ask("реши x+3=11")
    assert outcome["final"] == "x=8"


def test_question_with_typo_is_answered():
    agent = _agent()
    agent.ask("Кот — это животное")
    outcome = agent.ask("Кто такой кат?")
    assert outcome["final"].startswith("Кто такой кот?")
    assert "животное" in outcome["final"]


# ---------- частые ошибки письма и защита от ложных исправлений ----------

def test_common_misspellings_are_fixed(checker):
    cases = {
        "каво": "кого",
        "скока": "сколько",
        "ваще": "вообще",
        "када": "когда",
        "завут": "зовут",
        "седня": "сегодня",
        "чо": "что",
        "пажалста": "пожалуйста",
    }
    for wrong, right in cases.items():
        result = checker.fix_word(wrong)
        assert result["fixed"] == right, f"{wrong}: {result}"
        assert result["changed"] is True
        assert result["reason"]


def test_regular_words_are_not_touched(checker):
    # Обычные слова (в том числе редкие формы) не должны «чиниться».
    for word in ("все", "больше", "знания", "каждом", "видны", "перезапись",
                 "пропускаются", "установленной", "обновлений", "вызывает",
                 "начинает", "любит", "зовут", "потом", "может", "знаешь",
                 "производная"):
        result = checker.fix_word(word)
        assert result["changed"] is False, f"{word}: {result}"


def test_wordlist_is_loaded():
    assert len(spelling.FREQUENT_WORDS) > 5000
    assert len(spelling.SpellChecker().words) > 9000


def test_typo_in_question_is_echoed_and_answered():
    agent = _agent()
    agent.ask("Меня зовут Лев")
    outcome = agent.ask("Как меня завут?")
    final = outcome["final"]
    assert final.startswith("Как меня зовут?")
    assert "Исправил: завут -> зовут." in final
    assert "Тебя зовут Лев." in final


def test_grammar_only_is_fixed_silently():
    # Чистая грамматика (пробелы, регистр, точка) не превращает реплику в «эхо».
    outcome = _agent().ask("  привет , как дела  ")
    assert not outcome["final"].startswith("Привет, как дела.")


def test_command_with_typo_is_echoed_not_executed():
    # С опечаткой команда возвращается исправленной фразой (это и есть тест слуха).
    outcome = _agent().ask("раскажи про космос")
    assert outcome["final"].startswith("Расскажи про космос.")
    assert "Исправил: раскажи -> расскажи." in outcome["final"]


def test_clean_command_is_executed_not_echoed():
    outcome = _agent().ask("реши x+3=11")
    assert outcome["final"] == "x=8"


def test_full_sentence_with_several_typos():
    outcome = _agent().ask("привет , как дила")
    final = outcome["final"]
    assert final.startswith("Привет, как дела.")
    assert "«превет»" not in final


# ---------- T9-подход: по частоте слов и по соседям ----------

def test_ambiguous_typo_is_chosen_by_frequency(checker):
    # «лела» одинаково близко к «дела», «леса», «леша»; T9 выбирает частотное.
    assert checker.fix_word("лела")["fixed"] == "дела"
    assert checker.fix_word("дила")["fixed"] == "дела"
    assert checker.fix_word("кат")["fixed"] == "кот"


def test_neighbours_decide_the_ambiguous_word(checker):
    # «еак» без соседей не трогаем, но рядом с «дела»/«привет» это «как».
    assert checker.fix_text("еак")["fixed"] == "еак"
    assert checker.fix_text("еак дела")["fixed"] == "как дела"
    assert checker.fix_text("привет еак")["fixed"] == "привет как"
    assert checker.fix_text("привет еак лела")["fixed"] == "привет как дела"


def test_t9_phrase_with_several_typos(checker):
    assert checker.fix_text("пррывет как лела")["fixed"] == "привет как дела"
    assert checker.fix_text("пррывет еак лела")["fixed"] == "привет как дела"
    assert checker.fix_text("привет как лела")["fixed"] == "привет как дела"
    assert checker.fix_text("малако и кат")["fixed"] == "молоко и кот"


def test_ngrams_are_loaded(checker):
    assert ("как", "дела") in checker.bigrams
    assert checker.unigrams.get("дела", 0) > checker.unigrams.get("леса", 0)


def test_short_reply_and_short_thought():
    outcome = _agent().ask("пррывет еак лела")
    assert outcome["final"] == "Привет как дела.\nИсправил: пррывет -> привет, еак -> как, лела -> дела."
    assert any(t.startswith("Услышал:") for t in outcome["thoughts"])
    assert all("первая буква" not in t for t in outcome["thoughts"])
