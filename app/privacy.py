"""
v5.10 🛡️ Безопасность данных пользователя.

1. Секреты не уходят в интерфейс: GET /api/settings отдаёт токен Telegram-бота, ключ ИИ и пароли прокси
   замаскированными («••••ab12»). Если маску прислали обратно при сохранении, остаётся сохранённое значение.
   Так токен не утечёт через скриншот настроек, расширение браузера или чужой сайт.
2. Секреты не попадают в журналы и сообщения об ошибках: токен бота (он есть в адресе api.telegram.org/bot…),
   ключи «sk-…», «Bearer …», логин:пароль прокси, параметры ?key= / ?token= вырезаются (redact).
3. Защита локального сервера (SecurityMiddleware):
   * DNS rebinding — запрос с чужим именем хоста (evil.com, указывающий на 127.0.0.1) получает отказ: программа
     отвечает только на localhost / 127.0.0.1 / адреса домашней сети / имена компьютера в локальной сети;
   * CSRF — чужой сайт не может отправить из браузера POST/DELETE в программу (удалить лоты, подменить токен):
     запросы «cross-site» (заголовки Sec-Fetch-Site / Origin) отклоняются;
   * чужой сайт не может встроить программу в iframe (clickjacking), ссылки не передают адрес программы (Referer).
   Свои адреса можно добавить переменной окружения AUTO_ALLOWED_HOSTS (через запятую, «.example.com» — с поддоменами).
"""
from __future__ import annotations

import ipaddress
import logging
import os
import re
from urllib.parse import urlsplit

MASK = "••••"
SECRET_KEYS = ("tg_token", "vision_ai_key")

# ---------------------------------------------------------------------------
# 1. Маскировка секретов в настройках
# ---------------------------------------------------------------------------


def mask_secret(v) -> str:
    v = str(v or "")
    if not v:
        return ""
    return MASK + (v[-4:] if len(v) >= 12 else "")


def is_masked(v) -> bool:
    return isinstance(v, str) and v.startswith(MASK)


_PROXY_CRED_RE = re.compile(r"^(?P<pre>[a-z0-9+.-]+://)?(?P<user>[^:@/\s]+):(?P<pw>[^@/\s]+)@(?P<rest>.+)$", re.I)


def mask_proxy(p: str) -> str:
    m = _PROXY_CRED_RE.match(str(p or "").strip())
    if not m:
        return str(p or "")
    return f"{m.group('pre') or ''}{m.group('user')}:{MASK}@{m.group('rest')}"


def public_settings(s: dict) -> dict:
    """Настройки для интерфейса: секреты замаскированы, рядом флаг «задан ли» (tg_token_set …)."""
    out = dict(s)
    for k in SECRET_KEYS:
        out[f"{k}_set"] = bool(s.get(k))
        out[k] = mask_secret(s.get(k))
    out["proxies"] = [mask_proxy(p) for p in (s.get("proxies") or [])]
    return out


def restore_secrets(payload: dict, saved: dict) -> dict:
    """Маска, присланная обратно из формы, означает «не менять» — подставляем сохранённое значение."""
    data = dict(payload or {})
    for k in SECRET_KEYS:
        if is_masked(data.get(k)):
            data[k] = saved.get(k) or ""
    if isinstance(data.get("proxies"), list):
        by_mask = {mask_proxy(p): p for p in (saved.get("proxies") or [])}
        fixed = []
        for p in data["proxies"]:
            if isinstance(p, str) and MASK in p:
                if p.strip() in by_mask:
                    fixed.append(by_mask[p.strip()])
                # маска без пары (адрес прокси изменили, а пароль нет) — такую строку не сохраняем: пароль неизвестен
            else:
                fixed.append(p)
        data["proxies"] = fixed
    return data


# ---------------------------------------------------------------------------
# 2. Вырезание секретов из текста (журналы, ошибки)
# ---------------------------------------------------------------------------
_REDACT_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(bot)\d{5,}:[A-Za-z0-9_-]{20,}"), r"\1***"),                 # api.telegram.org/bot<token>/…
    (re.compile(r"\b\d{6,}:AA[A-Za-z0-9_-]{30,}\b"), "***"),                   # голый токен бота
    (re.compile(r"\b(sk-(?:or-|proj-)?)[A-Za-z0-9_-]{12,}"), r"\1***"),        # ключи OpenAI / OpenRouter / ProxyAPI
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1***"),
    (re.compile(r"(?i)([a-z][a-z0-9+.-]*://[^:@/\s]+:)[^@/\s]+@"), r"\1***@"),  # логин:пароль в адресе прокси
    (re.compile(r"(?i)([?&](?:api_?key|key|token|access_token|password)=)[^&\s#]+"), r"\1***"),
]


def redact(text) -> str:
    s = str(text if text is not None else "")
    for rx, rep in _REDACT_RULES:
        s = rx.sub(rep, s)
    return s


_FACTORY_INSTALLED = [False]


def install_log_redaction() -> None:
    """Все записи журнала (любой модуль, uvicorn, requests) проходят через redact — один раз на процесс."""
    if _FACTORY_INSTALLED[0]:
        return
    base = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        rec = base(*args, **kwargs)
        try:
            msg = rec.getMessage()
            clean = redact(msg)
            if clean != msg:
                rec.msg, rec.args = clean, ()
        except Exception:  # noqa: BLE001 — журнал не должен падать из-за форматирования
            pass
        return rec

    logging.setLogRecordFactory(factory)
    _FACTORY_INSTALLED[0] = True


# ---------------------------------------------------------------------------
# 3. Защита локального сервера
# ---------------------------------------------------------------------------
_LOCAL_NAMES = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "testserver"}
_LOCAL_SUFFIXES = (".localhost", ".local", ".lan", ".home.arpa", ".internal")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _split_host(host: str) -> str:
    h = (host or "").strip().lower()
    if h.startswith("["):  # [::1]:8000
        return h[1:h.find("]")] if "]" in h else h.strip("[]")
    if h.count(":") == 1:
        h = h.split(":", 1)[0]
    return h.rstrip(".")


def _extra_allowed() -> list[str]:
    return [x.strip().lower() for x in (os.getenv("AUTO_ALLOWED_HOSTS") or "").split(",") if x.strip()]


def host_allowed(host: str) -> bool:
    """
    Имя хоста, на которое отвечает программа. Публичные домены не пускаем (защита от DNS rebinding):
    злой сайт может направить свой домен на 127.0.0.1, но имя в заголовке Host останется его доменом.
    """
    h = _split_host(host)
    if not h:
        return False
    if h in _LOCAL_NAMES or h.endswith(_LOCAL_SUFFIXES):
        return True
    for a in _extra_allowed():
        if a == "*" or h == a or (a.startswith(".") and (h.endswith(a) or h == a[1:])):
            return True
    try:
        ip = ipaddress.ip_address(h)
        return ip.is_loopback or ip.is_private or ip.is_link_local
    except ValueError:
        pass
    # имя компьютера в домашней сети без точки (http://DESKTOP-PC:8000 при HOST=0.0.0.0) — его не купить
    return "." not in h and bool(re.fullmatch(r"[a-z0-9-]{1,63}", h))


def origin_allowed(origin: str, host: str) -> bool:
    """Источник запроса: тот же адрес, что у программы, или локальный инструмент на этом ПК."""
    if not origin or origin == "null":
        return False
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return False
    if parts.netloc.lower() == (host or "").lower():
        return True
    oh = _split_host(parts.netloc)
    return oh in ("localhost", "127.0.0.1", "::1") or oh.endswith(".localhost")


def request_verdict(method: str, headers: dict) -> str:
    """'' — пропустить; иначе текст отказа. headers — заголовки в нижнем регистре."""
    host = headers.get("host", "")
    if host and not host_allowed(host):
        return (f"Адрес «{_split_host(host)[:60]}» не разрешён: программа отвечает только на localhost и адреса "
                "домашней сети (защита от DNS rebinding). Свой адрес — переменная окружения AUTO_ALLOWED_HOSTS")
    if method.upper() in SAFE_METHODS:
        return ""
    site = headers.get("sec-fetch-site", "").lower()
    origin = headers.get("origin", "")
    if site == "same-origin" or site == "none":
        return ""
    if site in ("cross-site", "same-site"):
        return "" if origin_allowed(origin, host) else "Запрос с чужого сайта отклонён (защита от CSRF)"
    # старый браузер без Sec-Fetch-*: проверяем Origin; без Origin — не браузерный клиент (curl, скрипты на этом ПК)
    if origin and not origin_allowed(origin, host):
        return "Запрос с чужого сайта отклонён (защита от CSRF)"
    return ""


SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),  # ссылки на Avito/Юлу не передают адрес программы
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
]
FRAME_HEADERS = [
    (b"x-frame-options", b"SAMEORIGIN"),
    (b"content-security-policy", b"frame-ancestors 'self'"),
]


class SecurityMiddleware:
    """ASGI-прослойка: проверка Host/Origin до любого обработчика + защитные заголовки в каждом ответе."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        why = request_verdict(scope.get("method", "GET"), headers)
        extra = SECURITY_HEADERS + ([] if os.getenv("AUTO_ALLOW_FRAMING") == "1" else FRAME_HEADERS)
        if why:
            import json

            body = json.dumps({"detail": why}, ensure_ascii=False).encode("utf-8")
            await send({"type": "http.response.start", "status": 403 if "CSRF" in why else 400,
                        "headers": [(b"content-type", b"application/json; charset=utf-8"),
                                    (b"content-length", str(len(body)).encode())] + extra})
            await send({"type": "http.response.body", "body": body})
            return

        async def send_wrapper(message):
            if message.get("type") == "http.response.start":
                present = {k.lower() for k, _ in message.get("headers") or []}
                message = {**message, "headers": list(message.get("headers") or [])
                           + [(k, v) for k, v in extra if k not in present]}
            await send(message)

        return await self.app(scope, receive, send_wrapper)


def harden_file(path) -> None:
    """Файл с секретами (settings.json, куки) — только для владельца (на Windows — без изменений)."""
    if os.name == "nt":
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
