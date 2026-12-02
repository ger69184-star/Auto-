"""
«Тихий» и безопасный HTTP-клиент для Avito.

Цель — минимизировать активность, но максимизировать безопасность от блокировок:
  * пул прокси с ротацией и авто-«отдыхом» сдохших прокси,
  * ротация реалистичных наборов заголовков браузера (разные UA/платформы),
  * «подогрев» сессии (заход на главную за куками, как делает браузер),
  * случайные задержки между запросами,
  * ретраи с уважением к 429/Retry-After и детект капчи/защиты.
"""
import logging
import random
import time

import requests

from app import settings

log = logging.getLogger("fetcher")

# Полные наборы заголовков, как у реальных браузеров.
BROWSER_HEADER_SETS = [
    {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept-Encoding": "gzip, deflate, br",
        "sec-ch-ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
    },
    {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
                       "(KHTML, like Gecko) Version/17.4 Safari/605.1.15",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9",
        "Accept-Encoding": "gzip, deflate, br",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
    },
    {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, deflate, br",
        "sec-ch-ua": '"Chromium";v="123", "Not-A.Brand";v="99"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Linux"',
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
    },
]

REFERRERS = [
    "https://www.avito.ru/",
    "https://www.google.com/",
    "https://yandex.ru/",
]


class BlockedError(Exception):
    """Avito выдал защиту/капчу или доступ ограничен."""


class ProxyPool:
    def __init__(self, proxies):
        self.all = [str(p).strip() for p in (proxies or []) if str(p).strip()]
        self.dead = {}  # proxy -> время, до которого «отдыхает»
        self._idx = 0

    def available(self):
        now = time.time()
        return [p for p in self.all if self.dead.get(p, 0) < now]

    def next(self):
        avail = self.available()
        if not avail:
            return None
        self._idx = (self._idx + 1) % len(avail)
        return avail[self._idx]

    def mark_dead(self, proxy):
        if proxy:
            self.dead[proxy] = time.time() + 600  # 10 минут отдыха

    def __bool__(self):
        return bool(self.all)


def random_headers(referer: str | None = None) -> dict:
    h = dict(random.choice(BROWSER_HEADER_SETS))
    h["Referer"] = referer or random.choice(REFERRERS)
    return h


def _looks_blocked(resp: requests.Response) -> bool:
    t = (resp.text or "").lower()
    return ("robot" in t and "captcha" in t) or "доступ ограничен" in t or "access denied" in t


def _retry_after(resp, base: float) -> float:
    ra = resp.headers.get("Retry-After")
    try:
        return max(2.0, float(ra))
    except (TypeError, ValueError):
        return base


def _warm(session: requests.Session, pool: ProxyPool):
    """Подогрев сессии: заходим на главную за куками."""
    proxy = pool.next()
    session.get(
        "https://www.avito.ru/",
        headers=random_headers(),
        timeout=15,
        proxies={"http": proxy, "https": proxy} if proxy else None,
    )


def human_delay():
    """Случайная пауза между запросами (из настроек)."""
    s = settings.load_settings()
    lo, hi = s.get("delay_min", 2.0), s.get("delay_max", 5.0)
    time.sleep(random.uniform(lo, hi))


def fetch(url: str, session: requests.Session | None = None,
          retries: int | None = None, timeout: int = 20,
          referer: str | None = None, warmup: bool = False) -> requests.Response:
    """
    Безопасный GET. Возвращает response (200 или иной) либо бросает BlockedError.
    При 429/503 — повтор с уважением к Retry-After. При капче/403 и наличии прокси —
    переключается на другой прокси.

    warmup=True — один раз «подогревает» сессию заходом на главную за куками
    (имитирует браузер). По умолчанию выключено, чтобы не множить лишние запросы
    (один подогрев делается явно перед циклом поиска).
    """
    s = settings.load_settings()
    retries = retries if retries is not None else s["max_retries"]
    pool = ProxyPool(s.get("proxies") or [])
    own = session is None
    if own:
        session = requests.Session()
        if warmup:
            try:
                _warm(session, pool)
            except Exception:
                pass
    try:
        return _fetch_inner(url, session, pool, retries, timeout, referer)
    finally:
        if own:
            session.close()


def _fetch_inner(url, session, pool, retries, timeout, referer) -> requests.Response:
    last_exc = None
    for attempt in range(1, retries + 1):
        proxy = pool.next()
        headers = random_headers(referer)
        proxies = {"http": proxy, "https": proxy} if proxy else None
        try:
            resp = session.get(
                url, headers=headers, timeout=timeout,
                proxies=proxies, allow_redirects=True,
            )
        except requests.RequestException as e:
            last_exc = e
            log.warning("Сетевая ошибка (попытка %s): %s", attempt, e)
            if proxy:
                pool.mark_dead(proxy)
            time.sleep(random.uniform(1.5, 3.5))
            continue

        if resp.status_code == 200:
            return resp
        if resp.status_code in (429, 503):
            wait = _retry_after(resp, 5 * attempt)
            log.warning("Лимит/недоступно (%s), ждём %.1fs", resp.status_code, wait)
            time.sleep(wait)
            continue
        if resp.status_code in (401, 403) or _looks_blocked(resp):
            log.warning("Похоже на защиту/капчу (HTTP %s)", resp.status_code)
            if proxy:
                pool.mark_dead(proxy)
                continue  # попробуем следующий прокси
            raise BlockedError(f"Avito вернул защиту/капчу (HTTP {resp.status_code})")
        return resp  # прочие коды отдаём как есть

    raise BlockedError(f"Не удалось загрузить {url} после {retries} попыток ({last_exc})")
