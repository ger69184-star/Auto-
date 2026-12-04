"""
HTTP-клиенты: Avito (постоянная TLS-сессия Chrome через curl_cffi) и Юла / Мешок (отдельные сессии),
сохранением полных атрибутов кук (domain/path без дублирования),
автоматическим самолечением при протухании антибот-токенов и ротацией прокси.
"""
import json
import logging
import random
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlparse

import requests

from app import settings
from app.config import AVITO_BASE, COOKIES_PATH, USER_AGENT

try:
    from curl_cffi import requests as cffi_requests  # type: ignore
    HAS_CURL_CFFI = True
except ImportError:
    cffi_requests = None
    HAS_CURL_CFFI = False

log = logging.getLogger("fetcher")

_SESS_LOCK = threading.Lock()
_SHARED_HTTP_SESSION = None
_SHARED_WARMED_AT = 0.0
_LAST_REFERER = AVITO_BASE + "/"
_IMPERSONATE_PROFILES = ("chrome131", "chrome124", "chrome")
_PROFILE_IDX = 0


class BlockedError(Exception):
    """Avito ограничил доступ (HTTP 429/439/403, капча или пустой JS-челлендж)."""
    def __init__(self, message: str, status_code: int = 0):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class SimpleResponse:
    status_code: int
    text: str
    content: bytes
    url: str
    headers: dict


class ProxyPool:
    def __init__(self, proxies: list[str] | None):
        self.all = [str(p).strip() for p in (proxies or []) if str(p).strip()]
        self.dead: dict[str, float] = {}
        self._idx = 0

    def available(self) -> list[str]:
        now = time.time()
        return [p for p in self.all if self.dead.get(p, 0) < now]

    def next(self) -> str | None:
        avail = self.available()
        if not avail:
            return None
        p = avail[self._idx % len(avail)]
        self._idx += 1
        return p

    def mark_dead(self, proxy: str | None) -> None:
        if proxy:
            self.dead[proxy] = time.time() + 600

    def __bool__(self) -> bool:
        return bool(self.all)


def load_saved_cookie_records() -> tuple[list[dict], str]:
    """
    Читает сохранённые куки с сохранением domain/path.
    Поддерживает и новый список записей, и старый плоский формат {k: v}.
    """
    if not COOKIES_PATH.exists():
        return [], USER_AGENT
    try:
        data = json.loads(COOKIES_PATH.read_text(encoding="utf-8"))
        ua = str(data.get("user_agent") or USER_AGENT)
        records = data.get("cookie_records")
        if isinstance(records, list) and records:
            clean = [
                {
                    "name": str(r["name"]),
                    "value": str(r["value"]),
                    "domain": str(r.get("domain") or "www.avito.ru"),
                    "path": str(r.get("path") or "/"),
                }
                for r in records
                if isinstance(r, dict) and r.get("name") and r.get("value") is not None
            ]
            return clean, ua

        flat = data.get("cookies") or {}
        if isinstance(flat, dict) and flat:
            clean = [
                {"name": str(k), "value": str(v), "domain": "www.avito.ru", "path": "/"}
                for k, v in flat.items()
                if k and v is not None
            ]
            return clean, ua
    except Exception:
        pass
    return [], USER_AGENT


def load_saved_cookies() -> tuple[dict[str, str], str]:
    records, ua = load_saved_cookie_records()
    return {r["name"]: r["value"] for r in records}, ua


def save_cookie_records(records: list[dict], user_agent: str | None = None) -> None:
    """Сохраняет точные записи кук (из браузера Playwright) без потери домена."""
    try:
        dedup: dict[tuple[str, str, str], dict] = {}
        existing, old_ua = load_saved_cookie_records()
        for r in existing + records:
            name = str(r.get("name") or "").strip()
            val = r.get("value")
            if not name or val is None:
                continue
            dom = str(r.get("domain") or "www.avito.ru")
            path = str(r.get("path") or "/")
            dedup[(name, dom, path)] = {
                "name": name,
                "value": str(val),
                "domain": dom,
                "path": path,
            }
        clean_list = list(dedup.values())
        payload = {
            "user_agent": user_agent or old_ua or USER_AGENT,
            "updated_at": int(time.time()),
            "cookie_records": clean_list,
            "cookies": {r["name"]: r["value"] for r in clean_list},
        }
        COOKIES_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def save_cookies_dict(cookies: dict[str, str], user_agent: str | None = None) -> None:
    recs = [
        {"name": str(k), "value": str(v), "domain": "www.avito.ru", "path": "/"}
        for k, v in (cookies or {}).items()
        if k and v is not None
    ]
    if recs:
        save_cookie_records(recs, user_agent=user_agent)


def clear_saved_cookies() -> None:
    try:
        if COOKIES_PATH.exists():
            COOKIES_PATH.unlink()
    except Exception:
        pass


def has_saved_cookies() -> bool:
    records, _ = load_saved_cookie_records()
    return len(records) > 0


def chrome_headers(referer: str | None = None, user_agent: str | None = None) -> dict[str, str]:
    ua = user_agent or USER_AGENT
    same_site = bool(referer and "avito.ru" in referer)
    h = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept-Encoding": "gzip, deflate, br",
        "Cache-Control": "max-age=0",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin" if same_site else "none",
        "Sec-Fetch-User": "?1",
        "sec-ch-ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
    }
    if referer:
        h["Referer"] = referer
    return h


def is_blocked_html(html: str) -> bool:
    if not html:
        return False
    low = html[:25000].lower()
    if 'data-marker="item"' in low or "iva-item-root" in low or '"urlpath"' in low:
        return False
    block_markers = (
        "доступ ограничен",
        "проблема с ip",
        "подозрительная активность",
        "подтвердите, что вы не робот",
        "проверка браузера",
        "подождите, идет загрузка",
        "hcaptcha",
        "geetest",
        "firewall-container",
        "qrator",
        "ddos-guard",
        "captcha",
    )
    return any(m in low for m in block_markers)


def is_genuine_empty_search_html(html: str) -> bool:
    """Проверяет, что Avito реально отдал страницу «Ничего не найдено», а не пустую антибот-заглушку."""
    if not html:
        return False
    low = html.lower()
    empty_markers = (
        "ничего не найдено",
        "ничего не нашлось",
        "объявлений не найдено",
        "по вашему запросу ничего",
        'data-marker="empty-results"',
        '"totalcount":0',
        '"maincount":0',
    )
    return any(m in low for m in empty_markers)


# ---------------------------------------------------------------------------
# v4.1: общий дедлайн скана — площадки сами останавливаются и отдают то, что успели собрать,
# вместо «превышено время ожидания» и пустого результата
# ---------------------------------------------------------------------------
_SCAN_DEADLINE: list[float] = [0.0]


def set_scan_deadline(ts: float) -> None:
    _SCAN_DEADLINE[0] = float(ts or 0.0)


def clear_scan_deadline() -> None:
    _SCAN_DEADLINE[0] = 0.0


def scan_deadline() -> float:
    return _SCAN_DEADLINE[0]


def time_left() -> float:
    """Секунд до дедлайна текущего скана (inf — дедлайна нет: одиночная догрузка, тесты)."""
    d = _SCAN_DEADLINE[0]
    return float("inf") if d <= 0 else d - time.time()


def out_of_time(reserve: float = 10.0) -> bool:
    return time_left() < reserve


def human_delay() -> None:
    s = settings.load_settings()
    lo = max(0.6, float(s.get("delay_min", 1.4)))
    hi = max(lo + 0.3, float(s.get("delay_max", 3.0)))
    # v4.1: ближе к дедлайну скана паузы короче (но не меньше 0.4 с)
    left = time_left()
    if left < 45:
        lo, hi = 0.4, 0.9
    time.sleep(random.uniform(lo, hi))


def market_delay() -> None:
    """Короткая пауза между страницами Юлы/Мешка — у них нет строгого антибота Avito."""
    time.sleep(random.uniform(0.5, 1.1) if time_left() > 45 else random.uniform(0.25, 0.5))


def _create_raw_session(records: list[dict]):
    global _PROFILE_IDX
    if HAS_CURL_CFFI:
        prof = _IMPERSONATE_PROFILES[_PROFILE_IDX % len(_IMPERSONATE_PROFILES)]
        _PROFILE_IDX += 1
        try:
            sess = cffi_requests.Session(impersonate=prof)
        except Exception:
            sess = cffi_requests.Session(impersonate="chrome")
    else:
        sess = requests.Session()

    for r in records:
        try:
            dom = r.get("domain") or "www.avito.ru"
            sess.cookies.set(r["name"], r["value"], domain=dom, path=r.get("path") or "/")
        except Exception:
            pass
    return sess


def reset_http_session(clear_disk: bool = False) -> None:
    """Сбрасывает живую HTTP/TLS-сессию (и при необходимости удаляет протухшие куки с диска)."""
    global _SHARED_HTTP_SESSION, _SHARED_WARMED_AT, _LAST_REFERER
    with _SESS_LOCK:
        if _SHARED_HTTP_SESSION is not None:
            try:
                _SHARED_HTTP_SESSION.close()
            except Exception:
                pass
            _SHARED_HTTP_SESSION = None
        _SHARED_WARMED_AT = 0.0
        _LAST_REFERER = AVITO_BASE + "/"
        if clear_disk:
            clear_saved_cookies()


def inject_browser_cookies(cookie_list: list[dict], user_agent: str | None = None) -> int:
    """
    Импортирует свежие куки из реального браузера (Edge/Chrome) и пересобирает HTTP-сессию,
    чтобы следующие сканы работали быстро и без дублирующихся кук.
    """
    global _SHARED_HTTP_SESSION, _SHARED_WARMED_AT
    clean = [
        {
            "name": str(c["name"]),
            "value": str(c["value"]),
            "domain": str(c.get("domain") or ".avito.ru"),
            "path": str(c.get("path") or "/"),
        }
        for c in (cookie_list or [])
        if c.get("name") and c.get("value")
    ]
    if not clean:
        return 0
    save_cookie_records(clean, user_agent=user_agent or USER_AGENT)
    with _SESS_LOCK:
        if _SHARED_HTTP_SESSION is not None:
            try:
                _SHARED_HTTP_SESSION.close()
            except Exception:
                pass
        _SHARED_HTTP_SESSION = _create_raw_session(clean)
        _SHARED_WARMED_AT = time.time()
    return len(clean)


def _get_or_init_shared_session():
    global _SHARED_HTTP_SESSION
    with _SESS_LOCK:
        if _SHARED_HTTP_SESSION is None:
            records, _ = load_saved_cookie_records()
            _SHARED_HTTP_SESSION = _create_raw_session(records)
        return _SHARED_HTTP_SESSION


class AvitoHttpSession:
    """
    Обёртка над постоянным HTTP/2 пулом соединений Chrome TLS.
    Сохраняет живую сессию между сканами (чтобы 2-й, 3-й и последующие сканы не ломались
    из-за перетирания доменов кук), а при блоке автоматически пересоздаёт чистую сессию.
    """
    def __init__(self):
        self.cfg = settings.load_settings()
        self.pool = ProxyPool(self.cfg.get("proxies") or [])
        _, self.ua = load_saved_cookie_records()

    def warmup(self) -> None:
        global _SHARED_WARMED_AT, _LAST_REFERER
        # Прогреваем главную не чаще раза в 12 минут, чтобы не плодить лишних запросов
        if time.time() - _SHARED_WARMED_AT < 720:
            return
        try:
            self.get(AVITO_BASE + "/", referer=None, timeout=12, _allow_reset_retry=False)
            _SHARED_WARMED_AT = time.time()
            _LAST_REFERER = AVITO_BASE + "/"
            time.sleep(random.uniform(0.45, 0.95))
        except Exception:
            pass

    def get(
        self,
        url: str,
        referer: str | None = None,
        timeout: int = 20,
        _allow_reset_retry: bool = True,
    ) -> SimpleResponse:
        global _LAST_REFERER
        eff_referer = referer if referer is not None else _LAST_REFERER
        retries = max(1, len(self.pool.available())) if self.pool else 1
        last_err: Exception | None = None

        for _ in range(retries):
            sess = _get_or_init_shared_session()
            proxy = self.pool.next()
            proxies = {"http": proxy, "https": proxy} if proxy else None
            headers = chrome_headers(referer=eff_referer, user_agent=self.ua)
            try:
                resp = sess.get(
                    url,
                    headers=headers,
                    proxies=proxies,
                    timeout=timeout,
                    allow_redirects=True,
                )
            except Exception as e:  # noqa: BLE001
                last_err = e
                if proxy:
                    self.pool.mark_dead(proxy)
                    continue
                reset_http_session(clear_disk=False)
                raise BlockedError(f"Ошибка соединения с {urlparse(url).netloc}: {e}", status_code=0) from e

            code = int(resp.status_code)
            text = resp.text or ""

            if code == 200 and not is_blocked_html(text):
                _LAST_REFERER = str(resp.url)
                return SimpleResponse(
                    status_code=code,
                    text=text,
                    content=resp.content,
                    url=str(resp.url),
                    headers=dict(resp.headers),
                )

            if code in (401, 403, 429, 439, 503) or is_blocked_html(text):
                if proxy:
                    self.pool.mark_dead(proxy)
                    continue
                # Если старые куки протухли на 2-м скане — один раз сбрасываем сессию и пробуем начисто
                if _allow_reset_retry and has_saved_cookies():
                    log.info("Куки HTTP-сессии устарели (HTTP %s) — обновляем TLS-сессию...", code)
                    reset_http_session(clear_disk=True)
                    time.sleep(random.uniform(0.6, 1.1))
                    return self.get(url, referer=None, timeout=timeout, _allow_reset_retry=False)

                reset_http_session(clear_disk=False)
                raise BlockedError(
                    f"Avito включил антибот-защиту (HTTP {code})",
                    status_code=code,
                )

            return SimpleResponse(
                status_code=code,
                text=text,
                content=resp.content,
                url=str(resp.url),
                headers=dict(resp.headers),
            )

        raise BlockedError(f"Все прокси недоступны ({last_err})", status_code=0)

    def close(self) -> None:
        # Соединение переиспользуется в общем пуле _SHARED_HTTP_SESSION
        pass


def _origin_referer(url: str) -> str:
    """Referer для картинок: CDN Юлы (cdn*.youla.io) ждёт youla.ru, Мешок — meshok.net, Avito — avito.ru."""
    try:
        host = urlparse(url).netloc.lower()
    except Exception:
        host = ""
    if "youla" in host:
        return "https://youla.ru/"
    if "meshok" in host:
        return "https://meshok.net/"
    if "avito" in host:
        return AVITO_BASE + "/"
    return f"https://{host}/" if host else AVITO_BASE + "/"


def fetch_binary(url: str, timeout: int = 12) -> SimpleResponse | None:
    """Быстро скачивает изображение (img.avito.st / cdn*.youla.io / meshok.net/i/...) для расчёта pHash."""
    cfg = settings.load_settings()
    pool = ProxyPool(cfg.get("proxies") or [])
    proxy = pool.next()
    proxies = {"http": proxy, "https": proxy} if proxy else None
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9",
        "Referer": _origin_referer(url),
    }
    try:
        if HAS_CURL_CFFI:
            r = cffi_requests.get(url, headers=headers, proxies=proxies, timeout=timeout, impersonate="chrome")
        else:
            r = requests.get(url, headers=headers, proxies=proxies, timeout=timeout)
        return SimpleResponse(
            status_code=int(r.status_code),
            text="",
            content=r.content,
            url=str(r.url),
            headers=dict(r.headers),
        )
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Универсальный HTTP-клиент для Юлы и Мешка (отдельные TLS-сессии на каждый сайт)
# ---------------------------------------------------------------------------
_MARKET_SESSIONS: dict[str, object] = {}
_MARKET_LOCK = threading.Lock()

_SITE_COOKIES = {
    # Мешок по умолчанию может отдать английскую версию и цены в $ — просим русский язык и рубли
    "meshok": {"lang": "ru", "cur": "RUB"},
    "youla": {},
}

_HARD_BLOCK_MARKERS = (
    "доступ ограничен",
    "доступ запрещен",
    "access denied",
    "подтвердите, что вы не робот",
    "проверка браузера",
    "checking your browser",
    "ddos-guard",
    "qrator",
    "please enable javascript and cookies",
    "attention required",
    "too many requests",
    "слишком много запросов",
)


def looks_hard_blocked(html: str, ok_markers: tuple[str, ...] = ()) -> bool:
    """
    Антибот-заглушка Юлы/Мешка. В отличие от is_blocked_html (Avito), НЕ реагирует на слово «captcha»
    в обычных скриптах страниц (формы входа Мешка/Юлы содержат recaptcha).
    """
    if not html:
        return False
    low = html[:30000].lower()
    if ok_markers and any(m in low for m in ok_markers):
        return False
    return any(m in low for m in _HARD_BLOCK_MARKERS)


def reset_market_sessions() -> None:
    with _MARKET_LOCK:
        for sess in _MARKET_SESSIONS.values():
            try:
                sess.close()  # type: ignore[attr-defined]
            except Exception:
                pass
        _MARKET_SESSIONS.clear()


def _market_session(site: str):
    with _MARKET_LOCK:
        sess = _MARKET_SESSIONS.get(site)
        if sess is None:
            sess = _create_raw_session([])
            base_dom = {"meshok": "meshok.net", "youla": "youla.ru"}.get(site, "")
            for k, v in (_SITE_COOKIES.get(site) or {}).items():
                try:
                    sess.cookies.set(k, v, domain=base_dom, path="/")
                except Exception:
                    pass
            _MARKET_SESSIONS[site] = sess
        return sess


def market_get(
    site: str,
    url: str,
    referer: str | None = None,
    timeout: int = 18,
    ok_markers: tuple[str, ...] = (),
    extra_headers: dict | None = None,
) -> SimpleResponse:
    """
    GET для Юлы/Мешка через Chrome-TLS (curl_cffi) с ротацией прокси.
    Бросает BlockedError при 403/429/503 или антибот-заглушке.
    """
    cfg = settings.load_settings()
    left = time_left()
    if left != float("inf"):
        timeout = int(max(5, min(timeout, left - 3)))
    pool = ProxyPool(cfg.get("proxies") or [])
    retries = max(1, len(pool.available())) if pool else 1
    last_err: Exception | None = None
    for _ in range(retries):
        sess = _market_session(site)
        proxy = pool.next()
        proxies = {"http": proxy, "https": proxy} if proxy else None
        headers = chrome_headers(referer=referer, user_agent=USER_AGENT)
        if referer:
            try:
                same = urlparse(referer).netloc == urlparse(url).netloc
            except Exception:
                same = False
            headers["Sec-Fetch-Site"] = "same-origin" if same else "cross-site"
        if extra_headers:
            headers.update(extra_headers)
        cookie_hdr = "; ".join(f"{k}={v}" for k, v in (_SITE_COOKIES.get(site) or {}).items())
        if cookie_hdr and not HAS_CURL_CFFI:
            headers["Cookie"] = cookie_hdr
        try:
            resp = sess.get(url, headers=headers, proxies=proxies, timeout=timeout, allow_redirects=True)
        except Exception as e:  # noqa: BLE001
            last_err = e
            if proxy:
                pool.mark_dead(proxy)
                continue
            with _MARKET_LOCK:
                _MARKET_SESSIONS.pop(site, None)
            raise BlockedError(f"Ошибка соединения с {urlparse(url).netloc}: {e}", status_code=0) from e

        code = int(resp.status_code)
        text = resp.text or ""
        if code in (401, 403, 429, 439, 503) or (code == 200 and looks_hard_blocked(text, ok_markers)):
            if proxy:
                pool.mark_dead(proxy)
                continue
            with _MARKET_LOCK:
                _MARKET_SESSIONS.pop(site, None)
            raise BlockedError(f"{site}: антибот-защита (HTTP {code})", status_code=code)
        return SimpleResponse(
            status_code=code,
            text=text,
            content=resp.content,
            url=str(resp.url),
            headers=dict(resp.headers),
        )
    raise BlockedError(f"Все прокси недоступны ({last_err})", status_code=0)
