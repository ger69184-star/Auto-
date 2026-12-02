"""
HTTP-клиент для Avito с маскировкой TLS-отпечатка под реальный Chrome (curl_cffi),
единым профилем заголовков, сохранением кук между запусками и поддержкой прокси.
Без спама WARNING-логами в консоль.
"""
import json
import logging
import random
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


class BlockedError(Exception):
    """Avito ограничил доступ (HTTP 429/439/403 или страница капчи)."""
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


def load_saved_cookies() -> tuple[dict[str, str], str]:
    """Возвращает (cookies_dict, saved_user_agent)."""
    if not COOKIES_PATH.exists():
        return {}, USER_AGENT
    try:
        data = json.loads(COOKIES_PATH.read_text(encoding="utf-8"))
        cookies = data.get("cookies") or {}
        ua = data.get("user_agent") or USER_AGENT
        return {str(k): str(v) for k, v in cookies.items()}, str(ua)
    except Exception:
        return {}, USER_AGENT


def save_cookies_dict(cookies: dict[str, str], user_agent: str | None = None) -> None:
    try:
        existing, old_ua = load_saved_cookies()
        existing.update({str(k): str(v) for k, v in cookies.items() if k and v is not None})
        payload = {
            "user_agent": user_agent or old_ua or USER_AGENT,
            "updated_at": int(time.time()),
            "cookies": existing,
        }
        COOKIES_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def has_saved_cookies() -> bool:
    cookies, _ = load_saved_cookies()
    return len(cookies) > 0


def chrome_headers(referer: str | None = None, user_agent: str | None = None) -> dict[str, str]:
    """Согласованный набор заголовков одного реального Windows Chrome (без смены ОС на лету)."""
    ua = user_agent or USER_AGENT
    same_site = bool(referer and "avito.ru" in referer)
    h = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept-Encoding": "gzip, deflate, br",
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
    low = html[:15000].lower()
    if "data-marker=\"item\"" in low or "iva-item-root" in low:
        return False
    block_markers = (
        "доступ ограничен",
        "проблема с ip",
        "подозрительная активность",
        "подтвердите, что вы не робот",
        "проверка браузера",
        "hcaptcha",
        "geetest",
        "firewall-container",
    )
    return any(m in low for m in block_markers)


def human_delay() -> None:
    s = settings.load_settings()
    lo, hi = s.get("delay_min", 1.5), s.get("delay_max", 3.5)
    time.sleep(random.uniform(lo, hi))


class AvitoHttpSession:
    """
    Держит единую сессию Chrome TLS (curl_cffi) с куками на время обхода страниц.
    """
    def __init__(self):
        self.cfg = settings.load_settings()
        self.pool = ProxyPool(self.cfg.get("proxies") or [])
        self.saved_cookies, self.ua = load_saved_cookies()
        if HAS_CURL_CFFI:
            self._sess = cffi_requests.Session(impersonate="chrome")
        else:
            self._sess = requests.Session()
        for k, v in self.saved_cookies.items():
            try:
                self._sess.cookies.set(k, v, domain=".avito.ru")
            except Exception:
                pass
        self._warmed = bool(self.saved_cookies)

    def warmup(self) -> None:
        if self._warmed:
            return
        try:
            self.get(AVITO_BASE + "/", referer=None, timeout=12)
            self._warmed = True
            time.sleep(random.uniform(0.6, 1.3))
        except Exception:
            pass

    def get(self, url: str, referer: str | None = AVITO_BASE + "/", timeout: int = 20) -> SimpleResponse:
        retries = max(1, len(self.pool.available())) if self.pool else 1
        last_err: Exception | None = None

        for _ in range(retries):
            proxy = self.pool.next()
            proxies = {"http": proxy, "https": proxy} if proxy else None
            headers = chrome_headers(referer=referer, user_agent=self.ua)
            try:
                resp = self._sess.get(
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
                raise BlockedError(f"Ошибка соединения с {urlparse(url).netloc}: {e}", status_code=0) from e

            code = int(resp.status_code)
            text = resp.text or ""

            if code == 200 and not is_blocked_html(text):
                try:
                    cdict = self._sess.cookies.get_dict()
                    if cdict:
                        save_cookies_dict(cdict, self.ua)
                except Exception:
                    pass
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
        try:
            self._sess.close()
        except Exception:
            pass


def fetch_binary(url: str, timeout: int = 15) -> SimpleResponse | None:
    """Скачивает картинку/ресурс (например, с img.avito.st) без лишних задержек."""
    cfg = settings.load_settings()
    pool = ProxyPool(cfg.get("proxies") or [])
    proxy = pool.next()
    proxies = {"http": proxy, "https": proxy} if proxy else None
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9",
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
