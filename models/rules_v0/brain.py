"""Мозг на правилах (заглушка).

Понимает запрос человека, выбирает модуль и строит финальный ответ.
Заменяется другим мозгом без изменений в core/ и modules/.
"""

import re

# Слова-триггеры: если запрос похож на математику — зовём модуль math.
MATH_WORDS = ("реши", "решить", "сколько будет", "посчитай", "вычисли",
              "найди производную", "производная", "уравнение", "пример")

MATH_SYMBOLS = re.compile(r"[0-9]|x\b|\+|\*|\^|=")

# Триггеры, которые можно просто отрезать: смысл задачи остаётся в остатке.
PREFIXES = ("реши", "решить", "сколько будет", "посчитай", "вычисли",
            "уравнение", "пример")


def _strip_trigger(text: str) -> str:
    """Убирает слово-триггер из начала запроса, оставляя саму задачу.

    Запросы на производную не трогаем: модуль math сам понимает слова
    «производная» и «diff».
    """
    lowered = text.strip().lower()
    for prefix in PREFIXES:
        if lowered.startswith(prefix):
            rest = text.strip()[len(prefix):].strip(" :,-—–")
            if rest:
                return rest
    return text.strip()


def _is_math_request(text: str) -> bool:
    lowered = text.lower()
    if any(word in lowered for word in MATH_WORDS):
        return True
    # Без слов-триггеров считаем математикой только явное уравнение/выражение.
    return bool(re.search(r"[0-9]", text) and re.search(r"[+\-*/^=]", text))


# Правила файловых команд: (слова-триггеры, действие модуля files).
# Порядок важен: «удали файл» проверяется раньше «покажи файлы» и т.п.
FILE_RULES = (
    (("покажи файлы", "список файлов", "что в папке", "покажи папку"), "list"),
    (("прочитай файл", "прочти файл", "открой файл", "покажи файл"), "read"),
    (("создай файл", "создать файл", "запиши файл", "запиши в файл"), "write"),
    (("удали файл", "удалить файл", "сотри файл"), "delete"),
)

# Правила интернета: (слова-триггеры, действие модуля web).
# Интернет только на чтение: «найди в интернете ...» -> search, «открой сайт ...» -> fetch.
WEB_SEARCH_WORDS = ("найди в интернете", "поищи в интернете", "поиск в интернете",
                    "найди в сети", "поищи в сети", "погугли", "загугли",
                    "найди информацию", "поищи информацию")
WEB_FETCH_WORDS = ("открой сайт", "открой страницу", "прочитай сайт", "прочитай страницу",
                   "покажи сайт", "покажи страницу", "зайди на сайт", "зайди на")
# Адрес сайта в запросе: http://..., https://... (может быть в кавычках).
URL_PATTERN = re.compile(r"https?://[^\s\"'«»`]+")
def _strip_quotes(text: str) -> str:
    """Снимает внешние кавычки: "a b", 'a b', «a b»."""
    text = text.strip()
    pairs = {'"': '"', "'": "'", "«": "»", "`": "`"}
    if len(text) >= 2 and text[0] in pairs and text[-1] == pairs[text[0]]:
        return text[1:-1]
    return text


# Служебные слова, которые не являются именем файла в запросе.
FILE_WORDS = {"покажи", "прочитай", "прочти", "открой", "создай", "создать",
              "запиши", "удали", "удалить", "сотри", "файл", "файлов", "файлы",
              "папку", "список", "что", "в", "папке", "содержимое"}

# Имя файла в кавычках (может содержать пробелы).
QUOTED = re.compile(r"[\"'«`]([^\"'»`]+)[\"'»`]")


def _is_file_request(text: str):
    """Возвращает действие files (list/read/write/delete) или None."""
    lowered = text.lower()
    for triggers, action in FILE_RULES:
        if any(trigger in lowered for trigger in triggers):
            return action
    return None


def _file_input(text: str, action: str) -> str:
    """Строит строку для модуля files: действие + имя файла (+ текст)."""
    body = text.strip()
    # Отбрасываем служебные слова в начале: «создай», «файл», «в» и т.п.
    while True:
        words = body.split(maxsplit=1)
        if words and words[0].lower().strip(":") in FILE_WORDS:
            body = words[1] if len(words) > 1 else ""
        else:
            break
    body = body.strip()

    match = QUOTED.search(body)
    if match:
        # Имя в кавычках передаём модулю тоже в кавычках, иначе пробелы его разорвут.
        name = f'"{match.group(1)}"'
        rest = (body[:match.start()] + " " + body[match.end():]).strip()
    elif action in ("list", "read", "delete"):
        # Для этих действий всё оставшееся — имя файла или папки (может быть с пробелами).
        return f"{action} {body}".strip()
    else:
        words = body.split(maxsplit=1)
        name = words[0] if words else ""
        rest = words[1] if len(words) > 1 else ""

    if action == "list":
        return f"list {name}"
    if action == "write":
        return f"write {name} {rest.strip()}".strip()
    return f"{action} {name}"


def _is_web_search(text: str) -> bool:
    lowered = text.lower()
    return any(word in lowered for word in WEB_SEARCH_WORDS)


def _web_search_input(text: str) -> str:
    """Строит «search <запрос>»: убирает слово-триггер из начала запроса."""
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


def _is_web_fetch(text: str) -> bool:
    lowered = text.lower()
    if URL_PATTERN.search(text):
        return True
    return any(word in lowered for word in WEB_FETCH_WORDS)


def _web_fetch_input(text: str) -> str:
    """Строит «fetch <url>» из адреса в запросе; без адреса — номер из search."""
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


def think(state: dict) -> dict:
    """Возвращает действие: вызов модуля или финальный ответ."""
    results = state.get("results", [])

    # Уже был вызов модуля — строим ответ из его результата.
    if results:
        last = results[-1]
        response = last.get("response", {})
        if response.get("ok"):
            return {"final": f"{response.get('result')}"}
        return {"final": f"Не получилось: {response.get('error')}"}

    text = state.get("input", "")
    if not text.strip():
        return {"final": "Спросите что-нибудь, например: реши x+3=11"}

    # Файловые команды проверяем раньше математики: в них тоже бывают цифры.
    file_action = _is_file_request(text)
    if file_action:
        return {"call": "files", "input": _file_input(text, file_action)}

    # Интернет: только на чтение (fetch и search). «Открой сайт http://...» — fetch.
    if _is_web_search(text):
        return {"call": "web", "input": _web_search_input(text)}
    if _is_web_fetch(text):
        return {"call": "web", "input": _web_fetch_input(text)}

    if _is_math_request(text):
        return {"call": "math", "input": _strip_trigger(text)}

    return {"final": "Пока я умею считать, работать с файлами и читать интернет: «реши x+3=11», "
                     "«покажи файлы», «открой сайт https://example.com», "
                     "«найди в интернете python 3.12»."}
