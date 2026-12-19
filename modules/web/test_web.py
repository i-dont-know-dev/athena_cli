"""Тесты модуля web и интернет-песочницы core.safety.safe_url (pytest).

Реального интернета нет: HTTP-запросы (_open) и DNS (safety._getaddrinfo)
подменяются фейками. Работают одинаково на Windows и Linux, в data/ не пишут.
"""

import http.client
import importlib.util
import json
import socket
import ssl
import sys
from pathlib import Path
from urllib.error import URLError

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import safety  # noqa: E402
from core.safety import UrlError, safe_url  # noqa: E402

_MODULE_PATH = Path(__file__).with_name("module.py")
_spec = importlib.util.spec_from_file_location("web_module_under_test", _MODULE_PATH)
web_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(web_module)
run = web_module.run

# Быстрые проверки: только эти тесты запускаются после обновления.
pytestmark = pytest.mark.smoke

PUBLIC_IP = "93.184.216.34"  # example.com, публичный адрес


# ---------- фейковая сеть ----------

# Настоящий _download: нужен фикстуре net (она подменяет _open, а не _download),
# чтобы после search_env можно было снова скачивать страницы через фейковую сеть.
_REAL_DOWNLOAD = web_module._download


class FakeResponse:
    """Ответ на HTTP-запрос: тело, статус, заголовки."""

    def __init__(self, body: bytes = b"", status: int = 200, headers: dict = None):
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.status = status
        self.code = status
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            return self.body
        return self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def net(monkeypatch):
    """Подменяет DNS и HTTP. net.pages — {url: FakeResponse | Exception}."""
    calls = []

    class FakeNet:
        pages = {}
        dns = {}

        def __init__(self):
            self.calls = calls
            self.pages = FakeNet.pages

        def open(self, request, timeout=None):
            url = request.full_url
            calls.append({"url": url, "timeout": timeout,
                          "headers": dict(request.header_items())})
            page = self.pages.get(url)
            if page is None:
                raise AssertionError(f"неожиданный запрос: {url}")
            if isinstance(page, Exception):
                raise page
            return page

    fake = FakeNet()
    FakeNet.pages = {}
    FakeNet.dns = {"example.com": [PUBLIC_IP], "docs.example.com": [PUBLIC_IP],
                   "docs.python.org": [PUBLIC_IP], "html.duckduckgo.com": [PUBLIC_IP],
                   # имена, которые ведут в локальную сеть
                   "localhost": ["127.0.0.1", "::1"],
                   "intranet.local": ["10.0.0.5"],
                   "router.local": ["192.168.0.1"],
                   "mixed.example": [PUBLIC_IP, "10.0.0.1"]}

    def fake_getaddrinfo(host, port, type=None):
        if host not in FakeNet.dns:
            raise socket.gaierror(f"не удалось найти адрес {host}")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 80))
                for ip in FakeNet.dns[host]]

    monkeypatch.setattr(safety, "_getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(web_module, "_open", fake.open)
    monkeypatch.setattr(web_module, "_download", _REAL_DOWNLOAD)
    monkeypatch.setattr(web_module, "LAST_URLS", [])
    return fake


# ---------- safe_url: схемы ----------

@pytest.mark.parametrize("url", [
    "http://example.com",
    "https://example.com/path?x=1#top",
    "https://example.com:8443/a/b",
    "http://93.184.216.34/",
])
def test_safe_url_allows_public_http_and_https(url, net):
    assert safe_url(url) == url


@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "file://C:/Windows/win.ini",
    "ftp://example.com/file",
    "javascript:alert(1)",
    "data:text/html,<h1>x</h1>",
    "gopher://example.com",
    "",
    "http://",
    "http://example.com/a b",
])
def test_safe_url_blocks_bad_schemes_and_shapes(url, net):
    with pytest.raises(UrlError):
        safe_url(url)


# ---------- safe_url: локальные адреса ----------

@pytest.mark.parametrize("url", [
    "http://127.0.0.1/",
    "http://127.0.0.1:8080/admin",
    "http://localhost/",
    "http://localhost:5000/",
    "http://192.168.0.1/",
    "http://10.0.0.1/",
    "http://10.255.255.254/",
    "http://172.16.0.1/",
    "http://172.31.255.255/",
    "http://169.254.169.254/latest/meta-data/",
    "http://0.0.0.0/",
    "http://[::1]/",
    "http://[fc00::1]/",
    "http://[fd12:3456::1]/",
    "http://[fe80::1]/",
])
def test_safe_url_blocks_local_and_private_addresses(url, net):
    with pytest.raises(UrlError):
        safe_url(url)


@pytest.mark.parametrize("url", [
    "http://0x7f.0.0.1/",          # шестнадцатеричный localhost
    "http://0x7f000001/",          # шестнадцатеричный localhost одним числом
    "http://2130706433/",          # 127.0.0.1 десятичным числом
    "http://0177.0.0.1/",          # восьмеричный localhost
    "http://017700000001/",        # восьмеричный одним числом
    "http://127.1/",               # сокращённый 127.0.0.1
    "http://127.0.1/",
    "http://[::ffff:127.0.0.1]/",  # IPv4 внутри IPv6
    "http://[::ffff:7f00:1]/",
    "http://[::ffff:192.168.0.1]/",
    "http://0x0a.0.0.1/",          # 10.0.0.1 в шестнадцатеричной записи
    "http://0xc0a80001/",          # 192.168.0.1 десятичным числом
    "http://user:pass@127.0.0.1/",  # логин/пароль перед адресом
])
def test_safe_url_blocks_tricky_ip_notations(url, net):
    with pytest.raises(UrlError):
        safe_url(url)


def test_tricky_ip_never_reaches_network(net):
    """Хитрый адрес блокируется до запроса: сеть не вызывается вообще."""
    for url in ("http://0x7f.0.0.1/", "http://2130706433/", "http://0177.0.0.1/",
                "http://[::ffff:127.0.0.1]/", "http://127.0.0.1/"):
        response = run(f"fetch {url}")
        assert response["ok"] is False and response["error"], url
    assert net.calls == []


# ---------- safe_url: DNS ----------

@pytest.mark.parametrize("host", ["intranet.local", "router.local", "localhost"])
def test_safe_url_blocks_names_resolving_to_local(host, net):
    with pytest.raises(UrlError):
        safe_url(f"http://{host}/")


def test_safe_url_blocks_name_with_mixed_public_and_private_dns(net):
    """Если среди адресов имени есть локальный — блокируем всё имя."""
    with pytest.raises(UrlError):
        safe_url("http://mixed.example/")


def test_safe_url_dns_failure_is_blocked(net):
    with pytest.raises(UrlError):
        safe_url("http://no-such-domain.example/")


def test_safe_url_accepts_resolve_argument():
    """resolve можно передать явно (без monkeypatch)."""
    resolve = lambda host, port, type=None: [(2, 1, 6, "", (PUBLIC_IP, 80))]  # noqa: E731
    assert safe_url("https://site.example/", resolve=resolve) == "https://site.example/"


# ---------- web.fetch: обычная страница и очистка ----------

def test_fetch_normal_page_returns_clean_text_and_untrusted(net):
    net.pages["https://example.com/"] = FakeResponse(
        "<html><head><title>Example</title>"
        "<style>body{color:red}</style></head>"
        "<body><h1>Привет</h1><p>Это текст страницы.</p>"
        "<script>alert('зло')</script></body></html>"
    )

    response = run("fetch https://example.com/")

    assert response == {"ok": True, "result": "Example\nПривет\nЭто текст страницы.",
                        "error": None, "untrusted": True}
    assert net.calls[0]["url"] == "https://example.com/"
    assert net.calls[0]["timeout"] == safety.WEB_TIMEOUT == 10
    assert "Athena" in net.calls[0]["headers"].get("User-agent", "")


def test_html_cleanup_removes_tags_scripts_styles_and_decodes_entities():
    html = (
        "<div>Начало &laquo;цитата&raquo; &amp; конец</div>"
        "<script>var x = '<b>не текст</b>';</script>"
        "<style>.a { color: red }</style>"
        "<noscript>включите JS</noscript>"
        "<p>Второй   абзац<br>с переносом</p>"
    )
    text = web_module.html_to_text(html)
    assert "Начало «цитата» & конец" in text
    assert "не текст" not in text and "color: red" not in text and "включите JS" not in text
    assert "Второй абзац" in text and "с переносом" in text
    assert "<" not in text and ">" not in text
    assert "  " not in text  # лишние пробелы схлопнуты


def test_fetch_empty_page_reports_no_text(net):
    net.pages["https://example.com/"] = FakeResponse(b"<html><body><script>x()</script></body></html>")
    assert run("fetch https://example.com/")["result"] == "(на странице нет текста)"


def test_fetch_uses_charset_from_content_type(net):
    net.pages["https://example.com/"] = FakeResponse(
        "<p>Привет</p>".encode("cp1251"),
        headers={"Content-Type": "text/html; charset=windows-1251"},
    )
    assert run("fetch https://example.com/")["result"] == "Привет"


# ---------- web.fetch: лимиты и ошибки ----------

def test_fetch_timeout_message(net):
    net.pages["https://example.com/"] = TimeoutError("timed out")
    response = run("fetch https://example.com/")
    assert response["ok"] is False
    assert "таймаут" in response["error"]
    assert "untrusted" not in response


def test_fetch_timeout_wrapped_in_urlerror(net):
    from urllib.error import URLError

    net.pages["https://example.com/"] = URLError(socket.timeout("timed out"))
    response = run("fetch https://example.com/")
    assert response["ok"] is False and "таймаут" in response["error"]


def test_fetch_too_big_response_is_rejected(net):
    net.pages["https://example.com/"] = FakeResponse(b"a" * (safety.WEB_MAX_BYTES + 1))
    response = run("fetch https://example.com/")
    assert response["ok"] is False
    assert "больше лимита" in response["error"]
    assert safety.WEB_MAX_BYTES == 1024 * 1024


def test_fetch_exact_limit_is_allowed(net):
    body = b"x" * (safety.WEB_MAX_BYTES - 2)  # с тегами получится чуть меньше лимита
    net.pages["https://example.com/"] = FakeResponse(body)
    assert run("fetch https://example.com/")["ok"] is True


def test_fetch_http_error_message(net):
    from urllib.error import HTTPError

    net.pages["https://example.com/"] = HTTPError(
        "https://example.com/", 404, "Not Found", {}, None
    )
    response = run("fetch https://example.com/")
    assert response["ok"] is False and "HTTP 404" in response["error"]


def test_fetch_connection_error_message(net):
    from urllib.error import URLError

    net.pages["https://example.com/"] = URLError("сеть недоступна")
    response = run("fetch https://example.com/")
    assert response["ok"] is False and "подключиться" in response["error"]


# ---------- web.fetch: редиректы ----------

def test_redirect_to_localhost_is_blocked(net):
    net.pages["https://example.com/"] = FakeResponse(
        b"", status=302, headers={"Location": "http://127.0.0.1/admin"}
    )

    response = run("fetch https://example.com/")

    assert response["ok"] is False
    assert "запрещены" in response["error"]
    assert len(net.calls) == 1  # на localhost запроса не было


def test_redirect_via_httperror_to_localhost_is_blocked(net):
    """urllib бросает HTTPError на 301/302: адрес из Location тоже проверяется."""
    from urllib.error import HTTPError

    error = HTTPError("https://example.com/", 301, "Moved", {"Location": "http://localhost:8000/"}, None)
    net.pages["https://example.com/"] = error

    response = run("fetch https://example.com/")

    assert response["ok"] is False
    assert len(net.calls) == 1


def test_redirect_to_tricky_ip_is_blocked(net):
    net.pages["https://example.com/"] = FakeResponse(
        b"", status=302, headers={"Location": "http://2130706433/"}
    )
    response = run("fetch https://example.com/")
    assert response["ok"] is False
    assert len(net.calls) == 1


def test_redirect_to_public_page_is_followed(net):
    net.pages["https://example.com/"] = FakeResponse(
        b"", status=302, headers={"Location": "/new-place"}
    )
    net.pages["https://example.com/new-place"] = FakeResponse("<p>Новая страница</p>")

    response = run("fetch https://example.com/")

    assert response["ok"] is True
    assert response["result"] == "Новая страница"
    assert [c["url"] for c in net.calls] == ["https://example.com/", "https://example.com/new-place"]


def test_more_than_three_redirects_is_an_error(net):
    """Максимум 3 редиректа: четвёртый — ошибка."""
    for i in range(4):
        net.pages[f"https://example.com/{i}"] = FakeResponse(
            b"", status=302, headers={"Location": f"https://example.com/{i + 1}"}
        )
    net.pages["https://example.com/4"] = FakeResponse("<p>далеко</p>")

    response = run("fetch https://example.com/0")

    assert response["ok"] is False
    assert "редиректов" in response["error"]
    assert len(net.calls) == 4  # исходный запрос + 3 редиректа


def test_three_redirects_are_still_allowed(net):
    for i in range(3):
        net.pages[f"https://example.com/{i}"] = FakeResponse(
            b"", status=302, headers={"Location": f"https://example.com/{i + 1}"}
        )
    net.pages["https://example.com/3"] = FakeResponse("<p>дошли</p>")

    response = run("fetch https://example.com/0")

    assert response["ok"] is True and response["result"] == "дошли"


def test_redirect_to_private_name_via_dns_is_blocked(net):
    net.pages["https://example.com/"] = FakeResponse(
        b"", status=302, headers={"Location": "http://intranet.local/secret"}
    )
    response = run("fetch https://example.com/")
    assert response["ok"] is False
    assert len(net.calls) == 1


# ---------- web.fetch: запрещённые адреса ----------

@pytest.mark.parametrize("url", [
    "http://127.0.0.1/",
    "http://localhost/",
    "http://192.168.0.1/",
    "http://10.0.0.1/",
    "http://172.16.0.1/",
    "http://169.254.169.254/",
    "http://[::1]/",
    "file:///etc/passwd",
    "file://C:/Windows/win.ini",
    "ftp://example.com/",
])
def test_fetch_blocks_forbidden_urls_without_network(url, net):
    response = run(f"fetch {url}")
    assert response["ok"] is False
    assert response["error"]
    assert "untrusted" not in response
    assert net.calls == []


def test_fetch_requires_full_address(net):
    assert run("fetch example.com")["ok"] is False
    assert run("fetch")["ok"] is False


def test_fetch_strips_quotes(net):
    net.pages["https://example.com/"] = FakeResponse("<p>в кавычках</p>")
    assert run('fetch "https://example.com/"')["result"] == "в кавычках"


# ---------- web.search: ddgs -> Wikipedia -> Brave ----------

class FakeDDGS:
    """Подмена библиотеки ddgs: отвечает по бэкендам, записывает вызовы.

    by_backend — {бэкенд: список результатов | Exception | "no results"}.
    По умолчанию yahoo отдаёт нормальные https-результаты, остальные пусты.
    """

    default_results = [
        {"title": "Документация Python", "href": "https://docs.python.org/3/",
         "body": "Официальная документация Python 3."},
        {"title": "Второй результат", "href": "https://example.com/second", "body": ""},
    ]

    def __init__(self):
        self.init_args = []
        self.calls = []
        self.by_backend = {"yahoo": list(self.default_results)}
        self.results = None  # если задано — один ответ на любой бэкенд
        self.error = None    # если задано — ошибка на любом бэкенде

    def answer(self, backend: str):
        """Ответ для бэкенда: список результатов или исключение."""
        if self.error is not None:
            return self.error
        if self.results is not None:
            return self.results
        if backend in self.by_backend:
            return self.by_backend[backend]
        return "no results"

    def module(self):
        fake = self

        class DDGS:
            def __init__(self, *args, **kwargs):
                fake.init_args.append({"args": args, "kwargs": kwargs})

            def text(self, query, **kwargs):
                backend = kwargs.get("backend", "auto")
                fake.calls.append({"query": query, "backend": backend, "kwargs": kwargs})
                answer = fake.answer(backend)
                if isinstance(answer, Exception):
                    raise answer
                if answer == "no results":
                    raise FakeDDGSException("No results found")
                return list(answer)

        class Module:
            pass

        module = Module()
        module.DDGS = DDGS
        return module


class FakeDDGSException(Exception):
    """Имитация ddgs.exceptions.DDGSException."""


class RatelimitException(FakeDDGSException):
    """Имитация ddgs.exceptions.RatelimitException (имя важно для сообщения)."""


class TimeoutException(FakeDDGSException):
    """Имитация ddgs.exceptions.TimeoutException."""


# Порядок бэкендов по умолчанию: тесты не зависят от локального data/config.json
# (он защищённый и не обновляется вместе с кодом — у пользователя там может
# остаться старый список с bing).
DEFAULT_BACKENDS_FOR_TESTS = ["yahoo", "brave", "duckduckgo", "mojeek"]


@pytest.fixture
def search_env(monkeypatch):
    """Поиск без сети и без пауз: ddgs подменён, бэкенды — порядок по умолчанию."""
    fake = FakeDDGS()
    monkeypatch.setattr(web_module, "_ddgs_module", fake.module)
    monkeypatch.setattr(web_module, "_configured_backends",
                        lambda: list(DEFAULT_BACKENDS_FOR_TESTS))
    monkeypatch.setattr(web_module, "SEARCH_TIMES", [])
    monkeypatch.setattr(web_module, "FAILED_BACKENDS", {})
    monkeypatch.setattr(web_module, "LAST_URLS", [])
    monkeypatch.setattr(web_module, "DDGS_NOTES", [])
    monkeypatch.setattr(web_module.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(web_module.safety, "_getaddrinfo", lambda host, port, type=None: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "",
         ("127.0.0.1" if host == "localhost" or host.endswith(".local") else PUBLIC_IP,
          port or 80))])

    def no_real_download(url, *args, **kwargs):
        raise AssertionError(f"поиск ушёл в настоящую сеть: {url} (нужен wiki_net)")

    monkeypatch.setattr(web_module, "_download", no_real_download)
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    return fake


class FakeSearchNet:
    """Сеть для запасных источников (Wikipedia, Brave): ответы по адресу и вызовы."""

    def __init__(self):
        self.pages = {}
        self.calls = []

    def download(self, url, max_bytes, timeout, max_redirects, headers=None):
        """Подмена web_module._download: запросы в сеть не уходят."""
        clean = {key: value for key, value in (headers or {}).items() if key != "User-Agent"}
        self.calls.append({"url": url, "timeout": timeout, "max_bytes": max_bytes,
                           "max_redirects": max_redirects, "headers": clean})
        page = self.pages.get(url)
        if page is None:
            raise AssertionError(f"неожиданный запрос: {url}")
        body = page.body if isinstance(page, FakeResponse) else str(page).encode("utf-8")
        return body.decode("utf-8"), url


@pytest.fixture
def wiki_net(monkeypatch, search_env):
    """Подменяет _download для Wikipedia и Brave (запросы в сеть не уходят)."""
    fake = FakeSearchNet()
    monkeypatch.setattr(web_module, "_download", fake.download)
    return fake


def test_search_uses_ddgs_with_required_parameters(search_env):
    response = run("search python 3.12")

    assert response["ok"] is True and response["untrusted"] is True
    # Бэкенд — первый из data/config.json (yahoo), backend="auto" не используется.
    assert search_env.calls == [{"query": "python 3.12", "backend": "yahoo",
                                "kwargs": {"max_results": 5, "backend": "yahoo"}}]
    assert search_env.init_args == [{"args": (), "kwargs": {"timeout": 10, "verify": True}}]
    assert "auto" not in web_module._configured_backends()
    lines = response["result"].splitlines()
    assert lines[0] == "1. Документация Python — https://docs.python.org/3/"
    assert lines[1].strip() == "Официальная документация Python 3."
    assert lines[2] == "2. Второй результат — https://example.com/second"
    assert lines[-1] == "Источник: ddgs"
    assert web_module.LAST_URLS == ["https://docs.python.org/3/", "https://example.com/second"]


def test_search_body_is_trimmed_to_300_chars(search_env):
    search_env.results = [{"title": "Длинный", "href": "https://example.com/long",
                           "body": "я" * 500}]
    result = run("search длинный")["result"]
    body_line = result.splitlines()[1].strip()
    assert len(body_line) == web_module.BODY_LIMIT == 300
    assert body_line == "я" * 300


def test_search_limited_to_five_results(search_env):
    search_env.results = [
        {"title": f"Результат {i}", "href": f"https://example.com/{i}", "body": ""}
        for i in range(8)
    ]
    result = run("search много")["result"]
    assert "Результат 4" in result and "Результат 5" not in result
    assert web_module.MAX_RESULTS == 5
    assert search_env.calls[0]["kwargs"]["max_results"] == 5


def test_search_empty_query_and_empty_results(search_env, wiki_net):
    assert run("search")["ok"] is False

    # Все бэкенды ddgs пусты ("No results found"), Wikipedia пусто, Brave пропущен.
    search_env.results = []
    wiki_net.pages[web_module._wikipedia_url("пусто")] = FakeResponse(
        json.dumps(["пусто", [], [], []])
    )
    response = run("search пусто")

    assert response["ok"] is False
    assert "не дал результатов" in response["error"]
    # Все 4 бэкенда из конфига: yahoo, brave, duckduckgo, mojeek.
    assert [call["backend"] for call in search_env.calls] == [
        "yahoo", "brave", "duckduckgo", "mojeek"]
    assert "ddgs[yahoo]: нет результатов" in response["error"]
    assert "ddgs[duckduckgo]: нет результатов" in response["error"]
    assert "ddgs[mojeek]: нет результатов" in response["error"]
    assert "wikipedia: пустой ответ" in response["error"]
    assert "brave: BRAVE_API_KEY не задан" in response["error"]


def test_search_ratelimit_falls_back_to_wikipedia(search_env, wiki_net):
    search_env.error = RatelimitException("202 Ratelimit")
    wiki_net.pages[web_module._wikipedia_url("python")] = FakeResponse(json.dumps(
        ["python", ["Python (язык программирования)"],
         ["Язык программирования высокого уровня."],
         ["https://ru.wikipedia.org/wiki/Python"]]
    ))

    response = run("search python")

    assert response["ok"] is True and response["untrusted"] is True
    lines = response["result"].splitlines()
    assert lines[0] == "1. Python (язык программирования) — https://ru.wikipedia.org/wiki/Python"
    assert lines[1].strip() == "Язык программирования высокого уровня."
    ddgs_line = next(line for line in lines if line.startswith("ddgs: "))
    assert ddgs_line.startswith("ddgs: ddgs[yahoo]: превышен лимит запросов (ratelimit)")
    assert ddgs_line.endswith("ddgs[mojeek]: превышен лимит запросов (ratelimit)")
    assert "Источник: wikipedia" in lines
    assert web_module.LAST_URLS == ["https://ru.wikipedia.org/wiki/Python"]


def test_search_ddgs_timeout_falls_back(search_env, wiki_net):
    search_env.error = TimeoutException("timed out")
    wiki_net.pages[web_module._wikipedia_url("python")] = FakeResponse(json.dumps(
        ["python", ["Python"], ["Язык."], ["https://ru.wikipedia.org/wiki/Python"]]
    ))
    result = run("search python")["result"]
    assert "ddgs: ddgs[yahoo]: таймаут; ddgs[brave]: таймаут; ddgs[duckduckgo]: таймаут; ddgs[mojeek]: таймаут" in result
    assert "Источник: wikipedia" in result
    assert [call["backend"] for call in search_env.calls] == [
        "yahoo", "brave", "duckduckgo", "mojeek"]


def test_search_ddgs_not_installed(search_env, wiki_net, monkeypatch):
    """Библиотеки ddgs нет (ImportError) — идём к Wikipedia, причина в ответе."""
    def missing():
        raise ImportError("No module named 'ddgs'")

    monkeypatch.setattr(web_module, "_ddgs_module", missing)
    wiki_net.pages[web_module._wikipedia_url("python")] = FakeResponse(json.dumps(
        ["python", ["Python"], ["Язык."], ["https://ru.wikipedia.org/wiki/Python"]]
    ))

    response = run("search python")

    assert response["ok"] is True
    assert "ddgs: библиотека ddgs не установлена" in response["result"]
    assert "Источник: wikipedia" in response["result"]


def test_search_cyrillic_uses_russian_wikipedia(search_env, wiki_net):
    """Кириллица -> ru.wikipedia.org, латиница -> en.wikipedia.org."""
    assert web_module._wikipedia_lang("котики") == "ru"
    assert web_module._wikipedia_lang("python") == "en"
    assert web_module._wikipedia_lang("123") == "ru"

    search_env.error = RatelimitException("лимит")
    url = web_module._wikipedia_url("котики")
    assert url.startswith("https://ru.wikipedia.org/w/api.php?") and "action=opensearch" in url
    wiki_net.pages[url] = FakeResponse(json.dumps(
        ["котики", ["Кошка"], ["Домашнее животное."], ["https://ru.wikipedia.org/wiki/Кошка"]]
    ))

    response = run("search котики")

    assert response["ok"] is True
    # Кириллица в пути перед показом/переходом кодируется.
    assert "1. Кошка — https://ru.wikipedia.org/wiki/%D0%9A%D0%BE%D1%88%D0%BA%D0%B0" \
        in response["result"]
    assert web_module.LAST_URLS == ["https://ru.wikipedia.org/wiki/%D0%9A%D0%BE%D1%88%D0%BA%D0%B0"]
    # Запрос в Wikipedia ушёл на ru-домен и без лишних заголовков.
    assert wiki_net.calls[0]["url"].startswith("https://ru.wikipedia.org/")


def test_search_skips_localhost_and_private_links(search_env):
    """Ссылка на localhost/приватную сеть/не http выкидывается до показа."""
    search_env.results = [
        {"title": "Локальный админ", "href": "http://localhost/admin", "body": "плохо"},
        {"title": "Роутер", "href": "http://192.168.0.1/", "body": ""},
        {"title": "Файл", "href": "file:///etc/passwd", "body": ""},
        {"title": "Хитрый IP", "href": "http://2130706433/", "body": ""},
        {"title": "Хороший сайт", "href": "https://example.com/good", "body": "описание"},
    ]

    response = run("search тест")

    assert response["ok"] is True
    result = response["result"]
    assert "1. Хороший сайт — https://example.com/good" in result
    for bad in ("localhost", "192.168.0.1", "file://", "2130706433"):
        assert bad not in result
    # localhost, 192.168.0.1, file://, 2130706433 — и причины видны.
    assert "Пропущено недопустимых ссылок: 4 (локальная сеть — 3, не http/https — 1)" in result
    assert web_module.LAST_URLS == ["https://example.com/good"]


def test_search_all_links_rejected_is_an_error(search_env, wiki_net):
    search_env.results = [{"title": "Плохой", "href": "http://127.0.0.1/", "body": ""}]
    wiki_net.pages[web_module._wikipedia_url("тест")] = FakeResponse("[]")
    response = run("search тест")
    assert response["ok"] is False
    assert "отброшены" in response["error"]


def test_search_uses_brave_when_key_is_set(search_env, wiki_net, monkeypatch):
    search_env.error = TimeoutException("таймаут")
    monkeypatch.setenv("BRAVE_API_KEY", "brave-secret-key-123")
    wiki_net.pages[web_module._wikipedia_url("python")] = FakeResponse("не json")
    brave_url = web_module._brave_url("python")
    wiki_net.pages[brave_url] = FakeResponse(json.dumps({"web": {"results": [
        {"title": "Brave результат", "url": "https://example.com/brave",
         "description": "Найдено Brave."}
    ]}}))

    response = run("search python")

    assert response["ok"] is True
    result = response["result"]
    assert "1. Brave результат — https://example.com/brave" in result
    assert "Найдено Brave." in result
    assert "ddgs: ddgs[yahoo]: таймаут" in result
    assert "wikipedia:" in result
    assert "Источник: brave" in result
    # Ключ ушёл только на api.search.brave.com, в ответе его нет.
    brave_calls = [c for c in wiki_net.calls if "api.search.brave.com" in c["url"]]
    assert len(brave_calls) == 1
    headers = {k.lower(): v for k, v in brave_calls[0]["headers"].items()}
    assert headers.get("x-subscription-token") == "brave-secret-key-123"


def test_search_brave_key_never_appears_in_result_or_log(search_env, wiki_net, monkeypatch):
    """Ключ Brave не попадает ни в ответ, ни в data/logs/athena.log."""
    from core import log as athena_log

    secret = "brave-secret-key-XYZ"
    monkeypatch.setenv("BRAVE_API_KEY", secret)
    search_env.error = RatelimitException("лимит")
    wiki_net.pages[web_module._wikipedia_url("python")] = FakeResponse("[]")
    # Ошибка Brave «эхом» возвращает ключ — он всё равно должен быть вырезан.
    monkeypatch.setattr(web_module, "_download", lambda *args, **kwargs: (
        (_ for _ in ()).throw(ValueError(f"HTTP 401 for token {secret}"))))

    response = run("search python")

    assert response["ok"] is False
    assert secret not in response["error"]
    log_text = athena_log.LOG_FILE.read_text(encoding="utf-8") if athena_log.LOG_FILE.exists() else ""
    assert secret not in log_text
    assert "brave:" in response["error"]


def test_search_respects_pause_and_minute_limit(monkeypatch, search_env):
    """Пауза не меньше 2 с между поисками и лимит 10 поисков в минуту."""
    sleeps = []
    clock = {"now": 1000.0}
    monkeypatch.setattr(web_module.time, "sleep", lambda seconds: sleeps.append(seconds))
    monkeypatch.setattr(web_module.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(web_module, "SEARCH_TIMES", [])

    web_module.search("раз")
    clock["now"] += 0.5  # прошло меньше 2 секунд
    web_module.search("два")
    assert sleeps == [1.5]  # дождались паузы ровно 2 секунды
    assert web_module.SEARCH_PAUSE == 2.0

    # 10 поисков в минуту: после десятого следующий сразу — отказ.
    sleeps.clear()
    clock["now"] = 2000.0
    web_module.SEARCH_TIMES.clear()
    for i in range(10):
        clock["now"] = 2000.0 + i * 2.0
        web_module.search(f"запрос {i}")
    clock["now"] = 2000.0 + 10 * 2.0
    response = run("search ещё раз")
    assert response["ok"] is False
    assert "10 в минуту" in response["error"]
    # Спустя минуту поиск снова разрешён.
    clock["now"] += 61.0
    assert run("search снова")["ok"] is True


def test_fetch_by_number_after_search(search_env, net):
    """search запоминает ссылки: «fetch 1» открывает первый результат (через наш fetch)."""
    search_env.results = [{"title": "Док", "href": "https://docs.python.org/3/", "body": ""}]
    net.pages["https://docs.python.org/3/"] = FakeResponse("<p>Python 3 docs</p>")

    search = run("search python")
    page = run("fetch 1")

    assert search["ok"] is True and page["ok"] is True
    assert page["result"] == "Python 3 docs"
    assert run("fetch 99")["ok"] is False


def test_ddgs_extract_is_never_used_for_reading_pages():
    """Страницы читаем только своим fetch: в модуле нет вызовов extract() из ddgs."""
    source = Path(web_module.__file__).read_text(encoding="utf-8")
    assert ".extract(" not in source
    assert "ddgs.extract" not in source
    assert "verify=False" not in source and "verify = False" not in source
    assert "verify=True" in source


# ---------- прочее по протоколу ----------

def test_unknown_action_and_empty_input(net):
    assert run("")["ok"] is False
    assert run("скачай https://example.com/")["ok"] is False
    assert net.calls == []


def test_manifest_describes_actions():
    import json

    manifest = json.loads((Path(__file__).with_name("manifest.json")).read_text(encoding="utf-8"))
    assert manifest["name"] == "web"
    assert set(manifest["actions"]) == {"fetch", "search"}


# ---------- HTTPS: системные корни, запасной certifi, строгая проверка ----------

def _cert_error():
    """Такая же ошибка, какую Windows отдаёт при отсутствии корневого сертификата."""
    return ssl.SSLCertVerificationError(1, "unable to get local issuer certificate")


@pytest.fixture
def tls(monkeypatch):
    """Подменяет контексты SSL и открывалку: запросы в сеть не уходят."""
    calls = []

    class FakeTLS:
        def __init__(self):
            self.calls = calls
            self.error = _cert_error()  # чем «падает» каждая попытка
            self.error_first_n = 1      # сколько первых попыток падают

        def opener(self, context, server_hostname=None):
            index = len(calls)
            outer = self

            class FakeOpener:
                def open(self, request, timeout=None):
                    calls.append({"context": context, "server_hostname": server_hostname,
                                  "url": request.full_url, "timeout": timeout})
                    if index < outer.error_first_n:
                        raise URLError(outer.error)
                    return FakeResponse("<p>Готово</p>")

            return FakeOpener()

    fake = FakeTLS()
    monkeypatch.setattr(web_module, "_opener", fake.opener)
    monkeypatch.setattr(web_module, "LAST_URLS", [])
    monkeypatch.setattr(safety, "_getaddrinfo", lambda host, port, type=None: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, port or 80))])
    return fake


def test_https_uses_strict_system_context_first(tls):
    tls.error_first_n = 0  # системный контекст подошёл

    response = run("fetch https://example.com/")

    assert response["ok"] is True
    assert len(tls.calls) == 1
    context = tls.calls[0]["context"]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    # Для проверки сертификата и SNI передаётся исходный домен, а не IP.
    assert tls.calls[0]["server_hostname"] == "example.com"


def test_https_retries_with_certifi_once_after_cert_error(tls):
    """Системный контекст упал с SSLCertVerificationError -> ровно один повтор с certifi."""
    tls.error_first_n = 1

    response = run("fetch https://example.com/page")

    assert response["ok"] is True and response["result"] == "Готово"
    assert len(tls.calls) == 2
    first, second = tls.calls
    assert first["context"].verify_mode == ssl.CERT_REQUIRED
    assert second["context"].verify_mode == ssl.CERT_REQUIRED
    assert second["context"].check_hostname is True
    # Запасной контекст загружен из certifi.
    assert second["context"] is not first["context"]
    assert second["server_hostname"] == first["server_hostname"] == "example.com"


def test_fallback_context_is_called_once_and_loaded_from_certifi(tls, monkeypatch):
    """_certifi_context вызывается ровно один раз и строит контекст с cafile=certifi."""
    tls.error_first_n = 1
    calls = []
    original = web_module._certifi_context

    def spy():
        calls.append(1)
        return original()

    monkeypatch.setattr(web_module, "_certifi_context", spy)

    assert run("fetch https://example.com/")["ok"] is True
    assert len(calls) == 1

    # Проверяем сам запасной контекст: cafile берётся из certifi.where().
    seen = {}
    real_create = ssl.create_default_context

    def spy_create(*args, **kwargs):
        seen.update(kwargs)
        return real_create(*args, **kwargs)

    monkeypatch.setattr(web_module.ssl, "create_default_context", spy_create)
    context = original()
    assert seen["cafile"] == web_module.certifi.where()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_no_second_retry_when_both_contexts_fail(tls):
    """Оба контекста упали: двух попыток достаточно, третьей нет."""
    tls.error_first_n = 99

    response = run("fetch https://example.com/private")

    assert response["ok"] is False
    assert len(tls.calls) == 2  # системный + один запасной
    assert "example.com" in response["error"]
    assert "HTTPS" in response["error"]
    assert "антивирус" in response["error"]
    assert "корневого сертификата" in response["error"]


def test_other_network_errors_do_not_trigger_certifi_retry(tls):
    """Не сертификатная ошибка (таймаут, обрыв) — повтора с certifi нет."""
    tls.error = URLError("сеть недоступна")
    tls.error_first_n = 1

    response = run("fetch https://example.com/")

    assert response["ok"] is False
    assert "подключиться" in response["error"]
    assert len(tls.calls) == 1  # запасной контекст не трогали


def test_http_requests_do_not_create_ssl_contexts(tls, net):
    """Для http контексты SSL не создаются и проверка сертификата не при чём."""
    net.pages["http://example.com/"] = FakeResponse("<p>Простой http</p>")


    response = run("fetch http://example.com/")

    assert response["ok"] is True
    assert tls.calls == []


def test_server_hostname_is_original_domain_even_for_ip_connection():
    """_Connection: SNI и проверка сертификата видят домен, даже если подключаемся по IP."""
    conn = web_module._Connection("93.184.216.34", 443, context=ssl.create_default_context(),
                                  server_hostname="example.com")
    assert conn.server_hostname == "example.com"
    assert conn._context.verify_mode == ssl.CERT_REQUIRED
    assert conn._context.check_hostname is True


def test_ipv6_host_is_unwrapped_for_socket(monkeypatch):
    """IPv6-литерал в скобках снимается перед подключением (иначе socket не поймёт)."""
    conn = web_module._Connection("[::1]", 443, context=ssl.create_default_context(),
                                  server_hostname="example.com")
    seen = {}

    def fake_super_connect(self):
        seen["host"] = self.host

    monkeypatch.setattr(http.client.HTTPSConnection, "connect", fake_super_connect)
    conn.connect()
    assert seen["host"] == "::1"


def test_ssl_verification_is_never_disabled_in_web_module():
    """В коде модуля нет отключения проверки сертификата (grep по исходнику)."""
    source = Path(web_module.__file__).read_text(encoding="utf-8")
    # Иначе в проверке сработают сами эти строки, если они есть в модуле.
    for forbidden in ("verify=False", "verify = False", "CERT_NONE",
                      "_create_unverified_context", "check_hostname=False",
                      "check_hostname = False"):
        assert forbidden not in source, f"в модуле web нельзя: {forbidden}"
    # А строгие настройки — есть.
    assert "create_default_context()" in source
    assert "create_default_context(cafile=certifi.where())" in source


def test_no_disabled_certificate_checks_in_repo_modules():
    """Во всех модулях (не тестах) нет отключения проверки сертификата."""
    for path in list((ROOT / "modules").rglob("*.py")) + list((ROOT / "core").rglob("*.py")):
        if path.name.startswith("test_"):
            continue
        source = path.read_text(encoding="utf-8")
        for forbidden in ("verify=False", "CERT_NONE", "_create_unverified_context",
                          "check_hostname=False", "check_hostname = False"):
            assert forbidden not in source, f"{path}: нельзя {forbidden}"


def test_requirements_has_certifi():
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    lines = [line.strip() for line in requirements.splitlines()]
    assert any(line.startswith("certifi") for line in lines), lines


# ---------- поиск через ddgs: порядок бэкендов и запасные пути ----------

def test_search_yahoo_gives_result_on_first_try(search_env):
    """yahoo отвечает с первой попытки: других бэкендов не трогаем, пауз нет."""
    sleep_calls = []
    search_env.by_backend = {"yahoo": [
        {"title": "Погода во Львове", "href": "https://weather.example.com/lviv",
         "body": "Сегодня +5, облачно."}]}
    # Подменяем sleep, чтобы убедиться: между попытками пауз не было.
    real_sleep = web_module.time.sleep
    web_module.time.sleep = lambda seconds: sleep_calls.append(seconds)
    try:
        response = run("search погода Львов")
    finally:
        web_module.time.sleep = real_sleep

    assert response["ok"] is True
    assert [call["backend"] for call in search_env.calls] == ["yahoo"]
    assert "1. Погода во Львове — https://weather.example.com/lviv" in response["result"]
    assert "Сегодня +5, облачно." in response["result"]
    assert "Источник: ddgs" in response["result"]
    assert sleep_calls == []  # первая попытка удалась — пауз не было
    assert web_module.FAILED_BACKENDS == {}


def test_search_yahoo_empty_brave_relative_links_then_duckduckgo(search_env):
    """yahoo пуст, brave дал только относительные ссылки -> берём duckduckgo."""
    search_env.by_backend = {
        "brave": [{"title": "Brave относительный", "href": "/go/v1/redirect?url=x",
                   "body": ""}],
        "duckduckgo": [{"title": "Нормальный результат", "href": "https://example.com/ok",
                        "body": "Описание."}],
    }

    response = run("search погода Львов")

    assert response["ok"] is True
    assert [call["backend"] for call in search_env.calls] == ["yahoo", "brave", "duckduckgo"]
    result = response["result"]
    assert "1. Нормальный результат — https://example.com/ok" in result
    assert "/go/v1/" not in result  # относительные ссылки не показываем
    assert "ddgs[yahoo]: нет результатов" in result
    assert "ddgs[brave]: только относительные ссылки" in result
    assert "Источник: ddgs" in result
    # Неудачные бэкенды запомнены в сессии: yahoo и brave.
    assert set(web_module.FAILED_BACKENDS) == {"yahoo", "brave"}


def test_search_all_backends_empty_gives_clear_message(search_env, wiki_net):
    """Все бэкенды пусты, Wikipedia пуста, ключа Brave нет — понятное сообщение."""
    search_env.results = []  # No results found на любом бэкенде
    wiki_net.pages[web_module._wikipedia_url("погода Львов")] = FakeResponse(
        json.dumps(["погода Львов", [], [], []])
    )

    response = run("search погода Львов")

    assert response["ok"] is False
    message = response["error"]
    assert message.startswith("поиск не дал результатов:")
    for backend in ("yahoo", "brave", "duckduckgo", "mojeek"):
        assert f"ddgs[{backend}]: нет результатов" in message
    assert "wikipedia: пустой ответ" in message
    assert "brave: BRAVE_API_KEY не задан, шаг пропущен" in message


def test_search_pause_two_seconds_between_backend_attempts(search_env, wiki_net, monkeypatch):
    """Пауза не меньше 2 секунд между попытками бэкендов."""
    sleeps = []
    clock = {"now": 1000.0}
    monkeypatch.setattr(web_module.time, "sleep", lambda seconds: sleeps.append(seconds))
    monkeypatch.setattr(web_module.time, "monotonic", lambda: clock["now"])
    search_env.by_backend = {}  # все пусты
    wiki_net.pages[web_module._wikipedia_url("тест")] = FakeResponse("[]")

    response = run("search тест")

    # Yahoo -> brave -> duckduckgo -> mojeek: между 4 попытками 3 паузы по 2 с.
    assert len(sleeps) == 3  # 4 попытки, 3 паузы
    assert all(2.0 <= value <= web_module.SEARCH_PAUSE + 1 for value in sleeps)
    assert response["ok"] is False


def test_failed_backends_are_remembered_and_not_retried(search_env, monkeypatch):
    """Бэкенд, который не сработал, в следующих запросах пропускается."""
    clock = {"now": 1000.0}
    monkeypatch.setattr(web_module.time, "monotonic", lambda: clock["now"])
    search_env.by_backend = {
        "duckduckgo": [{"title": "Результат ddg", "href": "https://example.com/b", "body": ""}]
    }

    first = run("search раз")
    assert first["ok"] is True
    assert [call["backend"] for call in search_env.calls] == ["yahoo", "brave", "duckduckgo"]
    assert set(web_module.FAILED_BACKENDS) == {"yahoo", "brave"}
    assert clock["now"] == 1000.0  # время отмечено текущим monotonic

    search_env.calls.clear()
    clock["now"] += 65.0  # прошло больше минуты, но меньше 10
    second = run("search два")
    assert second["ok"] is True
    # yahoo и brave повторно не пробуем.
    assert [call["backend"] for call in search_env.calls] == ["duckduckgo"]
    assert "ddgs[yahoo]: пропущен" in second["result"]


def test_failed_backends_are_forgotten_after_ten_minutes(search_env, monkeypatch):
    """Через 10 минут бэкенды снова пробуем."""
    clock = {"now": 1000.0}
    monkeypatch.setattr(web_module.time, "monotonic", lambda: clock["now"])
    search_env.by_backend = {
        "duckduckgo": [{"title": "Результат ddg", "href": "https://example.com/b", "body": ""}]
    }

    run("search раз")
    assert set(web_module.FAILED_BACKENDS) == {"yahoo", "brave"}

    clock["now"] += web_module.BACKEND_FAIL_TTL + 1  # прошло больше 10 минут
    search_env.calls.clear()
    search_env.by_backend = {"yahoo": [
        {"title": "Yahoo снова работает", "href": "https://example.com/y", "body": ""}]}
    result = run("search два")
    assert [call["backend"] for call in search_env.calls] == ["yahoo"]
    assert "Yahoo снова работает" in result["result"]
    assert "yahoo" not in web_module.FAILED_BACKENDS


def test_search_backends_order_comes_from_config(monkeypatch, search_env):
    """Порядок бэкендов берётся из data/config.json -> search.backends."""
    monkeypatch.setattr(web_module, "_configured_backends", lambda: ["mojeek", "yahoo"])
    search_env.by_backend = {"mojeek": [
        {"title": "Mojeek", "href": "https://example.com/m", "body": ""}]}

    result = run("search тест")

    assert search_env.calls[0]["backend"] == "mojeek"
    assert "Mojeek" in result["result"]


def test_configured_backends_reads_real_config_and_falls_back(monkeypatch):
    """_configured_backends читает load_config().search.backends, иначе DEFAULT_BACKENDS."""
    monkeypatch.setattr(web_module, "load_config",
                        lambda: {"search": {"backends": ["mojeek", "yahoo"]}})
    assert web_module._configured_backends() == ["mojeek", "yahoo"]
    monkeypatch.setattr(web_module, "load_config", lambda: {})
    assert web_module._configured_backends() == list(web_module.DEFAULT_BACKENDS)
    monkeypatch.setattr(web_module, "load_config", lambda: {"search": {"backends": []}})
    assert web_module._configured_backends() == list(web_module.DEFAULT_BACKENDS)


def test_real_config_has_default_backend_order():
    """Порядок по умолчанию: код, DEFAULTS и шаблон data/config.json совпадают.

    Локальный data/config.json не проверяем: он защищённый (не обновляется)
    и у пользователя может остаться старый список с bing — тогда поиск
    пропустит bing с заметкой, а не сломается.
    """
    from core.config import DEFAULTS

    expected = ["yahoo", "brave", "duckduckgo", "mojeek"]
    assert list(web_module.DEFAULT_BACKENDS) == expected
    assert DEFAULTS["search"]["backends"] == expected
    assert "bing" not in expected


# ---------- URL с кириллицей ----------

def test_encode_url_cyrillic_path_and_domain():
    """Кириллица в пути -> %XX, домен -> punycode; обычные адреса не меняются."""
    assert web_module._encode_url("https://ru.wikipedia.org/wiki/Кошка") == \
        "https://ru.wikipedia.org/wiki/%D0%9A%D0%BE%D1%88%D0%BA%D0%B0"
    assert web_module._encode_url("https://пример.рф/путь/файл") == \
        "https://xn--e1afmkfd.xn--p1ai/%D0%BF%D1%83%D1%82%D1%8C/%D1%84%D0%B0%D0%B9%D0%BB"
    assert web_module._encode_url("https://example.com/a?q=погода львов") == \
        "https://example.com/a?q=%D0%BF%D0%BE%D0%B3%D0%BE%D0%B4%D0%B0%20%D0%BB%D1%8C%D0%B2%D0%BE%D0%B2"
    # Уже закодированный адрес не портится, порт сохраняется.
    assert web_module._encode_url("https://example.com:8443/a%20b/c?x=1&y=%D0%9A") == \
        "https://example.com:8443/a%20b/c?x=1&y=%D0%9A"


def test_fetch_cyrillic_url_is_encoded_before_request(net):
    """fetch с кириллицей в адресе кодирует путь и домен до запроса."""
    encoded = "https://xn--e1afmkfd.xn--p1ai/%D0%BF%D1%83%D1%82%D1%8C"
    net.pages[encoded] = FakeResponse("<p>Русская страница</p>")
    safety_getaddrinfo = web_module.safety._getaddrinfo

    def fake_dns(host, port, type=None):
        # Домен пришёл в punycode.
        assert host == "xn--e1afmkfd.xn--p1ai"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, port or 80))]

    web_module.safety._getaddrinfo = fake_dns
    try:
        response = run("fetch https://пример.рф/путь")
    finally:
        web_module.safety._getaddrinfo = safety_getaddrinfo

    assert response["ok"] is True and response["result"] == "Русская страница"
    assert net.calls[0]["url"] == encoded


def test_search_result_with_cyrillic_link_is_encoded(search_env):
    """Ссылка с кириллицей из поиска показывается и запоминается в закодированном виде."""
    search_env.results = [{"title": "Кошка", "href": "https://ru.wikipedia.org/wiki/Кошка",
                           "body": "Домашнее животное."}]
    result = run("search кошка")["result"]
    assert "1. Кошка — https://ru.wikipedia.org/wiki/%D0%9A%D0%BE%D1%88%D0%BA%D0%B0" in result
    assert web_module.LAST_URLS == ["https://ru.wikipedia.org/wiki/%D0%9A%D0%BE%D1%88%D0%BA%D0%B0"]


# ---------- этап 9: «все ссылки отброшены проверкой безопасного адреса» ----------

def test_search_ddgs_rejected_links_fall_back_to_wikipedia_with_reasons(search_env, wiki_net):
    """Все ссылки ddgs отброшены (ссылки на localhost) -> идём к Wikipedia и пишем причины."""
    search_env.results = [
        {"title": "Локальный админ", "href": "http://localhost/admin", "body": ""},
        {"title": "Роутер", "href": "http://192.168.0.1/", "body": ""},
    ]
    wiki_net.pages[web_module._wikipedia_url("погода Львов")] = FakeResponse(json.dumps(
        ["погода Львов", ["Погода во Львове"], ["Прогноз погоды."],
         ["https://ru.wikipedia.org/wiki/Погода"]]
    ))

    response = run("search погода Львов")

    assert response["ok"] is True, response["error"]
    result = response["result"]
    assert "1. Погода во Львове — https://ru.wikipedia.org/wiki/%D0%9F%D0%BE%D0%B3%D0%BE%D0%B4%D0%B0" in result
    assert "ddgs: все ссылки отброшены проверкой безопасного адреса" in result
    assert "локальная сеть — 2" in result
    assert "Источник: wikipedia" in result


def test_search_all_links_rejected_shows_count_and_reasons(search_env, wiki_net, monkeypatch):
    """Все источники без пригодных ссылок -> понятная ошибка с причинами."""
    def fake_dns(host, port, type=None):
        if host == "no-such-host.example":
            raise socket.gaierror("Name or service not known")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, port or 80))]

    monkeypatch.setattr(web_module.safety, "_getaddrinfo", fake_dns)
    search_env.results = [
        {"title": "Локальный", "href": "http://127.0.0.1/", "body": ""},
        {"title": "Не http", "href": "file:///etc/passwd", "body": ""},
        {"title": "Не в DNS", "href": "https://no-such-host.example/", "body": ""},
    ]
    wiki_net.pages[web_module._wikipedia_url("тест")] = FakeResponse(
        json.dumps(["тест", ["Локальный"], ["x"], ["http://192.168.0.1/"]])
    )

    response = run("search тест")

    assert response["ok"] is False
    error = response["error"]
    assert "все ссылки отброшены проверкой безопасного адреса" in error
    assert "локальная сеть — 1" in error
    assert "не http/https — 1" in error
    assert "адрес не найден в DNS — 1" in error
    assert "wikipedia: все ссылки отброшены проверкой безопасного адреса" in error


def test_search_fake_ip_vpn_hint_in_reason(search_env, wiki_net, monkeypatch):
    """VPN fake-IP (198.18.x.x) подсказывается в причине отказа ссылок."""
    def fake_dns(host, port, type=None):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.0.5", port or 80))]

    monkeypatch.setattr(web_module.safety, "_getaddrinfo", fake_dns)
    search_env.results = [{"title": "Погода", "href": "https://sinoptik.ua/", "body": ""}]
    wiki_net.pages[web_module._wikipedia_url("погода Львов")] = FakeResponse("[]")
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)

    response = run("search погода Львов")

    assert response["ok"] is False
    assert "198.18.x.x" in response["error"]
    assert "похоже на VPN fake-IP" in response["error"]


def test_search_skips_backends_missing_in_installed_ddgs(search_env, monkeypatch):
    """Бэкенда bing нет в ddgs 9.16.1 (он увёл бы в auto) — пропускаем с заметкой.

    В конфиге пользователя он ещё может быть — такой бэкенд не запрашиваем.
    """
    monkeypatch.setattr(web_module, "_configured_backends", lambda: ["bing", "brave"])
    search_env.by_backend = {
        "brave": [{"title": "Brave тут", "href": "https://example.com/brave", "body": ""}]
    }
    seen = []

    class FakeEnginesModule:
        ENGINES = {"text": {"yahoo": object(), "brave": object(), "duckduckgo": object()}}

    real_import = web_module.importlib.import_module

    def fake_import(name, *args, **kwargs):
        if name == "ddgs.engines":
            return FakeEnginesModule
        return real_import(name, *args, **kwargs)

    real_ddgs_module = web_module._ddgs_module

    def fake_ddgs_module():
        module = real_ddgs_module()
        module.__name__ = "ddgs"  # как настоящий модуль, чтобы фильтр бэкендов работал
        real_text = module.DDGS.text

        def text(self, query, **kwargs):
            seen.append(kwargs.get("backend"))
            return real_text(self, query, **kwargs)

        module.DDGS.text = text
        return module

    monkeypatch.setattr(web_module.importlib, "import_module", fake_import)
    monkeypatch.setattr(web_module, "_ddgs_module", fake_ddgs_module)

    response = run("search тест")

    assert response["ok"] is True, response["error"]
    assert "bing" not in seen  # в ddgs его нет — не запрашиваем
    assert "ddgs[bing]: нет в установленной ddgs, пропущен" in response["result"]
    assert "1. Brave тут — https://example.com/brave" in response["result"]


def test_search_protocol_relative_and_bare_www_links_are_fixed(search_env):
    """Ссылки вида //host/... и www.host/... из поиска превращаются в https://."""
    search_env.results = [
        {"title": "Протокол-относительная", "href": "//example.com/one", "body": ""},
        {"title": "Без схемы", "href": "www.example.com/two", "body": ""},
    ]

    response = run("search тест")

    assert response["ok"] is True, response["error"]
    assert "1. Протокол-относительная — https://example.com/one" in response["result"]
    assert "2. Без схемы — https://www.example.com/two" in response["result"]


def test_encode_url_keeps_brackets_for_ipv6_and_survives_bad_port():
    """IPv6-литерал сохраняет скобки, битый порт не роняет кодирование."""
    assert web_module._encode_url("https://[2606:4700::1]/x") == "https://[2606:4700::1]/x"
    assert web_module._encode_url("https://example.com:abc/x") == "https://example.com:abc/x"


def test_safe_url_bad_port_is_url_error_not_crash():
    """Битый порт в адресе — UrlError (ссылка отбрасывается), а не падение поиска."""
    with pytest.raises(UrlError):
        safe_url("https://example.com:abc/", resolve=lambda *a, **k: [])
