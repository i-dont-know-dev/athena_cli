r"""Безопасность Athena: песочница workspace/ и подтверждение опасных действий.

safe_path(path) — единственный способ получить путь к файлу: любой выход
за пределы workspace/ (../, абсолютные пути, диски C:\, UNC, симлинки наружу)
блокируется исключением SandboxError.
confirm(действие) — спрашивает у человека y/n в консоли.
"""

import ipaddress
import os
import re
import socket
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
# Тесты и бенчмарк могут подменить WORKSPACE на временную папку.
WORKSPACE = ROOT / "workspace"

# Диск C:\..., UNC \\server\share и //server/share.
DRIVE = re.compile(r"^[A-Za-z]:")
UNC = re.compile(r"^(\\\\|//)")
# На Windows абсолютный путь с диском может лежать и внутри workspace/,
# поэтому там решает resolve() + проверка границ, а не шаблон.
IS_WINDOWS = os.name == "nt"

YES = ("y", "yes", "д", "да")


# Интернет (safe_url): только http/https, таймаут 10 с, ответ не больше 1 МБ,
# не больше 3 редиректов. Сами лимиты проверяет модуль web, здесь — адреса.
WEB_SCHEMES = ("http", "https")
WEB_TIMEOUT = 10
WEB_MAX_BYTES = 1024 * 1024
WEB_MAX_REDIRECTS = 3
# Запрещённые сети: localhost, приватные, link-local и IPv6-аналоги.
BLOCKED_NETWORKS = tuple(ipaddress.ip_network(net) for net in (
    "0.0.0.0/8", "10.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.168.0.0/16",
    "::/128", "::1/128", "fc00::/7", "fe80::/10",
))


class SandboxError(ValueError):
    """Попытка выйти за пределы workspace/."""


class UrlError(ValueError):
    """URL не разрешён: не http/https или ведёт в локальную сеть."""


def workspace_root() -> Path:
    """Абсолютный путь к корню песочницы (создаёт папку при необходимости)."""
    root = Path(WORKSPACE).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _inside(path: Path, root: Path) -> bool:
    """True, если путь лежит внутри root (или равен ему)."""
    return path == root or path.is_relative_to(root)


def _check_prefix(text: str, raw: str) -> None:
    r"""Ранняя проверка опасных шаблонов пути (до resolve).

    UNC-пути запрещены всегда. Шаблон диска (C:\...) отсекается только на
    не-Windows: там «C:\Windows» — просто хитрое имя файла. На Windows это
    настоящий абсолютный путь, и его судьбу решает resolve() + проверка
    границ workspace (C:\Windows -> SandboxError, C:\...\workspace\a.txt -> ок).
    """
    if UNC.match(text):
        raise SandboxError(f"сетевые пути запрещены: {raw}")
    if DRIVE.match(text) and not IS_WINDOWS:
        raise SandboxError(f"пути с диском запрещены: {raw}")


def _is_windows_abs(text: str) -> bool:
    r"""На Windows путь вида C:\... или C:/... — абсолютный (его проверяет resolve)."""
    return IS_WINDOWS and bool(DRIVE.match(text))


def safe_path(path, workspace=None) -> Path:
    """Превращает путь в абсолютный внутри workspace/ и проверяет границы.

    Относительный путь считается от workspace/. Абсолютный путь разрешён,
    только если после разрешения симлинков он остаётся внутри workspace/.
    Всё остальное — SandboxError.
    """
    raw = "" if path is None else str(path)
    text = raw.strip()

    if "\x00" in text:
        raise SandboxError("путь содержит недопустимый символ")
    _check_prefix(text, raw)

    root = Path(workspace).resolve() if workspace is not None else workspace_root()
    normalized = text.replace("\\", "/")  # Windows-разделители понимаем одинаково

    if normalized.startswith("/") or _is_windows_abs(text):
        # Абсолютный путь — можно, только если он уже внутри workspace/.
        # На Windows Path("C:/...") разбирается как путь с диском, а resolve()
        # раскрывает ".." и симлинки.
        candidate = Path(text) if _is_windows_abs(text) else Path(normalized)
        resolved = candidate.resolve()
        if not _inside(resolved, root):
            raise SandboxError(f"путь вне workspace запрещён: {raw}")
        return resolved

    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    # "workspace/a.txt" — путь написан от корня проекта, убираем лишний префикс.
    if parts and parts[0] == "workspace":
        parts = parts[1:]
    candidate = root / "/".join(parts)
    # Проверяем весь хвост, а не только итог: "workspace/../data/config.json"
    # отсекается сразу, а не после схлопывания "..".
    probe = root
    for part in parts:
        probe = (probe / part).resolve()  # resolve() раскрывает ".." и симлинки
        if not _inside(probe, root):
            raise SandboxError(f"путь вне workspace запрещён: {raw}")
    resolved = candidate.resolve()
    if not _inside(resolved, root):
        raise SandboxError(f"путь вне workspace запрещён: {raw}")
    return resolved


def confirm(action: str, ask=None) -> bool:
    """Спрашивает подтверждение y/n в консоли. Без ответа (EOF) — отказ."""
    ask = ask or input
    try:
        answer = ask(f"Подтвердить действие «{action}»? (y/n): ")
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().lower() in YES


# ---------- интернет: только http/https и только публичные адреса ----------

def _parse_ipv4_part(part: str):
    """Одно число IPv4 в любой записи: 7, 0x7, 0177; иначе None.

    Понимает десятичную, 0x-шестнадцатеричную и 0-восьмеричную запись
    (как браузеры: 0177 == 127). Знак и мусор не пропускаем.
    """
    if not part or part.startswith(("+", "-")):
        return None
    try:
        if len(part) > 1 and part[0] == "0" and part.isdigit():
            return int(part, 8)  # 0177 — восьмеричное
        return int(part, 16) if part.lower().startswith("0x") else int(part, 10)
    except ValueError:
        return None


def _is_ip_literal(host: str) -> bool:
    """True, если имя — это IP (обычный или в хитрой записи), а не домен."""
    name = host.split("%", 1)[0]  # отрезаем zone-id у IPv6
    if ":" in name:
        return True  # IPv6 в любой записи
    # Как в браузерах: если последняя часть числовая — это адрес, а не домен.
    return _parse_ipv4_part(name.rsplit(".", 1)[-1]) is not None


def _normalize_ip_literal(host: str) -> str:
    """Приводит хитрую запись IP к обычному виду, чтобы проверить по сетям."""
    name = host.split("%", 1)[0]
    try:
        return str(ipaddress.ip_address(name))
    except ValueError:
        pass
    if ":" in name:
        raise UrlError(f"недопустимый адрес: {host}")
    # IPv4 в нестандартной записи: 2130706433, 0x7f.0.0.1, 0177.0.0.1, 127.1.
    parts = name.split(".")
    if not 1 <= len(parts) <= 4:
        raise UrlError(f"недопустимый адрес: {host}")
    numbers = []
    for part in parts:
        value = _parse_ipv4_part(part)
        if value is None:
            raise UrlError(f"недопустимый адрес: {host}")
        numbers.append(value)
    limits = {1: (0xFFFFFFFF,), 2: (0xFF, 0xFFFFFF), 3: (0xFF, 0xFF, 0xFFFF),
              4: (0xFF, 0xFF, 0xFF, 0xFF)}[len(numbers)]
    if any(value > limit for value, limit in zip(numbers, limits)):
        raise UrlError(f"недопустимый адрес: {host}")
    if len(numbers) == 1:
        numbers = list(numbers[0].to_bytes(4, "big"))
    elif len(numbers) == 2:
        numbers = [numbers[0], numbers[1] >> 16 & 0xFF, numbers[1] >> 8 & 0xFF, numbers[1] & 0xFF]
    elif len(numbers) == 3:
        numbers = [numbers[0], numbers[1], numbers[2] >> 8 & 0xFF, numbers[2] & 0xFF]
    return ".".join(str(value) for value in numbers)


def _ip_blocked(ip) -> bool:
    """True, если адрес локальный, приватный, служебный или multicast."""
    if isinstance(ip, str):
        try:
            ip = ipaddress.ip_address(ip)
        except ValueError:
            return True
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_multicast \
            or ip.is_reserved or ip.is_unspecified:
        return True
    return any(ip in network for network in BLOCKED_NETWORKS if network.version == ip.version)


def _getaddrinfo(host, port, type=None):
    """Резолв DNS: отдельная функция, чтобы тесты могли её подменить."""
    return socket.getaddrinfo(host, port, type=type)


def safe_url(url, resolve=None) -> str:
    """Проверяет URL для выхода в интернет и возвращает его же (нормализованным).

    - только http и https (file://, ftp://, javascript: и т.п. запрещены);
    - host обязателен; user:pass@host разбираем по host;
    - IP-литералы (в том числе 0x7f.0.0.1, 2130706433, 0177.0.0.1,
      [::ffff:127.0.0.1]) проверяются сразу, без сети;
    - имена резолвятся через getaddrinfo: все полученные адреса должны быть
      публичными. resolve — подмена getaddrinfo для тестов (имя -> список IP).
    Любой отказ — UrlError. Проверять нужно и после каждого редиректа.
    """
    raw = "" if url is None else str(url).strip()
    if not raw:
        raise UrlError("пустой URL")
    if any(ch.isspace() for ch in raw):
        raise UrlError(f"URL содержит пробелы: {raw!r}")
    try:
        parts = urlsplit(raw)
        port = parts.port  # битый порт (например ":abc") — ValueError
    except ValueError:
        raise UrlError(f"не удалось разобрать URL: {raw!r}")
    scheme = (parts.scheme or "").lower()
    if scheme not in WEB_SCHEMES:
        raise UrlError(f"разрешены только http и https: {raw!r}")
    host = (parts.hostname or "").strip().rstrip(".")
    if not host:
        raise UrlError(f"в URL нет адреса сайта: {raw!r}")

    if _is_ip_literal(host):
        normalized = _normalize_ip_literal(host)
        try:
            ip = ipaddress.ip_address(normalized)
        except ValueError:
            raise UrlError(f"недопустимый адрес: {raw!r}")
        if _ip_blocked(ip):
            raise UrlError(f"локальные и служебные адреса запрещены: {raw!r}")
        return raw

    # Домен: смотрим, во что он резолвится (в тестах DNS подменяется).
    lookup = resolve or _getaddrinfo
    try:
        infos = lookup(host, port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise UrlError(f"не удалось найти адрес {host}: {exc}")
    addresses = []
    for info in infos or []:
        sockaddr = info[4] if isinstance(info, (tuple, list)) and len(info) > 4 else info
        addresses.append(sockaddr[0] if isinstance(sockaddr, (tuple, list)) else sockaddr)
    if not addresses:
        raise UrlError(f"не удалось найти адрес {host}")
    for address in addresses:
        try:
            ip = ipaddress.ip_address(str(address).split("%", 1)[0])
        except ValueError:
            raise UrlError(f"недопустимый адрес {host}: {address!r}")
        if _ip_blocked(ip):
            raise UrlError(f"адрес {host} ведёт в локальную сеть ({ip})")
    return raw
