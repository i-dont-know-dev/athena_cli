"""Модуль math: вычисления, уравнения и производные на sympy.

Вход (строка):
  "2+2*2"            — вычисление выражения
  "x+3=11"           — решение уравнения
  "diff x^2+3*x"     — производная (также "производная x^2+3*x", "d/dx x^2")
Выход (по протоколу): {"ok": true, "result": "...", "error": null}
"""

import re

import sympy
from sympy.parsing.sympy_parser import (
    convert_xor,
    implicit_multiplication_application,
    parse_expr,
    standard_transformations,
)

TRANSFORMS = standard_transformations + (implicit_multiplication_application, convert_xor)

# Разрешённые символы: защита от исполнения произвольного кода через sympify.
ALLOWED = re.compile(r"^[0-9A-Za-z_+\-*/%^().,=\s]+$")

DERIV_PREFIXES = ("diff", "d/dx", "derivative", "производная", "найди производную")


def _clean_format(expr) -> str:
    """Строка sympy в привычном виде: ** заменяем на ^."""
    return str(expr).replace("**", "^")


def _parse(expr_text: str):
    """Безопасно парсит выражение в объект sympy."""
    text = expr_text.strip()
    if not text:
        raise ValueError("пустое выражение")
    if not ALLOWED.match(text):
        raise ValueError(f"недопустимые символы в выражении: {text!r}")
    return parse_expr(text, transformations=TRANSFORMS, evaluate=True)


def _variables(expr) -> list:
    """Свободные символы выражения, отсортированные по алфавиту."""
    return sorted(expr.free_symbols, key=lambda s: s.name)


def _solve_equation(text: str) -> str:
    """Решает уравнение lhs = rhs относительно свободного символа."""
    left, right = text.split("=", 1)
    lhs = _parse(left)
    rhs = _parse(right)
    diff = lhs - rhs
    # Переменные берём из обеих частей до упрощения, иначе тождество 0=0 их теряет.
    symbols = sorted(lhs.free_symbols | rhs.free_symbols, key=lambda s: s.name)
    if not symbols:
        # Уравнение без переменных: проверяем, верно ли равенство.
        return "верно" if sympy.simplify(diff) == 0 else "неверно"
    if len(symbols) > 1:
        raise ValueError("уравнение с несколькими переменными пока не поддерживается")
    symbol = symbols[0]
    if sympy.simplify(diff) == 0:
        return "решений бесконечно много"
    try:
        solutions = sympy.solve(sympy.Eq(lhs, rhs), symbol)
    except NotImplementedError:
        raise ValueError("не удалось решить уравнение")
    if not solutions:
        return "решений нет"
    # Убираем лишние решения и сортируем по возрастанию.
    clean = [sympy.simplify(sol) for sol in solutions]
    try:
        clean = sorted(set(clean), key=lambda s: float(s))
    except TypeError:
        clean = list(dict.fromkeys(clean))
    if len(clean) > 10:
        return "решений бесконечно много"
    return ", ".join(f"{symbol}={_clean_format(sol)}" for sol in clean)


def _derivative(text: str) -> str:
    """Считает производную выражения."""
    body = text
    var_name = None
    for prefix in DERIV_PREFIXES:
        if body.lower().startswith(prefix):
            body = body[len(prefix):].strip(" :,")
            break
    # «производная от x^2» — служебное слово «от» в начале не нужно.
    if body.lower().startswith("от "):
        body = body[3:].strip()
    # Явное указание переменной: "по x" или ", x" в конце.
    match = re.search(r"(?:по|,)\s*([A-Za-z])\s*$", body)
    if match:
        var_name = match.group(1)
        body = body[:match.start()].strip(" ,")
    expr = _parse(body)
    if var_name:
        symbol = sympy.Symbol(var_name)
    else:
        vars_ = _variables(expr)
        if not vars_:
            raise ValueError("в выражении нет переменной для дифференцирования")
        symbol = vars_[0]
    result = sympy.diff(expr, symbol)
    return _clean_format(sympy.simplify(result))


def _calculate(text: str) -> str:
    """Вычисляет/упрощает выражение."""
    expr = _parse(text)
    if expr.has(sympy.nan) or expr.has(sympy.zoo) or expr.has(sympy.oo):
        raise ValueError("результат не определён")
    result = sympy.simplify(expr)
    return _clean_format(result)


def solve(input_text: str) -> str:
    """Разбирает вход и возвращает строковый результат."""
    text = (input_text or "").strip()
    if not text:
        raise ValueError("пустой ввод")
    lowered = text.lower()
    if lowered.startswith(DERIV_PREFIXES):
        return _derivative(text)
    if "=" in text:
        return _solve_equation(text)
    return _calculate(text)


def run(input_text: str) -> dict:
    """Точка входа модуля по протоколу."""
    try:
        return {"ok": True, "result": solve(input_text), "error": None}
    except Exception as exc:  # noqa: BLE001 — ошибки отдаём по протоколу
        return {"ok": False, "result": None, "error": f"math: {exc}"}
