"""Тесты модуля math (pytest)."""

import importlib.util
from pathlib import Path

import pytest

_MODULE_PATH = Path(__file__).with_name("module.py")
_spec = importlib.util.spec_from_file_location("math_module_under_test", _MODULE_PATH)
math_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(math_module)
run = math_module.run

# Быстрые проверки: только эти тесты запускаются после обновления.
pytestmark = pytest.mark.smoke


@pytest.mark.parametrize(
    "query, expected",
    [
        ("2+2", "4"),
        ("2+2*2", "6"),
        ("10/4", "5/2"),
        ("(3+5)*2", "16"),
        ("2^10", "1024"),
        ("7 // 2", "3"),
        ("10 % 3", "1"),
        ("sqrt(144)", "12"),
        ("1/2 + 1/3", "5/6"),
        ("3*(x+2) - 3*x", "6"),
    ],
)
def test_calculations(query, expected):
    response = run(query)
    assert response["ok"] is True
    assert response["result"] == expected
    assert response["error"] is None


@pytest.mark.parametrize(
    "query, expected",
    [
        ("x+3=11", "x=8"),
        ("2x=10", "x=5"),
        ("x^2=9", "x=-3, x=3"),
        ("x^2-5x+6=0", "x=2, x=3"),
        ("3x-7=2", "x=3"),
        ("2x+1=x+4", "x=3"),
        ("x/2=5", "x=10"),
        ("x+1=x+1", "решений бесконечно много"),
        ("x+1=x+2", "решений нет"),
        ("2+2=4", "верно"),
        ("2+2=5", "неверно"),
    ],
)
def test_equations(query, expected):
    response = run(query)
    assert response["ok"] is True
    assert response["result"] == expected


@pytest.mark.parametrize(
    "query, expected",
    [
        ("diff x^2", "2*x"),
        ("diff x^2+3*x", "2*x + 3"),
        ("производная x^3", "3*x^2"),
        ("d/dx 5*x^4", "20*x^3"),
        ("diff sin(x)", "cos(x)"),
        ("производная x^2 по x", "2*x"),
    ],
)
def test_derivatives(query, expected):
    response = run(query)
    assert response["ok"] is True
    assert response["result"] == expected


@pytest.mark.parametrize(
    "query, expected",
    [
        ("x=3; x+5-6", "2"),
        ("x+5-6, где x=3", "2"),
        ("x=3 x+5-6", "2"),
        ("X=3; X+5-6", "2"),
        ("x+5-6, где X=3", "2"),
        ("X+5-6, где x=3", "2"),
    ],
)
def test_substitution(query, expected):
    response = run(query)
    assert response["ok"] is True
    assert response["result"] == expected


def test_space_is_not_implicit_multiplication():
    # «2 x» больше не умножение: без явной формы 2x это ошибка ввода.
    response = run("2 x")
    assert response["ok"] is False
    # Явная форма 2x работает.
    assert run("2x")["result"] == "2*x"


def test_upper_x_behaves_like_lower_x():
    # Регистр X/x не различается: X приводится к x.
    assert run("X+3=11")["result"] == "x=8"
    assert run("x+3=11")["result"] == "x=8"
    assert run("diff X^2")["result"] == "2*x"


def test_errors_are_returned_by_protocol():
    for bad in ("", "   ", "1/0", "__import__('os')", "x+"):
        response = run(bad)
        assert response["ok"] is False
        assert response["result"] is None
        assert response["error"]
