"""Проверка грамматики и пунктуации: «идеальный слух» замечает, что не так.

Правила общие (не про конкретные фразы): заглавная буква в начале
предложения, пробел после знака препинания, двойные пробелы, повтор знаков
«!!!» / «???», пробел перед запятой/точкой, отсутствие точки в конце
утверждения, две заглавные подряд, пустые скобки, смешение алфавитов.

Каждая правка — это короткая запись {rule, message, before, after, at}.
Исправления безопасные: меняем только то, в чём уверены.
"""

import re

LETTER = re.compile(r"[A-Za-zА-Яа-яЁё]")
SENTENCE_END = (".", "!", "?")


def _apply_fix(text: str, start: int, end: int, replacement: str) -> str:
    return text[:start] + replacement + text[end:]


TASK_START = re.compile(
    r"^\s*(реши|решить|сколько|посчитай|вычисли|производная|найди|покажи|создай|"
    r"прочитай|удали|открой|прочти|запиши|сотри|погугли|загугли|поищи)\b", re.I)
MATH_EXPR = re.compile(r"[0-9]\s*[+\-*/^=]\s*[0-9A-Za-z(]|[xX]\s*[+\-*/^=]")


def looks_like_task(text: str) -> bool:
    """Команда-задача («реши x+3=11», «покажи файлы»): её не «причёсываем»."""
    text = (text or "").strip()
    if not text:
        return False
    if MATH_EXPR.search(text):
        return True
    return bool(TASK_START.match(text))


def check_text(text: str) -> dict:
    """Проверяет текст и возвращает {original, fixed, issues, changed}.

    issues: [{rule, message, before, after}]. Исправления применяются к
    копии текста; исходный текст не меняется.
    """
    original = text or ""
    fixed = original
    issues = []

    # 0) Схлопнуть пробелы по краям: «  превет  » -> «превет».
    stripped_edges = fixed.strip()
    if stripped_edges != fixed:
        issues.append({
            "rule": "edge_spaces",
            "message": "лишние пробелы по краям",
            "before": fixed[:20], "after": stripped_edges[:20],
        })
        fixed = stripped_edges

    # 1) Пробел перед знаком препинания: «привет , как дела» -> «привет, как дела».
    fixed, found = _replace(fixed, r"\s+([,.;:!?])", r"\1")
    if found:
        issues.append({
            "rule": "space_before_punctuation",
            "message": "пробел перед знаком препинания",
            "before": found[0], "after": found[1],
        })

    # 2) Нет пробела после знака препинания: «привет,как дела» -> «привет, как дела».
    fixed, found = _replace(fixed, r"([,;:])(?=[A-Za-zА-Яа-яЁё])", r"\1 ")
    if found:
        issues.append({
            "rule": "space_after_punctuation",
            "message": "нет пробела после знака препинания",
            "before": found[0], "after": found[1],
        })

    # 3) Двойные пробелы (не трогаем отступы в начале строки).
    fixed, found = _replace(fixed, r"(?<=\S) {2,}(?=\S)", " ")
    if found:
        issues.append({
            "rule": "double_spaces",
            "message": "лишние пробелы",
            "before": found[0], "after": found[1],
        })

    # 4) Повтор знаков: «!!!» -> «!», «???» -> «?», «...» оставляем как многоточие.
    def _collapse(match):
        marks = match.group(0)
        if set(marks) == {"."}:
            return "…" if len(marks) >= 3 else marks
        if len(set(marks)) == 1:
            return marks[0]
        return marks

    before = fixed
    fixed = re.sub(r"[!?]{2,}|\.{4,}", _collapse, fixed)
    if fixed != before:
        issues.append({
            "rule": "repeated_punctuation",
            "message": "повтор знаков препинания",
            "before": before, "after": fixed,
        })

    task = looks_like_task(original)
    # 5) Заглавная буква в начале предложения и после «. ! ?» (кроме команд-задач).
    if not task:
        fixed, found = _capitalize_sentences(fixed)
        if found:
            issues.append({
                "rule": "sentence_capital",
                "message": "предложение должно начинаться с заглавной буквы",
                "before": found[0], "after": found[1],
            })

    # 6) Точка в конце утверждения (если это не вопрос/восклицание и не одиночное слово).
    stripped = fixed.rstrip()
    if stripped and stripped[-1] not in ".!?…)" and len(stripped.split()) >= 2 \
            and not stripped.endswith((":", ";", ",", "-", "—")) and not task:
        issues.append({
            "rule": "missing_final_punctuation",
            "message": "в конце утверждения нужна точка",
            "before": stripped[-25:], "after": stripped[-25:] + ".",
        })
        fixed = fixed.rstrip() + "."

    # 7) Две заглавные подряд внутри слова: «ПрИвет» или «HELLO» в русском тексте.
    for match in re.finditer(r"\b([А-ЯЁ][а-яё]*[А-ЯЁ]+[а-яё]+|[А-ЯЁ]{2,}[а-яё]+)\b", fixed):
        word = match.group(0)
        if word.isupper():
            continue
        issues.append({
            "rule": "mixed_case",
            "message": "странные заглавные буквы внутри слова",
            "before": word, "after": word.capitalize(),
        })
        fixed = fixed.replace(word, word.capitalize())

    # 8) Пустые скобки/кавычки: «()», «""».
    if re.search(r"\(\s*\)|«\s*»", fixed):
        issues.append({
            "rule": "empty_brackets",
            "message": "пустые скобки или кавычки",
            "before": "()", "after": "",
        })

    # 9) Смешение алфавитов в одном слове (латиница + кириллица): «кошкa» — это не
    #    ошибка пунктуации, но повод сказать (исправлением занимается spelling.py).
    for match in re.finditer(r"\b[А-Яа-яЁё]+[A-Za-z]+[А-Яа-яЁё]*\b|\b[A-Za-z]+[А-Яа-яЁё]+[А-Яа-яЁё]*\b", fixed):
        word = match.group(0)
        if word.isascii() or not LETTER.search(word):
            continue
        issues.append({
            "rule": "mixed_alphabet",
            "message": "в слове смешаны русские и латинские буквы",
            "before": word, "after": word,
        })

    # 10) Запятая перед «что» в начале придаточного — только подсказка, не правим.
    #     («я думаю что...» -> «я думаю, что...») — частая ошибка, но не всегда.
    for match in re.finditer(
            r"\b(думаю|знаю|вижу|слышу|понимаю|надеюсь|кажется|говорят|сказал|сказала)"
            r"(?<!потому)(?<!так)\s+что\b", fixed, flags=re.I):
        issues.append({
            "rule": "comma_before_that",
            "message": "перед «что» обычно нужна запятая",
            "before": match.group(0),
            "after": match.group(0).replace(" что", ", что", 1),
        })

    return {
        "original": original,
        "fixed": fixed,
        "issues": issues,
        "changed": fixed != original,
    }


def _replace(text: str, pattern: str, replacement: str):
    """Заменяет по шаблону. Возвращает (новый_текст, (что_было, что_стало)) или (текст, None)."""
    match = re.search(pattern, text)
    if not match:
        return text, None
    before = match.group(0)
    new_text = re.sub(pattern, replacement, text)
    # «что стало» — первый кусок, где текст отличается
    after = replacement
    if "\\1" in after and match.groups():
        after = after.replace("\\1", match.group(1))
    if after == before:
        return new_text, (before, new_text)
    return new_text, (before, after)


def _capitalize_sentences(text: str):
    """Делает заглавной первую букву предложения. Возвращает (текст, пара до/после)."""
    if not text:
        return text, None
    out = list(text)
    changed_before = None
    changed_after = None
    start = True
    for index, ch in enumerate(text):
        if start and ch.isalpha():
            if ch.islower():
                out[index] = ch.upper()
                if changed_before is None:
                    changed_before = ch
                    changed_after = ch.upper()
            start = False
        elif ch in ".!?":
            start = True
        elif ch == "…":
            start = True
        elif ch.isspace() or ch in "\"'«»()—–-":
            continue
        else:
            if not start and ch.isalpha():
                start = False
    new_text = "".join(out)
    if new_text != text:
        return new_text, (changed_before, changed_after)
    return new_text, None
