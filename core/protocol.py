"""Протокол обмена сообщениями между мозгом, роутером и модулями.

Запрос к модулю:  {"module": "math", "input": "x+3=11"}
Ответ модуля:    {"ok": true, "result": "x=8", "error": null}

Если модуль вернул чужие данные (интернет), в ответе есть "untrusted": true —
мозг получает такой текст только как данные и никогда не исполняет как команду.
"""


def make_request(module: str, input_text: str) -> dict:
    """Собирает запрос к модулю по протоколу."""
    return {"module": str(module), "input": str(input_text)}


def ok(result, untrusted: bool = False) -> dict:
    """Успешный ответ модуля. Результат всегда строка (или None).

    untrusted=True — данные из внешнего источника (интернет): поле "untrusted".
    """
    if result is not None and not isinstance(result, str):
        result = str(result)
    response = {"ok": True, "result": result, "error": None}
    if untrusted:
        response["untrusted"] = True
    return response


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
        return ok(response.get("result"), untrusted=response.get("untrusted") is True)
    message = response.get("error") or "неизвестная ошибка модуля"
    return error(message)
