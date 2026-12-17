"""Протокол обмена сообщениями между мозгом, роутером и модулями.

Запрос к модулю:  {"module": "math", "input": "x+3=11"}
Ответ модуля:    {"ok": true, "result": "x=8", "error": null}
"""


def make_request(module: str, input_text: str) -> dict:
    """Собирает запрос к модулю по протоколу."""
    return {"module": str(module), "input": str(input_text)}


def ok(result) -> dict:
    """Успешный ответ модуля. Результат всегда строка (или None)."""
    if result is not None and not isinstance(result, str):
        result = str(result)
    return {"ok": True, "result": result, "error": None}


def error(message: str) -> dict:
    """Ответ с ошибкой."""
    return {"ok": False, "result": None, "error": str(message)}


def normalize(response) -> dict:
    """Приводит ответ модуля к протоколу, даже если модуль вернул неполный dict."""
    if not isinstance(response, dict):
        return error(f"модуль вернул не словарь, а {type(response).__name__}")
    if "ok" not in response:
        # Модуль вернул просто результат — считаем это успехом.
        return ok(response.get("result", response))
    if response.get("ok"):
        return ok(response.get("result"))
    message = response.get("error") or "неизвестная ошибка модуля"
    return error(message)
