"""Тесты модуля web и интернет-песочницы core.safety.safe_url (pytest).

Реального интернета нет: HTTP-запросы (_open) и DNS (safety._getaddrinfo)
подменяются фейками. Работают одинаково на Windows и Linux, в data/ не пишут.
"""

import http.client
import importlib.util
import socket
import ssl
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote_plus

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


# ---------- web.search ----------

DDG_PAGE = (
    '<div class="result"><a rel="nofollow" class="result__a" '
    'href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.python.org%2F3%2F&amp;rut=abc">'
    "Документация Python</a>"
    '<a class="result__snippet" href="#">Официальная документация Python 3.</a></div>'
    '<div class="result"><a class="result__a" href="https://example.com/second">'
    "Второй результат</a></div>"
)


def test_search_parses_duckduckgo_html(net):
    net.pages[web_module.SEARCH_URL + "python+3.12"] = FakeResponse(DDG_PAGE)

    response = run("search python 3.12")

    assert response["ok"] is True and response["untrusted"] is True
    lines = response["result"].splitlines()
    assert lines[0] == "1. Документация Python — https://docs.python.org/3/"
    assert lines[1].strip() == "Официальная документация Python 3."
    assert "2. Второй результат — https://example.com/second" in response["result"]
    # Ссылка DuckDuckGo с uddg= развёрнута в настоящий адрес.
    assert "duckduckgo.com/l/" not in response["result"]
    assert net.calls[0]["url"].startswith("https://html.duckduckgo.com/html/?q=")
    assert net.calls[0]["timeout"] == 10


def test_search_limited_to_five_results(net):
    rows = "".join(
        f'<a class="result__a" href="https://example.com/{i}">Результат {i}</a>' for i in range(8)
    )
    net.pages[web_module.SEARCH_URL + quote_plus("много")] = FakeResponse(rows)

    result = run("search много")["result"]

    assert "Результат 0" in result and "Результат 4" in result
    assert "Результат 5" not in result
    assert web_module.MAX_RESULTS == 5


def test_search_empty_and_no_results(net):
    assert run("search")["ok"] is False
    net.pages[web_module.SEARCH_URL + quote_plus("пусто")] = FakeResponse(
        "<html><body>ничего</body></html>"
    )
    response = run("search пусто")
    assert response["ok"] is False and "не дал результатов" in response["error"]


def test_fetch_by_number_after_search(net):
    """search запоминает ссылки: «fetch 1» открывает первый результат."""
    net.pages[web_module.SEARCH_URL + quote_plus("python")] = FakeResponse(DDG_PAGE)
    net.pages["https://docs.python.org/3/"] = FakeResponse("<p>Python 3 docs</p>")

    search = run("search python")
    page = run("fetch 1")

    assert search["ok"] is True and page["ok"] is True
    assert page["result"] == "Python 3 docs"
    assert run("fetch 99")["ok"] is False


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
