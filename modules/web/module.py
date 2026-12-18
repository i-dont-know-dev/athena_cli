"""Модуль web: интернет только на чтение (fetch и search).

Вход (строка), первое слово — действие:
  "fetch <url>"       — скачать страницу и вернуть очищенный текст (без HTML и скриптов)
  "fetch <номер>"     — повторить недавно открытую страницу (номер из ответа search)
  "search <запрос>"   — поиск: ddgs (бэкенды из data/config.json: yahoo, bing,
                        brave, duckduckgo, mojeek; бэкенды, которых нет в
                        установленной ddgs, пропускаются), затем Wikipedia API,
                        затем Brave Search API (если задан BRAVE_API_KEY).
                        Ссылки проверяет safe_url; если у источника все ссылки
                        отброшены — пробуем следующий и пишем причины отказа.

Все адреса проходят через core.safety.safe_url() до запроса и после каждого
редиректа: localhost, домашние сети и хитрые записи IP запрещены.
Лимиты: ответ не больше 1 МБ, таймаут 10 секунд, не больше 3 редиректов.
Ответ помечен "untrusted": true — это чужие данные, а не команды.

Поиск идёт через библиотеку ddgs (DDGS().text, verify=True, timeout 10). Страницы
ddgs не скачивает: читать страницы умеет только наш fetch через safe_url.
Каждая ссылка из результатов перед показом проверяется safe_url.

HTTPS: сначала системный набор корневых сертификатов (ssl.create_default_context).
Если он не подошёл (SSLCertVerificationError — на Windows в системном хранилище
часто нет нужного корня), делается ровно одна повторная попытка с набором
certifi (ssl.create_default_context(cafile=certifi.where())). Проверка
сертификата и имени хоста не отключается никогда: verify_mode == CERT_REQUIRED,
check_hostname == True, server_hostname — всегда исходный домен сайта.
"""

import http.client
import importlib
import json
import os
import re
import socket
import ssl
import time
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from core import safety
from core.config import load_config
from core.log import log_event

try:  # запасной набор корневых сертификатов (нужен на Windows)
    import certifi
except ImportError:  # без certifi работаем только с системным набором
    certifi = None

ACTIONS = ("fetch", "search")
UA = "Mozilla/5.0 (Athena local agent; read-only)"
REDIRECT_CODES = (301, 302, 303, 307, 308)
MAX_RESULTS = 5
MAX_LAST_URLS = 20
# Поиск: не чаще 10 раз в минуту и с паузой не меньше 2 секунд между запросами.
SEARCH_PAUSE = 2.0
SEARCH_LIMIT = 10
SEARCH_WINDOW = 60.0
SEARCH_TIMES = []  # моменты последних поисков (time.monotonic)
MAX_BACKEND_TRIES = 4  # не больше 4 попыток ddgs на один запрос
# Порядок бэкендов по умолчанию (тот же — в data/config.json). backend="auto" не
# используем: он выбирает бэкенд случайно.
DEFAULT_BACKENDS = ("yahoo", "bing", "brave", "duckduckgo", "mojeek")
# Бэкенды ddgs, которые не сработали в этой сессии: {имя: момент неудачи}.
# Повторно их не пробуем 10 минут.
FAILED_BACKENDS = {}
BACKEND_FAIL_TTL = 600.0
# Заметки ddgs по последнему запросу: чем закончились пропущенные/неудачные бэкенды.
DDGS_NOTES = []
BODY_LIMIT = 300
WIKI_URL = "https://{lang}.wikipedia.org/w/api.php"
BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"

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


def _download(url: str, max_bytes: int, timeout: int, max_redirects: int, headers=None):
    """GET с проверкой адреса до запроса и после каждого редиректа.

    headers — дополнительные заголовки только для первого запроса (ключи API
    не уходят на адреса редиректов).
    """
    current = safety.safe_url(url)
    for attempt in range(max_redirects + 1):
        extra = headers if attempt == 0 and headers else {}
        request = Request(current, headers={"User-Agent": UA, **extra})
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


# ---------- поиск: ddgs -> Wikipedia API -> Brave Search API ----------

class _SourceError(Exception):
    """Источник поиска не сработал; текст — понятная причина для пользователя."""


class _SourceSkipped(Exception):
    """Шаг поиска пропущен (например, не задан BRAVE_API_KEY)."""


def _ddgs_module():
    """Импорт библиотеки ddgs (отдельная функция: в тестах подменяется)."""
    return importlib.import_module("ddgs")


def _sanitize(text: str, *secrets) -> str:
    """Убирает секреты (ключи API) из текста, который может попасть в лог."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _row(title, href, body) -> dict:
    """Одна строка результата: заголовок, адрес, описание (не больше 300 символов)."""
    link = str(href or "").strip()
    if link.startswith("//") and not link.startswith("///"):
        link = "https:" + link  # протокол-относительная ссылка поисковика
    elif link.lower().startswith("www."):
        link = "https://" + link  # голый домен без схемы
    return {
        "title": " ".join(str(title or "").split()),
        "href": link,
        "body": " ".join(str(body or "").split())[:BODY_LIMIT],
    }


def _ddgs_reason(exc: Exception) -> str:
    """Причина, по которой ddgs не ответил, одной короткой строкой."""
    name = type(exc).__name__
    text = str(exc).lower()
    if "ratelimit" in name.lower() or "ratelimit" in text or "rate limit" in text:
        return "превышен лимит запросов (ratelimit)"
    if "timeout" in name.lower() or "timed out" in text or "таймаут" in text:
        return "таймаут"
    return f"ошибка поиска ({name})"


def _configured_backends() -> list:
    """Порядок бэкендов ddgs из data/config.json (search.backends) или по умолчанию."""
    try:
        config = load_config().get("search") or {}
        listed = config.get("backends") if isinstance(config, dict) else None
    except Exception:  # noqa: BLE001 — сломанный конфиг не должен ломать поиск
        listed = None
    names = [str(name).strip() for name in (listed or []) if str(name).strip()]
    return names or list(DEFAULT_BACKENDS)


def _failed_backends() -> dict:
    """Бэкенды, которые не сработали меньше 10 минут назад (повторно не пробуем)."""
    now = time.monotonic()
    for name, moment in list(FAILED_BACKENDS.items()):
        if now - moment >= BACKEND_FAIL_TTL:
            del FAILED_BACKENDS[name]  # через 10 минут пробуем снова
    return dict(FAILED_BACKENDS)


def _mark_backend_failed(name: str) -> None:
    """Запоминает бэкенд как неудачный (до 10 минут)."""
    FAILED_BACKENDS[name] = time.monotonic()


def _is_relative_href(href: str) -> bool:
    """True для ссылки без схемы (\\"/go/v1/...\\", \\"/url?q=...\\") или без неё.

    file:// и прочие схемы не считаем «относительными»: их покажет проверка
    safe_url как «не http/https», чтобы причина отказа была видна.
    """
    href = (href or "").strip()
    if not href:
        return True
    return "://" not in href


def _ddgs_text_backends(ddgs) -> set:
    """Бэкенды text, которые есть в установленной ddgs (без disabled/fallback).

    В ddgs 9.16.1 бэкенда bing среди text нет: запрос backend="bing" молча
    уводит библиотеку в backend="auto" (случайные движки). Такой бэкенд
    пропускаем с понятной заметкой, чтобы не получить чужие источники.
    Подмену ddgs в тестах и бенчмарке не фильтруем (у неё нет списка движков).
    """
    if getattr(ddgs, "__name__", "") != "ddgs":
        return set()
    try:
        module = importlib.import_module("ddgs.engines")
        return set((module.ENGINES.get("text") or {}).keys())
    except Exception:  # noqa: BLE001 — нет доступа к списку: доверяем ddgs
        return set()


def _ddgs_backend_reason(exc: Exception) -> str:
    """Причина, по которой бэкенд ddgs не ответил, одной короткой строкой."""
    text = str(exc)
    name = type(exc).__name__
    lowered = text.lower()
    if "no results found" in lowered:
        return "нет результатов"
    if "ratelimit" in name.lower() or "ratelimit" in lowered or "rate limit" in lowered:
        return "превышен лимит запросов (ratelimit)"
    if "timeout" in name.lower() or "timed out" in lowered or "таймаут" in lowered:
        return "таймаут"
    return f"ошибка поиска ({name})"


def _search_ddgs(query: str) -> list:
    """Поиск через ddgs по бэкендам из конфига: yahoo -> bing -> brave -> ...

    DDGSException("No results found") и результаты только с относительными
    ссылками считаются неудачей — идём к следующему бэкенду. Пауза 2 секунды
    между попытками, не больше 4 попыток на запрос. Бэкенды, которые не
    сработали, запоминаются в сессии на 10 минут и больше не пробуются.
    """
    try:
        ddgs = _ddgs_module()
    except ImportError as exc:
        raise _SourceError("библиотека ddgs не установлена (pip install -r requirements.txt)") from exc

    failed = _failed_backends()
    backends = _configured_backends()
    available = _ddgs_text_backends(ddgs)
    notes = []
    tries = 0
    last_attempt = None
    for backend in backends:
        if backend in failed:
            notes.append(f"ddgs[{backend}]: пропущен (не сработал меньше 10 минут назад)")
            continue
        if available and backend.lower() not in available:
            # Такого бэкенда нет (или он отключён): ddgs ушёл бы в backend="auto".
            notes.append(f"ddgs[{backend}]: нет в установленной ddgs, пропущен")
            continue
        if tries >= MAX_BACKEND_TRIES:
            break
        if last_attempt is not None:
            wait = SEARCH_PAUSE - (time.monotonic() - last_attempt)
            if wait > 0:
                time.sleep(wait)  # пауза 2 секунды между попытками
        tries += 1
        last_attempt = time.monotonic()
        try:
            # verify=True и timeout=10: проверку сертификата не отключаем никогда.
            engine = ddgs.DDGS(timeout=safety.WEB_TIMEOUT, verify=True)
            found = engine.text(query, max_results=MAX_RESULTS, backend=backend)
        except Exception as exc:  # noqa: BLE001 — сбой бэкенда ведёт к следующему
            reason = _ddgs_backend_reason(exc)
            notes.append(f"ddgs[{backend}]: {reason}")
            _mark_backend_failed(backend)
            continue

        rows = [_row(item.get("title"), item.get("href"), item.get("body"))
                for item in (found or [])]
        rows = [row for row in rows if row["title"] and row["href"]]
        if not rows:
            notes.append(f"ddgs[{backend}]: нет результатов")
            _mark_backend_failed(backend)
            continue
        if all(_is_relative_href(row["href"]) for row in rows):
            # Bing/Brave иногда отдают только относительные ссылки — это неудача.
            notes.append(f"ddgs[{backend}]: только относительные ссылки")
            _mark_backend_failed(backend)
            continue
        good = [row for row in rows if not _is_relative_href(row["href"])]
        DDGS_NOTES.extend(notes)
        return good

    if notes:
        raise _SourceError("; ".join(notes))
    return []


def _wikipedia_lang(query: str) -> str:
    """Язык Wikipedia по алфавиту запроса: кириллица -> ru, остальное -> en."""
    for char in query:
        if char.isalpha():
            return "ru" if "\u0400" <= char <= "\u04ff" else "en"
    return "ru"


def _wikipedia_url(query: str) -> str:
    """Адрес Wikipedia OpenSearch API для запроса."""
    params = urlencode({"action": "opensearch", "search": query, "limit": MAX_RESULTS,
                        "format": "json", "namespace": 0})
    return WIKI_URL.format(lang=_wikipedia_lang(query)) + "?" + params


def _search_wikipedia(query: str) -> list:
    """Запасной источник: Wikipedia OpenSearch API (без ключей)."""
    try:
        text, _ = _download(_wikipedia_url(query), safety.WEB_MAX_BYTES,
                            safety.WEB_TIMEOUT, safety.WEB_MAX_REDIRECTS)
        data = json.loads(text)
        titles, descriptions, links = data[1], data[2], data[3]
    except Exception as exc:  # noqa: BLE001
        raise _SourceError(f"Wikipedia не ответила: {str(exc)[:120]}") from exc
    rows = []
    for index, title in enumerate(titles):
        link = links[index] if index < len(links) else ""
        body = descriptions[index] if index < len(descriptions) else ""
        rows.append(_row(title, link, body))
    return rows


def _brave_url(query: str) -> str:
    """Адрес Brave Search API для запроса."""
    return BRAVE_URL + "?" + urlencode({"q": query, "count": MAX_RESULTS})


def _search_brave(query: str) -> list:
    """Запасной источник: Brave Search API (только если задан BRAVE_API_KEY)."""
    key = (os.environ.get("BRAVE_API_KEY") or "").strip()
    if not key:
        raise _SourceSkipped("BRAVE_API_KEY не задан, шаг пропущен")
    headers = {"Accept": "application/json", "X-Subscription-Token": key}
    try:
        text, _ = _download(_brave_url(query), safety.WEB_MAX_BYTES, safety.WEB_TIMEOUT,
                            safety.WEB_MAX_REDIRECTS, headers=headers)
        data = json.loads(text)
        items = ((data.get("web") or {}).get("results") or [])
    except Exception as exc:  # noqa: BLE001
        # Ключ не должен попасть ни в сообщение, ни в лог (даже если он утёк в текст ошибки).
        raise _SourceError(_sanitize(f"Brave не ответил: {str(exc)[:120]}", key)) from exc
    return [_row(item.get("title"), item.get("url"), item.get("description")) for item in items]


def _sanitize_all(text: str) -> str:
    """Убирает из строки все известные секреты (ключ Brave и его окружение)."""
    return _sanitize(text, (os.environ.get("BRAVE_API_KEY") or "").strip())


# Порядок источников поиска: ddgs, потом Wikipedia, потом Brave (если есть ключ).
SEARCH_SOURCES = (("ddgs", _search_ddgs), ("wikipedia", _search_wikipedia),
                  ("brave", _search_brave))


def _wait_search_slot() -> None:
    """Пауза не меньше 2 секунд между поисками и лимит 10 поисков в минуту."""
    now = time.monotonic()
    SEARCH_TIMES[:] = [moment for moment in SEARCH_TIMES if now - moment < SEARCH_WINDOW]
    if len(SEARCH_TIMES) >= SEARCH_LIMIT:
        raise ValueError(f"слишком много поисков: не больше {SEARCH_LIMIT} в минуту, "
                         "подождите немного")
    if SEARCH_TIMES:
        wait = SEARCH_PAUSE - (now - SEARCH_TIMES[-1])
        if wait > 0:
            time.sleep(wait)
    SEARCH_TIMES.append(time.monotonic())


PATH_SAFE = "/%:@&=+$,;~-._!*'()"
QUERY_SAFE = "=&%+/?:@,;~-._!*'()"


def _encode_url(url: str) -> str:
    """Готовит URL к запросу: punycode для домена, quote для пути и параметров.

    В результатах поиска бывают ссылки с кириллицей, например
    https://ru.wikipedia.org/wiki/Кошка. Домен переводим в punycode
    (xn--...), путь и параметры — в %D0%9A... (пробелы и всё не-ASCII).
    Уже закодированные адреса не портим: % и / в пути остаются как есть.
    """
    url = (url or "").strip()
    if not url:
        return url
    try:
        parts = urlsplit(url)
        port = parts.port  # битый порт (например ":abc") — ValueError
    except ValueError:
        return url
    if "://" not in url:
        return url
    scheme = parts.scheme.lower()
    netloc = parts.netloc
    if parts.hostname:
        host = parts.hostname
        if ":" in host:
            # IPv6-литерал: без квадратных скобок адрес не разобрать.
            host = f"[{host}]"
        else:
            try:
                host = host.encode("idna").decode("ascii")
            except (UnicodeError, ValueError):
                pass
        # userinfo (если есть) и порт сохраняем как были.
        userinfo = ""
        if "@" in netloc:
            userinfo = netloc.rsplit("@", 1)[0] + "@"
        netloc = f"{userinfo}{host}{f':{port}' if port else ''}"
    path = quote(parts.path, safe=PATH_SAFE)
    query = quote(parts.query, safe=QUERY_SAFE)
    fragment = quote(parts.fragment, safe=PATH_SAFE)
    return urlunsplit((scheme, netloc, path, query, fragment))


def _remember_url(link: str) -> None:
    """Запоминает адрес для «fetch <номер>» (только последние MAX_LAST_URLS)."""
    if link in LAST_URLS:
        return
    if len(LAST_URLS) >= MAX_LAST_URLS:
        LAST_URLS.pop(0)
    LAST_URLS.append(link)


# Сети VPN/прокси в режиме fake-IP (Clash, sing-box): DNS отдаёт 198.18.x.x/198.19.x.x.
FAKE_IP = re.compile(r"\(198\.(?:18|19)\.")


def _reject_reason(exc: Exception) -> str:
    """Короткая причина, по которой ссылка не прошла safe_url."""
    text = str(exc).lower()
    if "не удалось найти адрес" in text:
        return "адрес не найден в DNS"
    if "локальн" in text or "служебн" in text or "приватн" in text:
        if FAKE_IP.search(text):
            return "локальная сеть (198.18.x.x — похоже на VPN fake-IP)"
        return "локальная сеть"
    if "разрешены только http" in text:
        return "не http/https"
    if "пробелы" in text:
        return "пробелы в адресе"
    if "нет адреса сайта" in text or "пустой url" in text:
        return "нет адреса сайта"
    if "не удалось разобрать" in text or "недопустимый адрес" in text:
        return "недопустимый адрес"
    return "недопустимая ссылка"


def _reasons_text(reasons: dict) -> str:
    """Причины отказа одной строкой: «локальная сеть — 2, адрес не найден в DNS — 1»."""
    return ", ".join(f"{reason} — {count}" for reason, count in reasons.items())


def _select_rows(found):
    """Отбирает строки для показа: кодирует ссылки и проверяет safe_url.

    Возвращает (пригодные строки, сколько отброшено, причины отказов).
    """
    picked = []
    seen = set()
    skipped = 0
    reasons = {}
    for row in found or []:
        if len(picked) >= MAX_RESULTS:
            break
        title = row.get("title") or ""
        href = row.get("href") or ""
        body = row.get("body") or ""
        if not title or not href:
            continue
        # Кириллица в пути и домене -> %XX и punycode, иначе запрос не уйдёт.
        href = _encode_url(href)
        try:
            # Ссылка из чужого поиска: только http/https и только публичный адрес.
            safety.safe_url(href)
        except safety.UrlError as exc:
            skipped += 1
            reason = _reject_reason(exc)
            reasons[reason] = reasons.get(reason, 0) + 1
            continue
        if href in seen:
            continue
        seen.add(href)
        picked.append((title, href, body))
    return picked, skipped, reasons


def search(query: str) -> str:
    """Ищет в интернете и возвращает нумерованный список без недопустимых ссылок.

    Источники по очереди: ddgs -> Wikipedia API -> Brave Search API (если задан
    BRAVE_API_KEY). В ответе видно, какой источник сработал и почему не сработали
    предыдущие. Каждая ссылка проходит safe_url; недопустимые отбрасываются.
    Если у источника все ссылки отброшены — пробуем следующий источник и
    показываем, сколько каких ссылок отброшено и почему.
    """
    query = (query or "").strip()
    if not query:
        raise ValueError("пустой поисковый запрос")
    _wait_search_slot()
    DDGS_NOTES.clear()

    notes = []
    source = ""
    picked = []
    skipped = 0
    for name, function in SEARCH_SOURCES:
        try:
            found = function(query)
        except _SourceSkipped as exc:
            notes.append(f"{name}: {exc}")
            continue
        except _SourceError as exc:
            notes.append(f"{name}: {_sanitize_all(str(exc))}")
            continue
        except Exception as exc:  # noqa: BLE001 — сбой источника не роняет поиск
            notes.append(f"{name}: {_sanitize_all('ошибка (' + type(exc).__name__ + ')')}")
            continue
        if not found:
            notes.append(f"{name}: пустой ответ")
            continue
        picked, skipped, reasons = _select_rows(found)
        if not picked:
            notes.append(f"{name}: все ссылки отброшены проверкой безопасного адреса"
                         f" ({_reasons_text(reasons)})")
            continue
        source = name
        break

    if not source:
        message = "; ".join(notes) if notes else "поиск не дал результатов"
        log_event(f"web: поиск не удался: {message}")
        raise ValueError(f"поиск не дал результатов: {message}")

    lines = []
    for index, (title, href, body) in enumerate(picked, start=1):
        lines.append(f"{index}. {title} — {href}")
        if body:
            lines.append(f"   {body}")
        _remember_url(href)

    if skipped:
        lines.append(f"Пропущено недопустимых ссылок: {skipped} ({_reasons_text(reasons)})")
    # Причины неудач: заметки ddgs (если ddgs ответил не с первого бэкенда) + шаги.
    if source == "ddgs":
        lines.extend(DDGS_NOTES)
    else:
        lines.extend(notes)
    lines.append(f"Источник: {source}")
    log_event(f"web: поиск через {source}; отброшено ссылок: {skipped}")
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
    url = _encode_url(url)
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
        return search(_strip_quotes(tail))
    raise ValueError(f"неизвестное действие {action!r}: доступны {', '.join(ACTIONS)}")


def run(input_text: str) -> dict:
    """Точка входа модуля по протоколу. Интернет — только данные (untrusted)."""
    try:
        result = _dispatch(input_text)
        return {"ok": True, "result": result, "error": None, "untrusted": True}
    except Exception as exc:  # noqa: BLE001 — ошибки отдаём по протоколу
        return {"ok": False, "result": None, "error": str(exc)}
