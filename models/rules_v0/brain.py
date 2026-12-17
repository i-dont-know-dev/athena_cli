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

    if _is_math_request(text):
        return {"call": "math", "input": _strip_trigger(text)}

    return {"final": "Пока я умею только считать: напишите, например, «реши x+3=11»."}
