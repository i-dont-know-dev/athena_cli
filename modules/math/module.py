"""Модуль math: вычисления, уравнения и производные на sympy.

Вход (строка):
  "2+2*2"             — вычисление выражения
  "x+3=11"            — решение уравнения
  "diff x^2+3*x"      — производная (также "производная x^2+3*x", "d/dx x^2")
  "x=3; x+5-6"        — подстановка (также "x+5-6, где x=3" и "x=3 x+5-6")
Выход (по протоколу): {"ok": true, "result": "...", "error": null}

Правила записи:
  * Регистр букв не важен: X и x — одна и та же переменная (ввод приводится к нижнему).
  * Неявное умножение только без пробела: "2x", "3(x+1)", "(x+1)(x-1)".
    "2 x" с пробелом умножением НЕ считается — это ошибка ввода.
"""

import re

import sympy
from tokenize import TokenError
from sympy.parsing.sympy_parser import (
    convert_xor,
    implicit_multiplication_application,
    parse_expr,
    standard_transformations,
)

# implicit_multiplication_application не используем: он склеивает "2 x" в умножение.
TRANSFORMS = standard_transformations + (convert_xor,)

# Имена функций и констант: после них "(" — вызов, а не умножение.
FUNC_NAMES = {
    "sin", "cos", "tan", "cot", "sec", "csc", "asin", "acos", "atan",
    "sinh", "cosh", "tanh", "log", "ln", "sqrt", "exp", "abs", "factorial",
}

# Разрешённые символы: защита от исполнения произвольного кода через sympify.
ALLOWED = re.compile(r"^[0-9A-Za-z_+\-*/%^().,=\s]+$")

DERIV_PREFIXES = ("diff", "d/dx", "derivative", "производная", "найди производную")


def _clean_format(expr) -> str:
    """Строка sympy в привычном виде: ** заменяем на ^."""
    return str(expr).replace("**", "^")


def _star_needed(text: str, i: int) -> bool:
    """Нужен ли знак * между text[i] и text[i+1] (неявное умножение без пробела)."""
    prev, cur = text[i], text[i + 1]
    if prev.isdigit() or prev == ")":
        # 2x, 2(x+1), (x+1)(x-1), (x+1)x
        if cur.isalpha() or cur == "(" or (prev == ")" and cur.isdigit()):
            return True
    if prev.isalpha() and cur == "(":
        # sin(x) — вызов функции; x(x+1) — умножение.
        start = i
        while start >= 0 and (text[start].isalnum() or text[start] == "_"):
            start -= 1
        word = text[start + 1:i + 1]
        return word not in FUNC_NAMES
    return False


def _insert_multiplication(text: str) -> str:
    """Расставляет * в явной неявной записи: 2x -> 2*x, 3(x+1) -> 3*(x+1)."""
    out = []
    for i, ch in enumerate(text):
        if i > 0 and _star_needed(text, i - 1):
            out.append("*")
        out.append(ch)
    return "".join(out)


def _parse(expr_text: str):
    """Безопасно парсит выражение в объект sympy."""
    text = expr_text.strip().lower()  # X и x — одна переменная
    if not text:
        raise ValueError("пустое выражение")
    if not ALLOWED.match(text):
        raise ValueError(f"недопустимые символы в выражении: {text!r}")
    try:
        return parse_expr(_insert_multiplication(text), transformations=TRANSFORMS, evaluate=True)
    except (SyntaxError, TypeError, AttributeError, TokenError) as exc:
        raise ValueError(f"не удалось разобрать выражение: {expr_text.strip()!r}") from exc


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


ASSIGNMENT = re.compile(r"^([a-z])\s*=\s*(\S+)$")
# "x=3 x+5-6": присваивание в начале, затем выражение (не уравнение).
LEADING_ASSIGNMENT = re.compile(r"^([a-z])\s*=\s*(\S+)\s+([A-Za-z0-9(].*)$")


def _parse_assignments(parts: list) -> list:
    """Превращает ['x=3', ...] в [(Symbol('x'), значение)]. Бросает ValueError."""
    pairs = []
    for part in parts:
        match = ASSIGNMENT.match(part.strip())
        if not match:
            raise ValueError(f"не понял подстановку: {part!r}")
        symbol = sympy.Symbol(match.group(1))
        pairs.append((symbol, _parse(match.group(2))))
    return pairs


def _split_substitution(text: str):
    """Ищет формы подстановки. Возвращает (выражение, присваивания) или None."""
    # 1) "x+5-6, где x=3" (запятая перед «где» необязательна)
    if "где" in text:
        left, right = text.split("где", 1)
        expr_text = left.strip(" ,;")
        parts = [p for p in re.split(r"[;,]", right) if p.strip()]
        if not expr_text or not parts:
            raise ValueError("не понял подстановку «где»")
        return expr_text, _parse_assignments(parts)

    # 2) "x=3; x+5-6" или "x=3, x+5-6"
    if ";" in text or "," in text:
        parts = [p.strip() for p in re.split(r"[;,]", text) if p.strip()]
        if len(parts) >= 2 and "=" in parts[0] and "=" not in parts[-1]:
            return parts[-1], _parse_assignments(parts[:-1])

    # 3) "x=3 x+5-6": присваивание в начале через пробел
    match = LEADING_ASSIGNMENT.match(text)
    if match:
        return match.group(3), _parse_assignments([f"{match.group(1)}={match.group(2)}"])

    return None


def _substitute(expr_text: str, pairs: list) -> str:
    """Подставляет значения переменных в выражение и вычисляет его."""
    expr = _parse(expr_text)
    for symbol, value in pairs:
        expr = expr.subs(symbol, value)
    if expr.has(sympy.nan) or expr.has(sympy.zoo) or expr.has(sympy.oo):
        raise ValueError("результат не определён")
    return _clean_format(sympy.simplify(expr))


def solve(input_text: str) -> str:
    """Разбирает вход и возвращает строковый результат."""
    # Регистр не важен: X и x ведут себя одинаково.
    text = (input_text or "").strip().lower()
    if not text:
        raise ValueError("пустой ввод")
    if text.startswith(DERIV_PREFIXES):
        return _derivative(text)
    substitution = _split_substitution(text)
    if substitution is not None:
        return _substitute(*substitution)
    if "=" in text:
        return _solve_equation(text)
    return _calculate(text)


def run(input_text: str) -> dict:
    """Точка входа модуля по протоколу."""
    try:
        return {"ok": True, "result": solve(input_text), "error": None}
    except Exception as exc:  # noqa: BLE001 — ошибки отдаём по протоколу
        return {"ok": False, "result": None, "error": f"math: {exc}"}
