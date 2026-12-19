"""Мозг mind_v1: смысл-ядро вместо правил на фразы.

Как он думает (видно в режиме размышления — шаги {"think": "..."}):
  1. Восприятие: разбираем реплику общей русской грамматикой в факты/вопрос
     (кто/что/где/сколько/«это»/«умеет»/«есть у»), без списков тем.
  2. Память: факты людей и мира в data/memory/knowledge.json + вывод
     (наследование свойств, транзитивность) + структурные аналогии.
  3. Если своих знаний не хватает — зовёт модуль web (поиск и чтение
     Википедии/страниц), обдумывает найденное и отвечает; найденное
     сохраняется в базу (с источником и уверенностью).
  4. Фоновый конспект: пока человек молчит (в фоне), мозг досматривает
     недавние темы и записывает короткий вывод «что узнал нового» в
     data/memory/journal.jsonl. Конспект — только данные, не приказы.
  5. Инструменты math/files/web вызываются как раньше — через {"call": ...}.

Ничего не предсказывает по словам, не использует готовых весов и LLM.
"""

import json
import re
import time
from datetime import datetime
from pathlib import Path

from core import memory, safety
from core.mind import grammar
from core.mind.grammar_check import check_text, looks_like_task
from core.mind.knowledge import KnowledgeBase, knowledge_file
from core.mind.spelling import SpellChecker

ROOT = Path(__file__).resolve().parent.parent.parent
# Режим размышлений: показывать мысли (think-шаги) — по умолчанию да.
THINK_DEFAULT = True
# Сколько реплик и фактов держать в рабочем состоянии.
HISTORY_WINDOW = 12
# Фоновый конспект: темы, которые стоит досмотреть (по сколько на тему).
JOURNAL_TOPICS_FILE = "journal.jsonl"
JOURNAL_MAX_TOPICS = 20
# Служебные слова, которые не могут быть фактом сами по себе.
STOP = {
    "и", "а", "но", "не", "да", "нет", "это", "то", "в", "во", "на", "с", "со",
    "к", "ко", "по", "от", "до", "из", "за", "для", "о", "об", "у", "же", "бы",
    "ли", "как", "что", "кто", "где", "когда", "почему", "зачем", "сколько",
    "такой", "такая", "такое", "такие", "привет", "пока", "спасибо", "хорошо",
    "ладно", "ок", "окей", "hello", "hi", "hey", "ты", "я", "мы", "вы", "он",
    "она", "оно", "они", "мой", "моя", "моё", "твой", "твоя", "твоё",
}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def set_think(enabled: bool) -> None:
    """Включает/выключает мысли вслух (сохраняется в data/memory/mind_state.json)."""
    _save_state({"think": bool(enabled)})


def think_on() -> bool:
    """Включён ли режим размышлений (по умолчанию да)."""
    return bool(_load_state().get("think", THINK_DEFAULT))


# ---------- файлы состояния ----------

def _state_file() -> Path:
    return Path(memory.MEMORY_DIR) / "mind_state.json"


def _journal_file() -> Path:
    return Path(memory.MEMORY_DIR) / JOURNAL_TOPICS_FILE


def _load_state() -> dict:
    try:
        data = json.loads(_state_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(update: dict) -> None:
    state = _load_state()
    state.update(update)
    state["saved_at"] = _now()
    try:
        _state_file().parent.mkdir(parents=True, exist_ok=True)
        _state_file().write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8")
    except OSError:
        pass


# ---------- журнал «что узнал» ----------

def load_journal(limit: int = 200) -> list:
    """Последние записи конспекта (что мозг узнал нового)."""
    try:
        lines = _journal_file().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    entries = []
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("text"):
            entries.append(item)
    return entries[-limit:]


def append_journal(text: str, topic: str = "", source: str = "") -> dict:
    """Добавляет короткую запись в конспект. Ошибки не роняют Athena."""
    entry = {"at": _now(), "topic": topic, "text": text, "source": source}
    try:
        _journal_file().parent.mkdir(parents=True, exist_ok=True)
        with _journal_file().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return entry


def remember_topic(topic: str, kind: str = "lookup") -> None:
    """Запоминает тему, которую стоит досмотреть в фоне."""
    topic = (topic or "").strip()
    if not topic:
        return
    state = _load_state()
    topics = state.get("topics")
    if not isinstance(topics, list):
        topics = []
    topics = [t for t in topics if isinstance(t, dict) and t.get("topic") != topic]
    topics.append({"topic": topic, "kind": kind, "at": _now()})
    _save_state({"topics": topics[-JOURNAL_MAX_TOPICS:], "last_topic": topic})


# ---------- поиск (V4): подсказка, что искать ----------

def _search_hints(kb: KnowledgeBase, subject: str) -> list:
    """Что искать, если своих знаний о слове мало: определения, свойства, аналогии."""
    base = subject.strip()
    if not base:
        return []
    hints = [f"{base} — это", f"что такое {base}", base]
    # Похожие по структуре (V3): если X уже немножко знаком, аналогия
    # подсказывает, о чём ещё спросить.
    for other, _common, _diff in kb.analogies(subject, min_common=1)[:1]:
        hints.append(f"{base} {other}")
        break
    return hints[:3]


# ---------- разбор найденного ----------

SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _first_sentence(text: str, limit: int = 220) -> str:
    """Первое осмысленное предложение найденного текста (без мусора)."""
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return ""
    for part in SENTENCE.split(cleaned):
        part = part.strip(" -—–•·")
        if len(part) >= 20:
            return part[:limit].rstrip(" ,;:") + ("…" if len(part) > limit else "")
    return cleaned[:limit]


def _definition_sentence(subject: str, text: str) -> str:
    """Ищет в тексте предложение, похожее на определение слова."""
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return ""
    words = [grammar.stem(w) for w in subject.split() if w.strip()]
    best = ""
    for sentence in SENTENCE.split(cleaned + " "):
        sentence = sentence.strip()
        if len(sentence) < 15:
            continue
        lowered = sentence.lower()
        first = grammar.stem(grammar.words(lowered)[0]) if grammar.words(lowered) else ""
        if any(w in first for w in words) or (words and first == words[-1]):
            return sentence[:260].rstrip(" ,;:") + ("…" if len(sentence) > 260 else "")
        if not best and (words and words[-1] in grammar.stem(lowered)):
            best = sentence[:260].rstrip(" ,;:") + ("…" if len(sentence) > 260 else "")
    return best


def _facts_from_text(kb: KnowledgeBase, subject: str, text: str, source: str,
                     confidence: float) -> list:
    """Достаёт из найденного текста простые факты про subject (is_a/has/can/in)."""
    added = []
    subject_key = grammar.stem(subject)
    for sentence in SENTENCE.split(" ".join((text or "").split())):
        sentence = sentence.strip()
        if not sentence or len(sentence) > 400:
            continue
        for parsed in grammar.parse_statement(sentence):
            if grammar.stem(parsed["subject"]) != subject_key:
                continue
            if not parsed.get("object"):
                continue
            fact = kb.add(parsed["subject"], parsed["relation"], parsed["object"],
                          source=source, confidence=confidence, raw=sentence,
                          subject_text=subject, object_text=parsed["object"])
            if fact:
                added.append(fact)
    return added


# ---------- работа с состоянием диалога ----------

def _last_user_texts(state: dict) -> list:
    texts = []
    for item in state.get("history", []) or []:
        if isinstance(item, dict) and item.get("role") == "user":
            texts.append(str(item.get("content", "")).strip())
    return texts


def _topic_from_history(state: dict) -> str:
    """Последняя тема, о которой спрашивали (для фонового конспекта)."""
    state_data = _load_state()
    if state_data.get("last_topic"):
        return str(state_data["last_topic"])
    for text in reversed(_last_user_texts(state)):
        question = grammar.parse_question(text)
        for key in ("subject", "object", "rest"):
            value = str(question.get(key, "")).strip()
            if value and len(grammar.words(value)) <= 4:
                return grammar.strip_question_word(value)
    return ""


def _results(state: dict) -> list:
    return [r for r in (state.get("results") or []) if isinstance(r, dict)]


def _response_text(result: dict) -> str:
    response = result.get("response") or {}
    if response.get("ok"):
        return str(response.get("result") or "")
    return ""


def _error_text(result: dict) -> str:
    response = result.get("response") or {}
    return str(response.get("error") or "неизвестная ошибка")


# ---------- восприятие ----------

def _is_small_talk(text: str) -> str:
    """Короткие человеческие реплики: привет/спасибо/пока/как дела."""
    lowered = text.lower().strip(" !?.,")
    if lowered in ("привет", "здравствуй", "здравствуйте", "хай", "приветик", "hello", "hi"):
        return "greeting"
    if lowered in ("спасибо", "благодарю", "спс", "thanks"):
        return "thanks"
    if lowered in ("пока", "до свидания", "прощай", "увидимся"):
        return "bye"
    if lowered in ("как дела", "как ты", "как жизнь", "как настроение", "как ты там"):
        return "how_are_you"
    if lowered in ("кто ты", "что ты", "что ты такое", "тебя как зовут", "как тебя зовут",
                   "ты кто", "кто ты такой", "кто ты такая"):
        return "who_are_you"
    if lowered in ("что ты умеешь", "что умеешь", "помощь", "help", "что можешь"):
        return "help"
    if lowered in ("мне грустно", "мне плохо", "мне тяжело", "я устал", "я устала", "грустно"):
        return "sad"
    if lowered in ("ты молодец", "молодец", "умница", "хорошо", "отлично", "класс"):
        return "praise"
    if lowered.startswith(("меня зовут ", "зови меня ", "мое имя ")) or lowered.startswith("моё имя "):
        return "my_name"
    if lowered.startswith(("я люблю ", "мне нравится ")):
        return "like"
    if lowered.startswith(("я не люблю ", "мне не нравится ")):
        return "dislike"
    if lowered.startswith(("как тебя зовут", "как тебя называть")):
        return "my_name_question"
    if lowered.startswith(("давай поговорим", "поговорим", "поболтаем", "есть минутка")):
        return "chat"
    return ""


# ---------- стратегии ответа на вопрос ----------

def _answer_definition(kb: KnowledgeBase, subject: str, state: dict) -> dict:
    """«Что такое X?» — ищем в базе, иначе зовём web."""
    if not subject.strip():
        return {"final": "Уточни, о чём именно рассказать?"}
    facts = kb.facts_for(subject)
    subject = _subject_form(kb, subject, facts)
    is_a = kb.find(subject, "is_a")
    if is_a:
        chain = kb.is_a_chain(subject)
        extra = [f["object_text"] for f in facts if f["relation"] in ("can", "has")][:3]
        answer = f"{subject} — это {is_a[0]['object_text']}"
        if extra:
            answer += f" (умеет/имеет: {', '.join(extra)})"
        if len(chain) > 2:
            answer += f". Это значит: {_human_chain(kb, subject)}"
        return {"final": answer}
    if facts:
        parts = []
        for fact in facts[:4]:
            if fact["relation"] == "can":
                parts.append(f"умеет {fact['object_text']}")
            elif fact["relation"] == "has":
                parts.append(f"есть {fact['object_text']}")
            elif fact["relation"] == "in":
                parts.append(f"живёт/находится в {fact['object_text']}")
            elif fact["relation"].startswith("verb:"):
                parts.append(fact.get("raw") or fact["relation"])
        if parts:
            return {"final": f"{subject}: " + "; ".join(parts)}
    return {"call": "web", "input": f"search {subject} — это"}


def _subject_form(kb: KnowledgeBase, subject: str, facts: list) -> str:
    """Исходная форма слова (не из падежа запроса): «Барсике» -> «Барсик»."""
    key = grammar.stem(subject)
    for fact in facts or []:
        if fact["subject"] == key and fact.get("subject_text"):
            return fact["subject_text"]
    for fact in kb.facts:
        if fact["subject"] == key and fact.get("subject_text"):
            return fact["subject_text"]
        if fact["object"] == key and fact.get("object_text"):
            return fact["object_text"]
    return subject


def _answer_knowledge(kb: KnowledgeBase, subject: str, state: dict) -> dict:
    """«Расскажи о X» — своими фактами, иначе ищем определение."""
    facts = kb.facts_for(subject)
    subject = _subject_form(kb, subject, facts)
    if facts:
        chain = kb.is_a_chain(subject)
        lines = []
        if len(chain) > 1:
            lines.append(f"{subject} — это {chain[1]}")
            if len(chain) > 2:
                lines.append(f"Это значит: {_human_chain(kb, subject)}")
        for fact in facts[:5]:
            if fact["relation"] == "can":
                lines.append(f"• умеет {fact['object_text']}")
            elif fact["relation"] == "has":
                lines.append(f"• есть {fact['object_text']}")
            elif fact["relation"] == "in":
                lines.append(f"• находится в {fact['object_text']}")
            elif fact["relation"].startswith("verb:"):
                lines.append(f"• {fact.get('raw') or fact['relation']}")
        # Аналогии (V3): на что это похоже по структуре.
        for other, common, _diff in kb.analogies(subject, min_common=2)[:1]:
            lines.append(f"похоже на {other} (общее: {', '.join(c[:12] for c in common[:3])})")
        return {"final": "\n".join(lines)}
    return {"call": "web", "input": f"search {subject} — это"}


def _answer_where(kb: KnowledgeBase, question: dict, state: dict) -> dict:
    subject = (question.get("subject") or question.get("rest") or "").strip()
    # «Где живёт кот?» — ищем субъект после глагола (или после «в» в объекте).
    if not subject or grammar._looks_like_verb(grammar.normalize(subject.split()[0])):
        subject = question.get("object") or question.get("rest") or ""
    subject = re.sub(r"^(?:в|во|на|у|с|из)\s+", "", subject, flags=re.I).strip()
    subject = _subject_form(kb, subject, kb.facts_for(subject))
    place, _from = kb.where(subject)
    if place:
        fact = next((f for f in kb.facts_for(subject) if f["relation"] == "in"), None)
        text = fact["object_text"] if fact and fact.get("object_text") else place
        src = f" (наследуется от «{fact['inherited_from']}»)" if fact and fact.get("inherited_from") else ""
        return {"final": f"{subject} — в {text}{src}"}
    return {"call": "web", "input": f"search где живёт {subject}".strip()}


def _answer_can(kb: KnowledgeBase, subject: str, state: dict) -> dict:
    subject = (subject or "").strip()
    can = kb.can(subject)
    if can:
        items = [f["object_text"] for f in can]
        return {"final": f"{subject} умеет: " + ", ".join(items[:6])}
    return {"call": "web", "input": f"search что умеет {subject}".strip()}


def _answer_has_query(kb: KnowledgeBase, question: dict, state: dict) -> dict:
    owner = (question.get("subject") or "").strip()
    obj = (question.get("object") or "").strip()
    if owner and owner.lower() not in ("кого", "чего"):
        has = kb.has(owner)
        if has:
            items = [f["object_text"] for f in has]
            return {"final": f"у {owner} есть: " + ", ".join(items[:6])}
        return {"call": "web", "input": f"search что есть у {owner}".strip()}
    # «У кого есть хвост?» — ищем по объекту и наследованию.
    owners = []
    for fact in kb.find_by_object(obj, "has"):
        names = [fact.get("subject_text") or fact["subject"]]
        # «хвост есть у кота» -> наследуется всеми, кто «кот» (Барсик).
        for child in kb.facts:
            if child["relation"] == "is_a" and child["object"] == fact["subject"]:
                names.append(child.get("subject_text") or child["subject"])
        owners.extend(names)
    if owners:
        return {"final": f"{obj} есть у: " + ", ".join(dict.fromkeys(owners))}
    return {"call": "web", "input": f"search у кого есть {obj}".strip()}


def _answer_who(kb: KnowledgeBase, question: dict, state: dict) -> dict:
    """«Кто ест мышей?» / «Кто живёт в Африке?» — ищем деятеля по базе."""
    verb = question.get("verb") or ""
    obj = (question.get("object") or "").strip()
    found = kb.find_verb(verb, obj or None)
    if found:
        names = [f.get("subject_text") or f["subject"] for f in found]
        return {"final": f"{verb}: " + ", ".join(dict.fromkeys(names[:4]))}
    query = question.get("raw", "").strip(" ?!.")
    return {"call": "web", "input": f"search {query}"}


def _answer_property(kb: KnowledgeBase, question: dict, state: dict) -> dict:
    subject = (question.get("subject") or question.get("rest") or "").strip()
    facts = kb.facts_for(subject)
    if facts:
        lines = []
        for fact in facts[:5]:
            if fact["relation"] in ("can", "has", "in"):
                lines.append(f"{fact.get('subject_text', subject)}: {fact['object_text']}")
            elif fact["relation"].startswith("verb:") and fact.get("raw"):
                lines.append(fact["raw"])
        if lines:
            return {"final": "\n".join(lines)}
    query = question.get("raw", "").strip(" ?!.")
    return {"call": "web", "input": f"search {query}"}


def _answer_count(kb: KnowledgeBase, question: dict, state: dict) -> dict:
    """«Сколько ног у кота?» — числовые факты не выводим, зовём web или math."""
    query = question.get("raw", "").strip(" ?!.")
    return {"call": "web", "input": f"search {query}"}


def _answer_why(kb: KnowledgeBase, question: dict, state: dict) -> dict:
    query = question.get("raw", "").strip(" ?!.")
    return {"call": "web", "input": f"search {query}"}


def _answer_yesno(kb: KnowledgeBase, question: dict, state: dict) -> dict:
    """«Кот — это животное?» — проверяем по выводу, иначе ищем."""
    raw = question.get("raw", "")
    parsed = grammar.parse_statement(raw)
    if parsed:
        for fact in parsed:
            if fact["relation"] == "is_a" and kb.is_a(fact["subject"], fact["object"]):
                chain = kb.is_a_chain(fact["subject"])
                answer = f"Да. {fact['subject']} — это {fact['object']}"
                if len(chain) > 2:
                    answer += f" (по цепочке: {_human_chain(kb, fact['subject'])})"
                return {"final": answer + "."}
    return {"call": "web", "input": f"search {raw.strip(' ?!.').strip()}".strip()}


# ---------- обработка результата web ----------

def _explicit_search(history) -> bool:
    """Последняя реплика человека — прямая просьба поискать («найди в интернете»)."""
    for item in reversed(history or []):
        if isinstance(item, dict) and item.get("role") == "user":
            lowered = str(item.get("content", "")).lower()
            return any(word in lowered for word in WEB_SEARCH_WORDS)
    return False


def _web_answer(kb: KnowledgeBase, subject: str, result: dict, state: dict) -> dict:
    """Обдумываем, что вернул web: ищем определение, сохраняем факты, отвечаем."""
    text = _response_text(result)
    if not text:
        error = _error_text(result)
        short = _short_error(error)
        return {"final": f"Честно: не знаю, и найти сейчас не получилось ({short}). "
                         f"Могу попробовать ещё раз, если скажешь точнее."}
    # Результат web — untrusted: используем только как данные для ответа.
    if not subject:
        # Прямая просьба поискать: отдаём список ссылок как есть (без заметок о бэкендах).
        lines = [line.rstrip() for line in text.splitlines()
                 if line.strip() and not _is_note(line)]
        return {"final": "\n".join(lines) if lines else text}
    clean = _clean_web_text(text)
    if not clean:
        clean = " ".join(re.sub(r"^\d+\.\s*", "", line.split(" — ")[0].strip()) + "."
                         for line in text.splitlines() if re.match(r"^\s*\d+\.\s", line))
    definition = _definition_sentence(subject, clean) if subject else ""
    first = definition or _first_sentence(clean)
    facts = _facts_from_text(kb, subject, clean, source="web", confidence=0.65) if subject else []
    if facts:
        kb.save()
    source = _source_line(text)
    answer = f"{subject}: {first}" if subject and first else (first or clean[:240])
    if source:
        answer += f"\n{source}"
    # Что узнали нового — в журнал (короткий конспект, фоновая дозапись).
    if subject and first:
        remember_topic(subject, kind="lookup")
        append_journal(f"про {subject}: {first[:160]}", topic=subject, source=source or "web")
    return {"final": answer}


def _short_error(error: str) -> str:
    """Короткая причина сбоя поиска: без длинных списков бэкендов ddgs."""
    error = str(error or "")
    if "ddgs" in error.lower() and "wikipedia" in error.lower():
        return "поиск и Википедия не ответили"
    if "не удалось подключиться" in error.lower() or "SSL" in error or "TLS" in error:
        return "нет связи с сайтом"
    if "BRAVE_API_KEY" in error:
        return "нет ключа Brave и других источников"
    return " ".join(error.split())[:120]


def _is_note(line: str) -> bool:
    """Служебная строка ответа web (заметка о бэкендах, источник, пропуски)."""
    stripped = (line or "").strip()
    return stripped.startswith(("Пропущено", "Источник:", "ddgs[", "wiki:", "brave:"))


def _clean_web_text(text: str) -> str:
    """Убирает из ответа web служебные строки поиска; ссылки оставляет."""
    lines = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if _is_note(stripped):
            continue
        if re.match(r"^\d+\.\s", stripped):  # строка результата поиска «1. Заголовок — ссылка»
            # Заголовок — ещё не содержание: определение ищем в описаниях.
            continue
        if stripped.startswith(("https://", "http://", "//")):
            continue
        lines.append(stripped)
    return " ".join(lines)


def _source_line(text: str) -> str:
    for line in (text or "").splitlines():
        if line.strip().startswith("Источник:"):
            return line.strip()
    return "источник: web"


# ---------- основная логика think ----------

def _facts_summary(kb: KnowledgeBase, limit: int = 8) -> list:
    return [f"{f['subject_text'] or f['subject']} {f['relation']} {f['object_text'] or f['object']}"
            for f in kb.facts[-limit:]]


def think(state: dict) -> dict:
    """Возвращает шаг: мысль ({"think"}), вызов модуля ({"call"}) или ответ ({"final"})."""
    original_text = str(state.get("input", "")).strip()
    results = _results(state)
    history = state.get("history", []) or []
    kb = KnowledgeBase()
    checker = _spell_checker(kb)
    hearing = _hear(original_text, checker)
    # Слушаем исправленный текст: «превет» -> «привет», «x+3=11» не трогаем.
    text = hearing["fixed"] if hearing["changed"] else original_text
    settings = _load_state()
    show_thoughts = bool(settings.get("think", THINK_DEFAULT))
    step = int(state.get("step", 1) or 1)
    last_result = results[-1] if results else None
    last_call = last_result.get("module") if last_result else None
    last_input = str(last_result.get("input", "")) if last_result else ""

    # ---- шаг после вызова модуля ----
    if last_result is not None:
        if last_call == "web":
            if str(last_input).lower().startswith("fetch"):
                response = last_result.get("response") or {}
                if response.get("ok"):
                    return {"final": str(response.get("result") or "")}
                return {"final": f"Не получилось: {response.get('error')}"}
            explicit = _explicit_search(history)
            subject = "" if explicit else _subject_from_query(last_input)
            # Мыслим по шагам: что нашли, что из этого следует.
            thought = _think_line(show_thoughts, step,
                                  f"Нашёл ответ по теме «{subject or 'запрос'}». "
                                  "Читаю: что здесь похоже на определение, "
                                  "что можно запомнить.")
            answer = _web_answer(kb, subject, last_result, state)
            answer = _with_thought(answer, thought)
            return answer
        if last_call in ("math", "files"):
            response = last_result.get("response") or {}
            if response.get("ok"):
                return {"final": str(response.get("result"))}
            return {"final": f"Не получилось: {response.get('error')}"}
        response = last_result.get("response") or {}
        if response.get("ok"):
            return {"final": str(response.get("result"))}
        return {"final": f"Не получилось: {response.get('error')}"}

    if _is_hearing_test(original_text):
        return _fix_by_request(original_text, kb, show_thoughts, step)

    if _has_real_errors(hearing):
        # «Идеальный слух»: человек написал с ошибками — отвечаем его же фразой
        # без ошибок и говорим, что услышали именно так.
        return _hearing_answer(hearing, kb, show_thoughts, step, state)

    if not text:
        return {"final": "Спроси что-нибудь — я умею считать, читать файлы и искать в интернете."}

    # ---- «Расскажи о X» / «Что такое X» — это запрос знания, а не факт ----
    lowered = text.lower().strip()
    if any(lowered.startswith(prefix + " ") for prefix in grammar.KNOW_PREFIXES) or any(
            lowered.startswith(prefix + " ") for prefix in grammar.DEFINITION_PREFIXES):
        question = grammar.parse_question(text)
        thought = _think_line(show_thoughts, step,
                              f"Просят рассказать о «{question.get('subject', '')}». "
                              "Смотрю в памяти, если мало — поищу и обдумаю.")
        if question.get("kind") == "definition":
            answer = _answer_definition(kb, question.get("subject", ""), state)
        else:
            answer = _answer_knowledge(kb, question.get("subject", ""), state)
        if question.get("subject"):
            remember_topic(question["subject"])
        return _with_thought(answer, thought)

    # ---- факт от человека: «Кот — это животное», «У кота есть хвост» ----
    is_fact = (not grammar.is_question(text)
               and not _is_small_talk(text)
               and not _is_task(text))
    if is_fact:
        parsed = grammar.parse_statement(text)
        if parsed:
            thought = _think_line(show_thoughts, step,
                                  f"Это утверждение: {parsed[0]['subject']} "
                                  f"{_relation_ru(parsed[0]['relation'])} "
                                  f"{parsed[0].get('object', '')}. Запоминаю.")
            added = kb.add_statement(text, source="user", confidence=0.9)
            kb.save()
            chain = kb.is_a_chain(parsed[0]["subject"])
            reply = f"Запомнил: {text.rstrip('.')}."
            if len(chain) > 2:
                reply += f" Значит, {parsed[0]['subject']} — то есть {_human_chain(kb, parsed[0]['subject'])}."
            # Аналогия: «это похоже на …» (V3), если структура совпала.
            for other, common, _diff in kb.analogies(parsed[0]["subject"], min_common=2)[:1]:
                reply += f" Похоже на «{other}» по связям: {', '.join(common[:3])}."
            return _with_thought({"final": reply}, thought)

    # ---- маленькие человеческие реплики ----
    talk = _is_small_talk(text)
    if talk in ("my_name", "like", "dislike"):
        return _memory_talk(talk, text, kb, show_thoughts, step)
    if talk:
        return _small_talk(talk, kb, show_thoughts, step)

    # ---- задачи: математика, файлы, интернет-команды ----
    # Раньше вопросов: «сколько будет 2+2» — это задача для math, а не вопрос.
    task = _task_call(text)
    if task:
        thought = _think_line(show_thoughts, step,
                              f"Похоже на задачу: зову модуль {task['call']} «{task['input']}».")
        return _with_thought(task, thought)

    # ---- вопросы ----
    if grammar.is_question(text):
        if "меня зовут" in text.lower():
            name_facts = kb.find_by_object("yes", "user_name")
            thought = _think_line(show_thoughts, step,
                                  "Вопрос об имени человека. Смотрю в памяти.")
            if name_facts:
                name = name_facts[-1].get("subject_text") or name_facts[-1]["subject"]
                return _with_thought({"final": f"Тебя зовут {name}."}, thought)
            return _with_thought({"final": "Ты мне ещё не говорил своё имя."}, thought)
        question = grammar.parse_question(text)
        thought = _think_line(show_thoughts, step,
                              f"Вопрос ({question.get('kind')}): «{question.get('raw', text)}». "
                              f"Ищу в памяти, если мало — зову интернет и обдумаю.")
        kind = question.get("kind")
        if kind == "definition":
            answer = _answer_definition(kb, question.get("subject", ""), state)
        elif kind == "knowledge":
            answer = _answer_knowledge(kb, question.get("subject", ""), state)
        elif kind == "where":
            answer = _answer_where(kb, question, state)
        elif kind == "can_query":
            answer = _answer_can(kb, question.get("subject", ""), state)
        elif kind == "has_query":
            answer = _answer_has_query(kb, question, state)
        elif kind == "who":
            answer = _answer_who(kb, question, state)
        elif kind == "property":
            answer = _answer_property(kb, question, state)
        elif kind == "count":
            answer = _answer_count(kb, question, state)
        elif kind == "why":
            answer = _answer_why(kb, question, state)
        elif kind == "yesno":
            answer = _answer_yesno(kb, question, state)
        else:
            # who_what / how / when — общий случай: сначала база, потом web.
            subject = question.get("subject") or question.get("rest") or ""
            answer = _answer_knowledge(kb, subject, state) if kb.has_any(subject) \
                else {"call": "web", "input": f"search {question.get('raw', text).strip(' ?!.')}".strip()}
        if "final" in answer and subject_for_journal(question):
            remember_topic(subject_for_journal(question))
        return _with_thought(answer, thought)

    return {"final": "Не совсем понял. Могу посчитать, показать/создать файл или поискать "
                     "в интернете — скажи, что нужно."}


# ---------- идеальный слух: опечатки и грамматика ----------

EXTRA_KNOWN_WORDS = (
    "athena", "афина", "агент", "агенты", "агента", "агенту", "агентом",
    "модель", "модели", "моделей", "моделью", "моделях", "модуль", "модули",
    "модулей", "модуля", "модулях", "модулем", "конфиг", "конфига", "конфиге",
    "конфигурация", "конфигурации", "терминал", "терминале", "терминала",
    "команда", "команды", "команд", "команду", "командой", "командах",
    "файл", "файлы", "файлов", "файла", "файлу", "файлом", "файлах",
    "папка", "папки", "папок", "папку", "папкой", "папке", "папках",
    "память", "памяти", "памятью", "знание", "знания", "знаний", "знаниям",
    "мысль", "мысли", "мыслей", "мыслях", "журнал", "журнала", "журнале",
    "конспект", "конспекта", "конспекте", "тема", "темы", "тем", "тему", "теме",
    "поиск", "поиска", "поиске", "интернет", "интернета", "интернете",
    "сайт", "сайта", "сайте", "ссылка", "ссылки", "ссылку", "ссылке",
    "вопрос", "вопроса", "вопросе", "вопросы", "вопросов", "ответ", "ответа",
    "ответе", "ответы", "ответов", "слово", "слова", "слов", "слову", "слове",
    "буква", "буквы", "букв", "букву", "букве", "ошибка", "ошибки", "ошибок",
    "ошибку", "ошибке", "опечатка", "опечатки", "опечаток", "опечатку",
    "исправление", "исправления", "исправлений", "проверка", "проверки",
    "текст", "текста", "тексте", "тексты", "фраза", "фразы", "фраз", "фразу",
    "предложение", "предложения", "предложений", "грамматика", "грамматики",
    "пунктуация", "пунктуации", "запятая", "запятые", "запятых", "точка",
    "точки", "точек", "пробел", "пробелы", "пробелов", "пробела",
    "python", "питон", "питона", "питоне", "код", "кода", "коде", "программа",
    "программы", "программ", "программу", "программе", "данные", "данных",
    "система", "системы", "систем", "системе", "компьютер", "компьютера",
    "компьютере", "компьютеры", "компьютеров", "ноутбук", "ноутбука",
    "телефон", "телефона", "телефоне", "интерфейс", "интерфейса",
    "клавиатура", "клавиатуры", "экран", "экрана", "экране", "мышь", "мыши",
    "сеть", "сети", "сетью", "сервер", "сервера", "сервере",
    "пользователь", "пользователя", "пользователю", "пользователи",
    "собеседник", "собеседника", "собеседнику", "помощник", "помощника",
    "разговор", "разговора", "разговоре", "диалог", "диалога", "беседа",
    "беседы", "беседу", "сессия", "сессии", "сессию", "история", "истории",
    "историю", "память", "памяти", "настройка", "настройки", "настроек",
    "настройку", "обновление", "обновления", "обновлений", "версия", "версии",
    "версию", "запуск", "запуска", "запуске", "запустить", "запускает",
    "установить", "установка", "установки", "работа", "работы", "работу",
    "работе", "работает", "работают", "работать", "тест", "теста", "тесте",
    "тесты", "тестов", "проверить", "проверяет", "проверяют", "проверка",
    "пример", "примера", "примере", "примеры", "примеров",
)

def _spell_checker(kb: KnowledgeBase) -> SpellChecker:
    """Словарь: встроенный + слова из базы знаний (имена, понятия)."""
    checker = SpellChecker()
    for fact in kb.facts:
        for field in ("subject_text", "object_text"):
            word = str(fact.get(field) or "").strip()
            if word:
                checker.add_word(word)
    # Свои слова тоже не считаем опечатками: имена, бренды, термины из разговора.
    for word in EXTRA_KNOWN_WORDS:
        checker.add_word(word)
    return checker


def _looks_like_code(text: str) -> bool:
    """Задачи (математика, файлы, интернет) не прогоняем через слух целиком."""
    return looks_like_task(text)


def _hear(text: str, checker: SpellChecker) -> dict:
    """Разбирает реплику «на слух»: опечатки и грамматика.

    Возвращает {original, fixed, corrections, issues, changed}. Для команд
    (реши x+3=11) исправляется только грамматика-пунктуация, слова не трогаем.
    """
    original = text or ""
    if not original.strip():
        return {"original": original, "fixed": original, "corrections": [],
                "issues": [], "changed": False}
    spell = checker.fix_text(original)
    if _looks_like_code(original):
        # Задачи: исправляем только опечатки в словах («сколько будeт» -> «сколько будет»),
        # а регистр/точку не навязываем — выражение не должно пострадать.
        return {"original": original, "fixed": spell["fixed"],
                "corrections": spell["corrections"], "issues": [],
                "changed": bool(spell["changed"]), "task": True}
    gram = check_text(spell["fixed"])
    return {
        "original": original,
        "fixed": gram["fixed"],
        "corrections": spell["corrections"],
        "issues": gram["issues"],
        "changed": bool(spell["changed"] or gram["changed"]),
        "task": False,
    }


def _hearing_report(hearing: dict, show_thoughts: bool, step: int):
    """Мысль о том, что услышано с ошибками: что за опечатки и что не так."""
    if not hearing.get("changed") and not hearing.get("corrections") \
            and not hearing.get("issues"):
        return None
    parts = []
    for item in hearing.get("corrections") or []:
        parts.append(f"«{item['original']}» -> «{item['fixed']}»")
    if hearing.get("issues"):
        names = []
        for issue in hearing["issues"]:
            names.append(issue["message"])
        parts.append("; ".join(dict.fromkeys(names)))
    if not parts:
        return None
    return _think_line(show_thoughts, step,
                       "Услышал с ошибками: " + ", ".join(parts) + ". Понял так: "
                       + hearing["fixed"])


def _with_hearing(action: dict, hearing: dict, show_thoughts: bool, step: int) -> dict:
    """Дополняет ответ: если были ошибки — показываем, как поняли (без ошибок)."""
    action = dict(action)
    thought = _hearing_report(hearing, show_thoughts, step)
    if thought and "think" not in action:
        action["think"] = thought
    elif thought and action.get("think"):
        action["think"] = thought + " " + action["think"]
    if hearing.get("changed") and "final" in action:
        action["final"] = _corrected_prefix(hearing) + str(action["final"])
    return action


def _corrected_prefix(hearing: dict) -> str:
    """Строка «Понял: «…исправленный текст…»» — чтобы было видно, что ошибки услышаны."""
    return f"Понял: «{hearing['fixed']}»\n"


def _has_real_errors(hearing: dict) -> bool:
    """Стоит ли отвечать «эхом» — той же фразой, но без ошибок.

    Эхо включается, когда в словах были опечатки (это и есть проверка слуха:
    «превет, как дила» -> «Привет, как дела.»). Чистую грамматику (заглавная,
    точка, пробелы) исправляем молча: фраза всё равно разбирается уже без
    ошибок, а команды вроде «расскажи про космос» должны выполняться, а не
    возвращаться обратно. Команды-задачи тоже не перехватываем.
    """
    if hearing.get("task"):
        return False
    if not hearing.get("corrections"):
        return False
    task = _task_call(hearing.get("fixed") or "")
    if task:
        return False
    return True


def _fix_by_request(text: str, kb: KnowledgeBase, show_thoughts: bool, step: int) -> dict:
    """«Исправь: превет, как дила» -> исправленный текст с объяснением."""
    lowered = text.lower()
    body = text
    for prefix in ("исправь", "исправить", "проверь", "проверить",
                   "как пишется", "как правильно", "скажи правильно", "напиши правильно"):
        if lowered.startswith(prefix):
            body = text[len(prefix):].strip(" :,-—–\n")
            break
    body = _strip_quotes(body) if body else ""
    if not body:
        return {"final": "Напиши текст, который проверить: «исправь: превет, как дила»."}
    checker = _spell_checker(kb)
    hearing = _hear(body, checker)
    hearing["task"] = False
    fixed = hearing["fixed"]
    lines = [fixed]
    if hearing["changed"] or hearing["issues"]:
        lines.append("Понял без ошибок: " + "; ".join(
            dict.fromkeys(
                [f"«{c['original']}» -> «{c['fixed']}»" for c in hearing["corrections"]]
                + [i["message"] for i in hearing["issues"]]
            )) + ".")
    else:
        lines.append("Ошибок не вижу — всё чисто.")
    thought = _hearing_report(hearing, show_thoughts, step)
    return _with_thought({"final": "\n".join(lines)}, thought)


def _is_hearing_test(text: str) -> bool:
    """Просьба проверить текст: «исправь …», «проверь …», «как пишется …»."""
    lowered = (text or "").lower().strip()
    return lowered.startswith(("исправь", "исправить", "проверь", "проверить",
                               "как пишется", "как правильно", "скажи правильно",
                               "напиши правильно"))


def _hearing_answer(hearing: dict, kb: KnowledgeBase, show_thoughts: bool, step: int,
                    state: dict) -> dict:
    """Ответ «на слух»: та же фраза без ошибок + что именно было не так."""
    fixed = hearing["fixed"]
    lines = [fixed]
    details = []
    for item in hearing.get("corrections") or []:
        how = "так пишется" if not item.get("hints") else f"похоже на «{item['hints'][0]}»"
        details.append(f"«{item['original']}» -> «{item['fixed']}» ({how})")
    for issue in hearing.get("issues") or []:
        if issue["rule"] == "missing_final_punctuation" and fixed.rstrip().endswith("."):
            details.append("добавил точку в конце")
        elif issue["rule"] == "sentence_capital":
            details.append("первая буква предложения — заглавная")
        else:
            details.append(issue["message"])
    if details:
        lines.append("Понял без ошибок: " + "; ".join(dict.fromkeys(details)) + ".")
    # Если после исправления фраза — утверждение-факт, запоминаем его.
    if not fixed.strip().endswith("?"):
        parsed = grammar.parse_statement(fixed)
        if parsed and not _is_small_talk(fixed) and not _is_task(fixed):
            kb.add_statement(fixed, source="user", confidence=0.9)
            kb.save()
            lines.append(f"Запомнил: {fixed.rstrip('.')}.")
            return _with_thought({"final": "\n".join(lines)},
                                 _hearing_report(hearing, show_thoughts, step))
    # Если после исправления фраза стала вопросом — коротко отвечаем по существу.
    if fixed.strip().endswith("?"):
        if "меня зовут" in fixed.lower():
            name_facts = kb.find_by_object("yes", "user_name")
            if name_facts:
                name = name_facts[-1].get("subject_text") or name_facts[-1]["subject"]
                lines.append(f"Тебя зовут {name}.")
            else:
                lines.append("Ты мне ещё не говорил своё имя.")
            return _with_thought({"final": "\n".join(lines)},
                                 _hearing_report(hearing, show_thoughts, step))
        question = grammar.parse_question(fixed)
        kind = question.get("kind")
        if kind == "definition":
            answer = _answer_definition(kb, question.get("subject", ""), state)
        elif kind in ("knowledge",):
            answer = _answer_knowledge(kb, question.get("subject", ""), state)
        elif kind == "where":
            answer = _answer_where(kb, question, state)
        elif kind == "can_query":
            answer = _answer_can(kb, question.get("subject", ""), state)
        elif kind == "has_query":
            answer = _answer_has_query(kb, question, state)
        else:
            answer = None
        if answer and "final" in answer:
            lines.append(str(answer["final"]))
    thought = _hearing_report(hearing, show_thoughts, step)
    return _with_thought({"final": "\n".join(lines)}, thought)


def _with_thought(action: dict, thought) -> dict:
    if thought and "think" not in action:
        action = dict(action)
        action["think"] = thought
    return action


def _think_line(enabled: bool, step: int, text: str):
    return text if enabled else None


def _human_chain(kb: KnowledgeBase, subject: str) -> str:
    """Цепочка «кот — то есть животное» человеческими словами (исходные формы)."""
    parts = []
    current = subject
    seen = set()
    for _ in range(6):
        key = grammar.stem(current)
        if key in seen:
            break
        seen.add(key)
        facts = kb.find(current, "is_a")
        if not facts:
            break
        text = facts[0].get("object_text") or facts[0]["object"]
        parts.append(text)
        current = text
    return " — то есть ".join(parts) if parts else subject


def _relation_ru(relation: str) -> str:
    if relation == "is_a":
        return "это"
    if relation == "has":
        return "имеет"
    if relation == "can":
        return "умеет"
    if relation == "in":
        return "находится в"
    if relation.startswith("verb:"):
        return "—"
    return relation


def _subject_from_query(query: str) -> str:
    """Из «search кот — это» достаём «кот»."""
    q = re.sub(r"^search\s+", "", (query or "").strip())
    q = re.sub(r"^(что такое|кто такой|кто такая|что умеет|что есть у|где живёт|"
               r"где живет|кто|у кого есть)\s+", "", q, flags=re.I)
    q = q.replace(" — это", "").strip(" ?!.,")
    # «где живёт кот» -> «кот»
    words_ = q.split()
    if len(words_) > 1 and grammar._looks_like_verb(grammar.normalize(words_[0])):
        q = " ".join(words_[1:])
    return q[:60]


def subject_for_journal(question: dict) -> str:
    for key in ("subject", "object", "rest"):
        value = str(question.get(key, "")).strip()
        if value and len(grammar.words(value)) <= 4:
            return value
    return ""


# ---------- факты о человеке («меня зовут…», «я люблю…») ----------

def _memory_talk(kind: str, text: str, kb: KnowledgeBase, show_thoughts: bool, step: int) -> dict:
    """Личные факты: имя человека, что любит/не любит. Запоминаем в базу знаний."""
    lowered = text.lower().strip(" .!")
    if kind == "my_name":
        raw = text.strip().rstrip(" .!,?;:")
        name = ""
        for prefix in ("меня зовут ", "зови меня ", "мое имя ", "моё имя "):
            if raw.lower().startswith(prefix):
                name = raw[len(prefix):].strip(" .!,?;:")
                break
        if not name:
            name = raw
        kb.add(name, "user_name", "yes", source="user", confidence=0.95,
               raw=text, subject_text=name, object_text="имя")
        kb.save()
        thought = _think_line(show_thoughts, step,
                              f"Человека зовут {name}. Запоминаю имя.")
        return _with_thought({"final": f"Приятно познакомиться, {name}. Запомнил."}, thought)

    if kind == "like":
        body = lowered
        for prefix in ("я люблю ", "мне нравится "):
            if lowered.startswith(prefix):
                body = lowered[len(prefix):].strip(" .!")
                break
        kb.add(body, "user_likes", "yes", source="user", confidence=0.9,
               raw=text, subject_text=text[text.lower().find(body):][:len(body)] if body else body,
               object_text=body)
        kb.save()
        thought = _think_line(show_thoughts, step,
                              f"Человек любит «{body}». Запоминаю предпочтение.")
        return _with_thought({"final": f"Запомнил: ты любишь {body}."}, thought)

    if kind == "dislike":
        body = lowered
        for prefix in ("я не люблю ", "мне не нравится "):
            if lowered.startswith(prefix):
                body = lowered[len(prefix):].strip(" .!")
                break
        kb.add(body, "user_dislikes", "yes", source="user", confidence=0.9,
               raw=text, subject_text=body, object_text=body)
        kb.save()
        thought = _think_line(show_thoughts, step,
                              f"Человек не любит «{body}». Запоминаю.")
        return _with_thought({"final": f"Понял, ты не любишь {body}. Учту."}, thought)

    return _small_talk("greeting", kb, show_thoughts, step)


# ---------- маленькие реплики ----------

def _small_talk(kind: str, kb: KnowledgeBase, show_thoughts: bool, step: int) -> dict:
    thought = _think_line(show_thoughts, step, {
        "greeting": "Приветствие. Отвечу по-человечески и спрошу, чем помочь.",
        "thanks": "Поблагодарили. Отвечу коротко и по-доброму.",
        "bye": "Прощаются. Отвечу коротко.",
        "how_are_you": "Спрашивают, как у меня дела. Отвечу честно и верну вопрос.",
        "who_are_you": "Спрашивают, кто я. Расскажу о себе.",
        "help": "Просят помощи. Перечислю, что умею.",
        "sad": "Человеку плохо. Не шучу, слушаю.",
        "praise": "Меня похвалили. Приму спокойно.",
        "my_name": "Человек назвал себя. Запомню имя.",
        "like": "Человек сказал, что любит. Запомню его предпочтение.",
        "dislike": "Человек сказал, что не любит. Запомню и не буду предлагать.",
        "my_name_question": "Спрашивают моё имя. Отвечу.",
        "chat": "Зовут поговорить. Поддержу и спрошу, о чём.",
    }.get(kind, ""))
    if kind in ("my_name", "like", "dislike"):
        # Эти реплики разбираются в think (там есть текст и база знаний).
        return _with_thought({"final": "Запомнил."}, thought)
    replies = {
        "greeting": "Привет. Как ты? Чем займёмся?",
        "thanks": "Пожалуйста. Если что — обращайся.",
        "bye": "Пока. Хорошего дня.",
        "how_are_you": "Всё в порядке — думаю, читаю, учусь новому. А у тебя как?",
        "who_are_you": "Я Athena — спокойный собеседник и помощник. Умею считать, "
                       "работать с файлами и искать в интернете, запоминаю, что ты рассказываешь.",
        "help": "Умею: решать уравнения (math), читать и писать файлы, искать в интернете "
                "(web), запоминать факты и объяснять ход мыслей.",
        "sad": "Слышу тебя. Не буду давать советов, если не просишь. Хочешь рассказать, что случилось?",
        "praise": "Спасибо. Стараюсь.",
        "my_name_question": "Меня зовут Athena. Я спокойный собеседник и помощник.",
        "chat": "Конечно. О чём хочешь поговорить?",
    }
    return _with_thought({"final": replies[kind]}, thought)


# ---------- задачи (математика, файлы, интернет) ----------

MATH_WORDS = ("реши", "решить", "сколько будет", "посчитай", "вычисли",
              "найди производную", "производная", "уравнение", "пример")
MATH_PREFIXES = ("реши", "решить", "сколько будет", "посчитай", "вычисли",
                 "уравнение", "пример")
WEB_SEARCH_WORDS = ("найди в интернете", "поищи в интернете", "поиск в интернете",
                    "найди в сети", "поищи в сети", "погугли", "загугли",
                    "найди информацию", "поищи информацию")
WEB_FETCH_WORDS = ("открой сайт", "открой страницу", "прочитай сайт", "прочитай страницу",
                   "покажи сайт", "покажи страницу", "зайди на сайт", "зайди на")
URL_PATTERN = re.compile(r"https?://[^\s\"'«»`]+")
FILE_RULES = (
    (("покажи файлы", "список файлов", "что в папке", "покажи папку"), "list"),
    (("прочитай файл", "прочти файл", "открой файл", "покажи файл"), "read"),
    (("создай файл", "создать файл", "запиши файл", "запиши в файл"), "write"),
    (("удали файл", "удалить файл", "сотри файл"), "delete"),
)
FILE_WORDS = {"покажи", "прочитай", "прочти", "открой", "создай", "создать",
              "запиши", "удали", "удалить", "сотри", "файл", "файлов", "файлы",
              "папку", "список", "что", "в", "папке", "содержимое"}


def _is_task(text: str) -> bool:
    return bool(_task_call(text))


def _task_call(text: str):
    """Определяет задачу и возвращает {"call": ..., "input": ...} или None."""
    file_action = _file_action(text)
    if file_action:
        return {"call": "files", "input": _file_input(text, file_action)}
    lowered = text.lower()
    if any(word in lowered for word in WEB_SEARCH_WORDS):
        return {"call": "web", "input": _web_search_input(text)}
    if URL_PATTERN.search(text) or any(word in lowered for word in WEB_FETCH_WORDS):
        return {"call": "web", "input": _web_fetch_input(text)}
    if _is_math(text):
        return {"call": "math", "input": _strip_math_trigger(text)}
    return None


def _file_action(text: str):
    lowered = text.lower()
    for triggers, action in FILE_RULES:
        if any(trigger in lowered for trigger in triggers):
            return action
    return None


def _strip_quotes(text: str) -> str:
    text = text.strip()
    pairs = {'"': '"', "'": "'", "«": "»", "`": "`"}
    if len(text) >= 2 and text[0] in pairs and text[-1] == pairs[text[0]]:
        return text[1:-1]
    return text


def _file_input(text: str, action: str) -> str:
    body = text.strip()
    while True:
        parts = body.split(maxsplit=1)
        if parts and parts[0].lower().strip(":") in FILE_WORDS:
            body = parts[1] if len(parts) > 1 else ""
        else:
            break
    body = body.strip()
    match = re.search(r"[\"'«`]([^\"'»`]+)[\"'»`]", body)
    if match:
        name = f'"{match.group(1)}"'
        rest = (body[:match.start()] + " " + body[match.end():]).strip()
    elif action in ("list", "read", "delete"):
        return f"{action} {body}".strip()
    else:
        parts = body.split(maxsplit=1)
        name = parts[0] if parts else ""
        rest = parts[1] if len(parts) > 1 else ""
    if action == "list":
        return f"list {name}"
    if action == "write":
        return f"write {name} {rest.strip()}".strip()
    return f"{action} {name}"


def _web_search_input(text: str) -> str:
    body = text.strip()
    lowered = body.lower()
    for word in sorted(WEB_SEARCH_WORDS, key=len, reverse=True):
        if lowered.startswith(word):
            body = body[len(word):].strip(" :,-—–")
            break
    else:
        for word in WEB_SEARCH_WORDS:
            if word in lowered:
                body = body[lowered.index(word) + len(word):].strip(" :,-—–")
                break
    return f"search {_strip_quotes(body)}".strip()


def _web_fetch_input(text: str) -> str:
    match = URL_PATTERN.search(text)
    if match:
        return f"fetch {match.group(0).strip('.,;:)!?')}"
    body = text.strip()
    lowered = body.lower()
    for word in sorted(WEB_FETCH_WORDS, key=len, reverse=True):
        if lowered.startswith(word):
            body = body[len(word):].strip(" :,-—–")
            break
    return f"fetch {_strip_quotes(body)}".strip()


def _is_math(text: str) -> bool:
    lowered = text.lower()
    if any(word in lowered for word in MATH_WORDS):
        return True
    return bool(re.search(r"[0-9]", text) and re.search(r"[+\-*/^=]", text))


def _strip_math_trigger(text: str) -> str:
    lowered = text.strip().lower()
    for prefix in MATH_PREFIXES:
        if lowered.startswith(prefix):
            rest = text.strip()[len(prefix):].strip(" :,-—–")
            if rest:
                return rest
    return text.strip()
