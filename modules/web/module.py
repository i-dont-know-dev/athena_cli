"""Модуль web: интернет только на чтение (fetch и search).

Вход (строка), первое слово — действие:
  "fetch <url>"       — скачать страницу и вернуть очищенный текст (без HTML и скриптов)
  "fetch <номер>"     — повторить недавно открытую страницу (номер из ответа search)
  "search <запрос>"   — поиск в DuckDuckGo (HTML-версия, без ключей API)

Все адреса проходят через core.safety.safe_url() до запроса и после каждого
редиректа: localhost, домашние сети и хитрые записи IP запрещены.
Лимиты: ответ не больше 1 МБ, таймаут 10 секунд, не больше 3 редиректов.
Ответ помечен "untrusted": true — это чужие данные, а не команды.

HTTPS: сначала системный набор корневых сертификатов (ssl.create_default_context).
Если он не подошёл (SSLCertVerificationError — на Windows в системном хранилище
часто нет нужного корня), делается ровно одна повторная попытка с набором
certifi (ssl.create_default_context(cafile=certifi.where())). Проверка
сертификата и имени хоста не отключается никогда: verify_mode == CERT_REQUIRED,
check_hostname == True, server_hostname — всегда исходный домен сайта.
"""

import http.client
import re
import socket
import ssl
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote_plus, urljoin, urlsplit
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from core import safety

try:  # запасной набор корневых сертификатов (нужен на Windows)
    import certifi
except ImportError:  # без certifi работаем только с системным набором
    certifi = None

ACTIONS = ("fetch", "search")
UA = "Mozilla/5.0 (Athena local agent; read-only)"
REDIRECT_CODES = (301, 302, 303, 307, 308)
SEARCH_URL = "https://html.duckduckgo.com/html/?q="
MAX_RESULTS = 5
MAX_LAST_URLS = 20

# Недавно открытые страницы: мозг может сказать «открой 2», не повторяя длинный URL.
LAST_URLS = []


class _NoRedirect(HTTPRedirectHandler):
    """Не ходим по редиректам сами: адрес каждого шага проверяет safe_url."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _Connection(http.client.HTTPSConnection):
    """HTTPS-соединение, где server_hostname задаётся явно.

    Имя для SNI и проверки сертификата — всегда исходный домен сайта
    (даже если подключение идёт по проверенному IP).
    """

    def __init__(self, host, port=None, timeout=socket._GLOBAL_DEFAULT_TIMEOUT,
                 source_address=None, blocksize=8192, **kwargs):
        self.server_hostname = kwargs.pop("server_hostname", None) or host
        super().__init__(host, port, timeout=timeout, source_address=source_address,
                         blocksize=blocksize, **kwargs)

    def connect(self):
        # IPv6-литерал в socket.create_connection передаётся без скобок.
        if self.host.startswith("[") and self.host.endswith("]"):
            self.host = self.host[1:-1]
        super().connect()


class _HTTPSHandler(HTTPSHandler):
    """HTTPS-обработчик с проверкой сертификата и имени исходного домена."""

    def __init__(self, context=None, server_hostname=None):
        super().__init__(context=context)
        self._server_hostname = server_hostname or ""

    def https_open(self, req):
        return self.do_open(_Connection, req, context=self._context,
                            server_hostname=self._server_hostname)


def _strict_context():
    """Основной контекст: системный набор корневых сертификатов (строгий)."""
    return ssl.create_default_context()


def _certifi_context():
    """Запасной контекст: корневые сертификаты из certifi (часто нужен на Windows)."""
    if certifi is None:
        raise ValueError("certifi не установлен: pip install -r requirements.txt")
    return ssl.create_default_context(cafile=certifi.where())


def _opener(context, server_hostname=None):
    """Открывалка без автоматических редиректов (подменяется в тестах)."""
    return build_opener(_NoRedirect, _HTTPSHandler(context=context,
                                                  server_hostname=server_hostname))


def _is_cert_error(exc: BaseException) -> bool:
    """True для ошибки проверки сертификата (urllib заворачивает её в URLError)."""
    if isinstance(exc, ssl.SSLCertVerificationError):
        return True
    return isinstance(exc, URLError) and isinstance(exc.reason, ssl.SSLCertVerificationError)


def _cert_error_message(host: str) -> str:
    """Понятное сообщение, если не подошли ни системные корни, ни certifi."""
    return (f"не удалось проверить сертификат сайта {host}: не подошли ни системные "
            "корневые сертификаты, ни набор certifi. Возможные причины: антивирус или "
            "прокси проверяет HTTPS и подменяет сертификат, в системе нет нужного "
            "корневого сертификата, неверные дата/время на компьютере.")


def _open(request, timeout):
    """Один HTTP-запрос без автоматических редиректов (подменяется в тестах).

    Для HTTPS: сначала строгий системный контекст. Если проверка сертификата не
    прошла (на Windows в системном хранилище часто нет нужного корня), делается
    ровно одна повторная попытка с набором certifi. Проверка сертификата и имени
    хоста не отключается: оба контекста строгие (CERT_REQUIRED, check_hostname).
    """
    if request.type != "https":
        return _opener(None).open(request, timeout=timeout)
    host = urlsplit(request.full_url).hostname or ""
    try:
        return _opener(_strict_context(), host).open(request, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 — разбираем только ошибку сертификата
        if not _is_cert_error(exc):
            raise
    # Одна повторная попытка с корнями certifi; server_hostname — исходный домен.
    try:
        return _opener(_certifi_context(), host).open(request, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        if _is_cert_error(exc):
            raise ValueError(_cert_error_message(host)) from None
        raise


def _header(response, name: str) -> str:
    """Заголовок ответа без учёта регистра (у фейков в тестах — обычный dict)."""
    headers = getattr(response, "headers", None) or {}
    try:
        return headers.get(name) or ""
    except AttributeError:
        for key, value in headers.items():
            if str(key).lower() == name.lower():
                return value or ""
    return ""


def _read_limited(response, max_bytes: int) -> bytes:
    """Читает ответ не больше max_bytes; больше — ошибка «слишком большой ответ»."""
    data = response.read(max_bytes + 1)
    if data is None:
        data = b""
    if len(data) > max_bytes:
        limit_kb = max_bytes // 1024
        raise ValueError(f"ответ больше лимита {limit_kb} КБ — страница не загружена")
    return data


def _decode(data: bytes, content_type: str) -> str:
    """Байты страницы в текст: кодировка из заголовка или UTF-8 с заменой."""
    match = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    encoding = match.group(1) if match else "utf-8"
    try:
        return data.decode(encoding, errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")


def _download(url: str, max_bytes: int, timeout: int, max_redirects: int):
    """GET с проверкой адреса до запроса и после каждого редиректа."""
    current = safety.safe_url(url)
    for _ in range(max_redirects + 1):
        request = Request(current, headers={"User-Agent": UA})
        try:
            response = _open(request, timeout)
        except (TimeoutError, socket.timeout):
            raise ValueError(f"сайт не ответил за {timeout} с (таймаут)")
        except HTTPError as exc:
            # HTTPError — подкласс URLError, поэтому проверяем его первым.
            if exc.code in REDIRECT_CODES:
                try:
                    location = exc.headers.get("Location") or ""
                except AttributeError:
                    location = ""
                if not location:
                    raise ValueError(f"редирект без адреса (HTTP {exc.code})")
                current = safety.safe_url(urljoin(current, location))
                continue
            raise ValueError(f"сайт ответил ошибкой HTTP {exc.code}")
        except URLError as exc:
            if isinstance(getattr(exc, "reason", None), (TimeoutError, socket.timeout)):
                raise ValueError(f"сайт не ответил за {timeout} с (таймаут)")
            raise ValueError(f"не удалось подключиться к сайту: {exc.reason}")

        with response:
            code = getattr(response, "status", None) or getattr(response, "code", 200)
            if code in REDIRECT_CODES:
                location = _header(response, "Location")
                if not location:
                    raise ValueError(f"редирект без адреса (HTTP {code})")
                current = safety.safe_url(urljoin(current, location))
                continue
            data = _read_limited(response, max_bytes)
            text = _decode(data, _header(response, "Content-Type"))
        return text, current
    raise ValueError(f"слишком много редиректов (больше {max_redirects})")


# ---------- очистка HTML ----------

# Содержимое этих тегов не текст страницы: скрипты, стили, вставки.
SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "iframe",
             "object", "embed", "canvas", "math"}
# После этих тегов в тексте — перенос строки, чтобы абзацы не склеивались.
BLOCK_TAGS = {"p", "div", "br", "li", "tr", "td", "th", "h1", "h2", "h3", "h4",
              "h5", "h6", "section", "article", "header", "footer", "ul", "ol",
              "table", "blockquote", "pre", "title", "dt", "dd"}


class _TextExtractor(HTMLParser):
    """Собирает видимый текст: без тегов, скриптов, стилей и лишних пробелов."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self._skip_depth += 1
        elif tag in BLOCK_TAGS and not self._skip_depth:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
        elif tag in BLOCK_TAGS and not self._skip_depth:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip_depth and data:
            self.parts.append(data)

    def text(self) -> str:
        """Склеивает текст: строки без лишних пробелов, пустые строки убраны."""
        lines = []
        for raw in "".join(self.parts).splitlines():
            line = " ".join(raw.split())
            if line:
                lines.append(line)
        return "\n".join(lines)


def html_to_text(html: str) -> str:
    """HTML -> очищенный текст (без тегов, скриптов и стилей)."""
    parser = _TextExtractor()
    parser.feed(html or "")
    parser.close()
    return parser.text()


# ---------- поиск DuckDuckGo (HTML-версия, без ключей API) ----------

class _SearchParser(HTMLParser):
    """Достаёт из результатов DuckDuckGo ссылки и описания."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.results = []   # [{"title": ..., "url": ..., "snippet": ...}]
        self._field = None  # "title" | "snippet" | None

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if "result__a" in classes:
            title = []
            self._field = title
            self.results.append({
                "title": title,
                "url": self._clean_url(attrs.get("href") or ""),
                "snippet": [],
            })
        elif "result__snippet" in classes and self.results:
            self._field = self.results[-1]["snippet"]

    def handle_endtag(self, tag):
        if tag == "a":
            self._field = None

    def handle_data(self, data):
        if self._field is not None and data:
            self._field.append(data)

    @staticmethod
    def _clean_url(href: str) -> str:
        """DuckDuckGo прячет ссылку в //duckduckgo.com/l/?uddg=<адрес> — достаём адрес."""
        if "uddg=" in href:
            query = parse_qs(urlsplit(href).query)
            if query.get("uddg"):
                return query["uddg"][0]
        return href

    def items(self) -> list:
        """Список (заголовок, адрес, описание) без пустых заголовков."""
        items = []
        for row in self.results:
            title = " ".join("".join(row["title"]).split())
            if not title:
                continue
            snippet = " ".join("".join(row["snippet"]).split())
            items.append((title, row["url"], snippet))
        return items


def search_duckduckgo(query: str) -> str:
    """Ищет в DuckDuckGo HTML-версии и возвращает нумерованный список."""
    query = (query or "").strip()
    if not query:
        raise ValueError("пустой поисковый запрос")
    url = SEARCH_URL + quote_plus(query)
    page, _ = _download(url, safety.WEB_MAX_BYTES, safety.WEB_TIMEOUT, safety.WEB_MAX_REDIRECTS)
    parser = _SearchParser()
    parser.feed(page)
    parser.close()
    items = parser.items()[:MAX_RESULTS]
    if not items:
        raise ValueError("поиск не дал результатов")
    lines = []
    for number, (title, link, snippet) in enumerate(items, start=1):
        lines.append(f"{number}. {title}" + (f" — {link}" if link else ""))
        if snippet:
            lines.append(f"   {snippet}")
        if link.startswith(("http://", "https://")):
            if link not in LAST_URLS and len(LAST_URLS) >= MAX_LAST_URLS:
                LAST_URLS.pop(0)
            if link not in LAST_URLS and len(LAST_URLS) < MAX_LAST_URLS:
                LAST_URLS.append(link)
    return "\n".join(lines)


def fetch(url: str) -> str:
    """Скачивает страницу и возвращает очищенный текст."""
    url = (url or "").strip()
    if not url:
        raise ValueError("не указан адрес страницы")
    if url.isdigit():
        index = int(url)
        if not 1 <= index <= len(LAST_URLS):
            raise ValueError(f"нет страницы с номером {index}: сначала сделайте search или fetch")
        url = LAST_URLS[index - 1]
    if "://" not in url:
        raise ValueError(f"нужен полный адрес http:// или https://: {url}")
    page, final_url = _download(url, safety.WEB_MAX_BYTES, safety.WEB_TIMEOUT,
                                safety.WEB_MAX_REDIRECTS)
    text = html_to_text(page)
    if final_url not in LAST_URLS and len(LAST_URLS) >= MAX_LAST_URLS:
        LAST_URLS.pop(0)  # помним только последние адреса
    if final_url not in LAST_URLS:
        LAST_URLS.append(final_url)
    if not text:
        return "(на странице нет текста)"
    return text


def _strip_quotes(text: str) -> str:
    """Снимает внешние кавычки: "a b", 'a b', «a b»."""
    text = text.strip()
    pairs = {'"': '"', "'": "'", "«": "»", "`": "`"}
    if len(text) >= 2 and text[0] in pairs and text[-1] == pairs[text[0]]:
        return text[1:-1]
    return text


def _dispatch(input_text: str) -> str:
    """Разбирает строку ввода и выполняет действие."""
    text = (input_text or "").strip()
    if not text:
        raise ValueError("пустой ввод: доступны действия fetch, search")
    parts = text.split(maxsplit=1)
    action = parts[0].lower()
    tail = parts[1].strip() if len(parts) > 1 else ""
    if action == "fetch":
        return fetch(_strip_quotes(tail))
    if action == "search":
        return search_duckduckgo(_strip_quotes(tail))
    raise ValueError(f"неизвестное действие {action!r}: доступны {', '.join(ACTIONS)}")


def run(input_text: str) -> dict:
    """Точка входа модуля по протоколу. Интернет — только данные (untrusted)."""
    try:
        result = _dispatch(input_text)
        return {"ok": True, "result": result, "error": None, "untrusted": True}
    except Exception as exc:  # noqa: BLE001 — ошибки отдаём по протоколу
        return {"ok": False, "result": None, "error": str(exc)}
