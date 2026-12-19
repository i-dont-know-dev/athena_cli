"""Русская грамматика для смысл-ядра: фраза -> логическая форма.

Здесь нет списка тем и заученных фраз: только общие правила языка —
кто/что/где/когда/сколько, падежные окончания, связки «это», «умеет»,
«живёт в», «есть у». Поэтому работает на любых словах, а не на перечне
заготовленных ситуаций.
"""

import re

# Окончания существительных/прилагательных (от длинных к коротким).
NOUN_ENDINGS = (
    "иями", "ями", "ами", "иях", "ях", "ах", "иям", "ям", "ам", "ием", "ьем",
    "ого", "его", "ому", "ему", "ыми", "ими", "ею", "ою", "ей", "ой",
    "ий", "ый", "ая", "яя", "ое", "ее", "ые", "ие", "ую", "юю", "ым", "им",
    "ых", "их", "ом", "ем", "ов", "ев", "а", "я", "о", "е", "ы", "и", "у", "ю",
    "ь", "й",
)
# Окончания глаголов.
VERB_ENDINGS = (
    "ться", "ется", "ится", "ются", "ить", "еть", "ать", "ять", "уть",
    "ешь", "ишь", "ете", "ите", "ем", "им", "ут", "ют", "ат", "ят", "ет",
    "ёт", "ит", "ал", "ала", "али", "ила", "или", "ло", "ли", "ть",
)

PUNCT = re.compile(r"[^\w\s\-]")
SPACES = re.compile(r"\s+")

# Слова-вопросы и служебные слова.
QUESTION_WORDS = ("кто", "что", "где", "когда", "сколько", "какой", "какая",
                  "какое", "какие", "каков", "почему", "зачем", "как", "чей",
                  "чья", "чьё", "чьи", "куда", "откуда", "который", "какая")
DEFINITION_PREFIXES = ("что такое", "кто такой", "кто такая", "кто такие",
                       "что значит", "что означает", "объясни слово", "определение",
                       "расскажи что такое", "объясни что такое")
KNOW_PREFIXES = ("что ты знаешь о", "что известно о", "расскажи о", "расскажи про",
                 "расскажи мне о", "расскажи мне про", "что ты знаешь про",
                 "что можешь рассказать о", "что можешь рассказать про")
YES = ("да", "верно", "правильно", "именно так", "точно", "ага", "угу")
NO = ("нет", "неверно", "неправда", "не так", "ошибка")


def normalize(word: str) -> str:
    """Нижний регистр, ё -> е, без знаков по краям."""
    return (word or "").strip().strip(".,;:!?()«»\"'`").lower().replace("ё", "е")


def stem(word: str) -> str:
    """Основа существительного/прилагательного: «животным» и «животное» -> «животн»."""
    word = normalize(word)
    if len(word) <= 3:
        return word
    for ending in NOUN_ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[: -len(ending)]
    return word


def stem_verb(word: str) -> str:
    """Основа глагола: «умеет» и «умеют» -> «уме»."""
    word = normalize(word)
    if len(word) <= 3:
        return word
    for ending in VERB_ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 2:
            return word[: -len(ending)]
    if word.endswith("л") and len(word) > 3:
        return word[:-1]
    return word


def same(a: str, b: str) -> bool:
    """Одно ли это слово с точностью до окончания."""
    return stem(a) == stem(b)


def words(text: str) -> list:
    """Слова фразы в нормализованном виде."""
    text = PUNCT.sub(" ", (text or "").lower().replace("ё", "е"))
    return [w for w in SPACES.sub(" ", text).strip().split(" ") if w]


def is_question(text: str) -> bool:
    """Вопрос: есть «?» или начинается со слова-вопроса (кроме утверждений)."""
    raw = (text or "").strip()
    if raw.endswith("?"):
        return True
    first = words(raw)[:1]
    if first and first[0] in QUESTION_WORDS:
        return True
    return False


def split_clauses(text: str) -> list:
    """Делит фразу на простые части по точкам/запятым/« и »."""
    parts = re.split(r"[.;!?]+|,\s*(?:а|но|и)\s+|,\s+|(?:\s+и\s+)", text or "")
    return [p.strip() for p in parts if p.strip()]


# ---------- утверждения ----------

def _split_on(text: str, markers: tuple):
    """Ищет первый маркер в фразе: возвращает (лево, маркер, право) или None."""
    lowered = " " + text.lower().replace("ё", "е") + " "
    best = None
    for marker in markers:
        marker_norm = marker.replace("ё", "е")
        needle = " " + marker_norm + " "
        pos = lowered.find(needle)
        if pos == -1:
            continue
        if best is None or pos < best[0]:
            best = (pos, marker)
    if best is None:
        return None
    pos, marker = best
    # В lowered один лишний пробел в начале, поэтому pos — уже индекс в text.
    start = pos
    left = text[:start].strip(" ,;:-—–")
    right = text[start + len(marker):].strip(" ,;:-—–")
    return left, marker, right


def _clean_object(value: str) -> str:
    """Убирает служебные слова в начале дополнения: «это», «тоже», «в»."""
    value = value.strip(" ,;:-—–")
    for prefix in ("это ", "тоже ", "также ", "всегда ", "просто ", "именно "):
        if value.lower().startswith(prefix):
            value = value[len(prefix):].strip()
    return value


def parse_statement(text: str) -> list:
    """Разбирает утверждение в список фактов вида {subject, relation, object}.

    relation: is_a / has / can / in / verb:<основа> / is:<основа>.
    Понимает несколько частей через точку/запятую/«и».
    """
    facts = []
    for clause in split_clauses(text):
        for fact in _parse_clause(clause):
            if fact:
                facts.append(fact)
    return facts


def _parse_clause(clause: str) -> list:
    raw = clause.strip()
    if not raw:
        return []
    lowered = raw.lower().replace("ё", "е")

    # «У X есть Y» / «X имеет Y» -> has
    match = re.match(r"^(?:у\s+)(.+?)\s+есть\s+(.+)$", lowered)
    if match:
        return [{"subject": match.group(1).strip(), "relation": "has",
                 "object": match.group(2).strip(), "raw": raw}]
    match = re.match(r"^(.+?)\s+(?:имеет|имеют)\s+(.+)$", lowered)
    if match:
        return [{"subject": match.group(1).strip(), "relation": "has",
                 "object": match.group(2).strip(), "raw": raw}]

    # «X — это Y», «X это Y», «X является Y», «X — Y» -> is_a
    split = _split_on(raw, ("является", "—", "-", "это"))
    if split is not None and raw.count("—") <= 1 and split[1] != "—" or (
            split is not None and split[1] == "—" and _split_on(raw, ("—",)) is not None
            and raw.find("—") == raw.rfind("—")):
        left, marker, right = split
        right = _clean_object(right)
        if left and right and not right.lower().startswith("не "):
            return [{"subject": left.strip(), "relation": "is_a", "object": right, "raw": raw}]

    # «X умеет/может Y» -> can
    split = _split_on(raw, ("умеет", "умеют", "может", "могут", "умел", "умела"))
    if split is not None:
        left, _marker, right = split
        if left and right:
            return [{"subject": left, "relation": "can", "object": _clean_object(right), "raw": raw}]

    # «X живёт в Y» / «обитает в» -> in
    split = _split_on(raw, ("живет", "живут", "обитает", "обитают", "находится",
                            "находятся", "расположен", "расположена"))
    if split is not None:
        left, _marker, right = split
        right = re.sub(r"^(?:в|во|на|под|около)\s+", "", _clean_object(right).lower())
        if left and right:
            return [{"subject": left, "relation": "in", "object": right, "raw": raw}]

    # Общий случай: «X <глагол> Y» (глагол может быть и последним: «Собака лает»).
    tokens = raw.split()
    if len(tokens) >= 2:
        verb_index = None
        for index in range(1, len(tokens)):
            candidate = normalize(tokens[index])
            if candidate in ("это", "и", "а", "в", "на", "из", "с", "к", "по",
                             "для", "не", "как", "что", "чтобы", "потому", "тоже"):
                continue
            if _looks_like_verb(candidate):
                verb_index = index
                break
        if verb_index is not None:
            subject = " ".join(tokens[:verb_index]).strip()
            obj = _clean_object(" ".join(tokens[verb_index + 1:]))
            return [{"subject": subject, "relation": "verb:" + stem_verb(tokens[verb_index]),
                     "object": obj, "raw": raw}]

    # «X — существительное»? Нет связки — фактом не считаем.
    return []


# Нерегулярные глаголы, которые не ловятся по окончанию.
IRREGULAR_VERBS = ("ест", "пьет", "спит", "идет", "дает", "берет", "поет", "шьет",
                   "льет", "бьет", "лжет", "ждет", "рвет", "зовет", "живет", "умеет",
                   "может", "бывает", "имеет", "знает", "любит", "хочет", "видит",
                   "слышит", "думает", "говорит", "делает", "летает", "плавает",
                   "бегает", "прыгает", "растет", "имеет", "живут", "едят")


def _looks_like_verb(word: str) -> bool:
    """Грубая проверка: глагольное окончание и достаточная длина."""
    if len(word) < 3:
        return False
    if word in IRREGULAR_VERBS:
        return True
    return any(word.endswith(e) for e in VERB_ENDINGS)


# ---------- вопросы ----------

def parse_question(text: str) -> dict:
    """Разбирает вопрос: тип, предмет, связь, объект."""
    raw = (text or "").strip()
    lowered = " " + raw.lower().replace("ё", "е").rstrip(" ?!.") + " "

    for prefix in DEFINITION_PREFIXES:
        if lowered.lstrip().startswith(prefix + " "):
            subject = raw.strip(" ?!.")[len(prefix):].strip(" :,-—–")
            return {"kind": "definition", "subject": subject, "raw": raw}
    for prefix in KNOW_PREFIXES:
        if lowered.lstrip().startswith(prefix + " "):
            subject = raw.strip(" ?!.")[len(prefix):].strip(" :,-—–")
            return {"kind": "knowledge", "subject": subject, "raw": raw}

    first = words(raw)[:1]
    first = first[0] if first else ""

    # «У кого есть X?» / «У <кого> есть X?» — вопрос о владельце/свойстве.
    match = re.match(r"^\s*у\s+(.+?)\s+есть\s+(.+?)\s*[?!.]?$", raw, flags=re.I)
    if match:
        return {"kind": "has_query", "subject": match.group(1).strip(),
                "object": match.group(2).strip(), "raw": raw}
    # «Что умеет X?» / «Что может X?» — вопрос о умениях.
    match = re.match(r"^\s*что\s+(?:умеет|умеют|может|могут)\s+(.+?)\s*[?!.]?$", raw, flags=re.I)
    if match:
        return {"kind": "can_query", "subject": match.group(1).strip(), "raw": raw}
    # «Кто ест мышей?» / «Кто живёт в Африке?» — вопрос о деятеле.
    match = re.match(r"^\s*кто\s+(\S+)\s*(.*?)\s*[?!.]?$", raw, flags=re.I)
    if match and _looks_like_verb(normalize(match.group(1))):
        verb = match.group(1)
        obj = re.sub(r"^(?:в|во|на|у|с|из)\s+", "", match.group(2).strip(), flags=re.I)
        return {"kind": "who", "verb": stem_verb(verb), "object": obj, "raw": raw}
    # «Кто кот?» — что это такое (родительный/именительный совпадают у коротких слов).
    if first == "кто" and len(words(raw)) <= 3 and not any(
            w in words(raw) for w in ("такой", "такая", "такое", "такие")):
        rest = strip_question_word(raw)
        if rest and not _looks_like_verb(normalize(rest.split()[0])):
            return {"kind": "definition", "subject": rest, "raw": raw}

    if first in ("где", "куда", "откуда"):
        return {"kind": "where", "raw": raw, **_query_parts(raw, first)}
    if first == "когда":
        return {"kind": "when", "raw": raw, **_query_parts(raw, first)}
    if first == "сколько":
        return {"kind": "count", "raw": raw, **_query_parts(raw, first)}
    if first in ("почему", "зачем"):
        return {"kind": "why", "raw": raw, **_query_parts(raw, first)}
    if first == "как":
        return {"kind": "how", "raw": raw, **_query_parts(raw, first)}
    if first in ("какой", "какая", "какое", "какие", "каков", "чей", "чья", "чьи"):
        return {"kind": "property", "raw": raw, **_query_parts(raw, first)}
    if first in ("кто", "что"):
        parts = _query_parts(raw, first)
        # «Кто такой кот?» — это определение, а не вопрос о том, кто что делает.
        if any(w in words(raw) for w in ("такой", "такая", "такое", "такие")):
            return {"kind": "definition", "subject": parts.get("rest", ""), "raw": raw}
        parts["kind"] = "who_what"
        return parts
    if first == "который" or first == "какая":
        return {"kind": "property", "raw": raw, **_query_parts(raw, first)}
    return {"kind": "yesno", "raw": raw, **_query_parts(raw, "")}


def _query_parts(raw: str, question_word: str) -> dict:
    """Вытаскивает из вопроса остаток и, если можно, глагол/объект."""
    text = raw.strip(" ?!.")
    if question_word:
        text = re.sub(r"^\s*" + re.escape(question_word) + r"\b\s*", "", text, flags=re.I)
    text = re.sub(r"^\s*(?:это|же|бы|в)\s+", "", text, flags=re.I).strip(" ,:-—–")
    parts = {"rest": text, "subject": "", "object": text, "verb": ""}
    tokens = text.split()
    if not tokens:
        return parts
    # «где живёт кот» -> verb «живёт», субъект «кот»
    for index, token in enumerate(tokens):
        word = normalize(token)
        if _looks_like_verb(word) and word not in ("есть", "это"):
            before = " ".join(tokens[:index]).strip()
            after = " ".join(tokens[index + 1:]).strip(" ,:-—–")
            parts["verb"] = stem_verb(token)
            if before:
                parts["subject"] = before
                parts["object"] = after
            else:
                # Вопрос «Где живёт кот?»: глагол впереди, субъект после него.
                parts["subject"] = after
                parts["object"] = after
            return parts
    return parts


def strip_question_word(raw: str) -> str:
    """Убирает первое слово-вопрос: «что такое кот» -> «кот»."""
    tokens = (raw or "").strip(" ?!.").split()
    if tokens and normalize(tokens[0]) in QUESTION_WORDS:
        tokens = tokens[1:]
    return " ".join(tokens)
