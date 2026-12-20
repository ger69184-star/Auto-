"""
Профиль загрузки и «предохранитель» площадки (v4.2 → v5.1).

v5.1: гостевой режим (3 пустых профиля + очередь повторов) удалён — с ним Avito показывал капчу чаще; работает
только основной «прогретый» профиль data/avito_profile (как в 4.1). Ниже — историческое описание v4.2.

  * Пул из 3 изолированных гостевых профилей data/guest_profiles/p1..p3 — у каждого свой каталог браузера,
    свои гостевые куки (без авторизационных!) и свой TLS-отпечаток Chrome. При капче / тихом блоке профиль
    уходит «остывать», работа продолжается на следующем.
  * Circuit Breaker площадки: экспоненциальная пауза 30 с → 2 мин → 5 мин (± jitter) после антибота;
    пока все профили «остывают» — площадку не дёргаем, страницы ждут в очереди повторов.
  * Retry Queue: страница с капчей / пустой заглушкой (без «Ничего не найдено») не теряется — повторяется
    на другом профиле (и другим движком), а если до конца скана не успели — сохраняется в
    data/guest_profiles/retry_queue.json и догружается в начале следующего скана / прогона снайпера.
  * Лимитер площадки: не больше 2 одновременных запросов, между запросами одного «слота» 1.2–2.7 с.
  * Ночной режим снайпера (00:00–08:00 по часам ПК): интервал 240–420 с со случайным разбросом.
  * Метрики загрузки для отчёта скана: с 1-й попытки / через повтор / в очереди / капчи / смены профиля / время.
"""
from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from app import settings

log = logging.getLogger("guest")


def guest_root() -> Path:
    """data/guest_profiles рядом с settings.json (тесты подменяют SETTINGS_PATH → профили и очередь во временной папке)."""
    return Path(settings.SETTINGS_PATH).parent / "guest_profiles"


POOL_SIZE = 3
MAX_PARALLEL_PER_SITE = 2
GAP_RANGE = (1.2, 2.7)          # пауза между запросами одного слота
GAP_RANGE_RUSH = (0.5, 1.0)     # последние ~40 с скана — короче
BACKOFF_STEPS = (30.0, 120.0, 300.0)
BACKOFF_JITTER = 0.25
LEVEL_DECAY_SEC = 20 * 60       # 20 минут без блоков — уровень паузы сбрасывается
NIGHT_HOURS = (0, 8)
NIGHT_INTERVAL = (240, 420)

# TLS-отпечаток curl_cffi ↔ User-Agent ровно той же версии Chrome (несовпадение — частый триггер антибота)
FINGERPRINTS: tuple[tuple[str, str], ...] = (
    ("chrome131", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    ("chrome124", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"),
    ("chrome120", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"),
)
VIEWPORTS = ({"width": 1366, "height": 840}, {"width": 1536, "height": 864}, {"width": 1440, "height": 900})

# Авторизационные куки Avito/Юлы/Мешка — в гостевом режиме НИКОГДА не сохраняем и не отправляем
# v4.4: список сужен — «sx», «ssid», «token», «user_id» Avito ставит и гостям (антибот-сессия); их вырезание
# делало каждый запрос «новым посетителем» и резко увеличивало число капч
_AUTH_COOKIE_RE = re.compile(
    r"^(?:sessid|sessid_\w+|auth|auth_\w+|refresh_token|access_token|remember\w*|"
    r"avito_auth\w*|_ym_auth\w*|uid_token|youla_auth\w*|meshok_auth\w*|PHPSESSID_auth)$",
    re.IGNORECASE,
)

# Что режем на 1-й ступени (выдача) и что — при догрузке кандидатов (картинки нужны для превью и фото-проверки)
# v4.4: стили больше не режем — страница без CSS выглядит для антибота как скрейпер (как в 4.1: только картинки/видео/шрифты)
BLOCK_TYPES_SEARCH = frozenset({"image", "media", "font"})
BLOCK_TYPES_DEEP = frozenset({"media", "font"})
BLOCKED_AD_DOMAINS = (
    "mc.yandex.ru", "an.yandex.ru", "yandex.ru/ads", "adfox", "ads.adfox.ru", "google-analytics.com",
    "googletagmanager.com", "doubleclick.net", "googlesyndication.com", "top-fwz1.mail.ru", "vk.com/rtrg",
    "ad.mail.ru", "counter.yadro.ru", "criteo", "tns-counter.ru", "mediascope", "adriver.ru",
)

def is_auth_cookie(name: str) -> bool:
    return bool(_AUTH_COOKIE_RE.match(str(name or "").strip()))


def strip_auth_cookies(records: list[dict]) -> list[dict]:
    return [r for r in (records or []) if r.get("name") and not is_auth_cookie(r["name"])]


def jitter(sec: float, spread: float = BACKOFF_JITTER) -> float:
    return max(1.0, sec * random.uniform(1.0 - spread, 1.0 + spread))


def backoff_for_level(level: int) -> float:
    """1-й блок → ~30 с, 2-й → ~2 мин, 3-й и дальше → ~5 мин (± 25 %)."""
    if level <= 0:
        return 0.0
    return jitter(BACKOFF_STEPS[min(level, len(BACKOFF_STEPS)) - 1])


def _time_left() -> float:
    try:
        from app import fetcher

        return fetcher.time_left()
    except Exception:  # noqa: BLE001
        return float("inf")


_CFG_CACHE: list = [0.0, {}]


def speed_cfg() -> dict:
    """Настройки скорости (профиль «Сбалансированный» / «Бережный» / «Быстрый» / ручной) — кеш 3 с."""
    now = time.time()
    if now - _CFG_CACHE[0] > 3.0:
        try:
            _CFG_CACHE[1] = settings.load_settings()
        except Exception:  # noqa: BLE001
            _CFG_CACHE[1] = {}
        _CFG_CACHE[0] = now
    return _CFG_CACHE[1]


def gap_range(site: str = "avito") -> tuple[float, float]:
    """
    v4.3: пауза между запросами одного потока берётся из профиля скорости (Настройки → «Пауза мин./макс.»),
    раньше эти поля ни на что не влияли. Юла и Мешок мягче Avito — им 60 % от паузы.
    """
    cfg = speed_cfg()
    try:
        lo = max(0.5, float(cfg.get("delay_min", GAP_RANGE[0])))
        hi = max(lo + 0.2, float(cfg.get("delay_max", GAP_RANGE[1])))
    except (TypeError, ValueError):
        lo, hi = GAP_RANGE
    if site != "avito":
        lo, hi = max(0.4, lo * 0.6), max(0.6, hi * 0.6)
    return lo, hi


def parallel_limit() -> int:
    try:
        return max(1, min(MAX_PARALLEL_PER_SITE, int(speed_cfg().get("parallel_per_site", MAX_PARALLEL_PER_SITE))))
    except (TypeError, ValueError):
        return MAX_PARALLEL_PER_SITE


def request_gap(site: str = "avito") -> float:
    lo, hi = GAP_RANGE_RUSH if _time_left() < 40 else gap_range(site)
    return random.uniform(lo, hi)


# ---------------------------------------------------------------------------
# Гостевые профили
# ---------------------------------------------------------------------------
class GuestProfile:
    def __init__(self, idx: int, root: Path | None = None):
        self.idx = idx
        self.name = f"p{idx + 1}"
        self._root = root
        self.impersonate, self.user_agent = FINGERPRINTS[idx % len(FINGERPRINTS)]
        self.viewport = VIEWPORTS[idx % len(VIEWPORTS)]
        self.cooldown_until = 0.0
        self.blocks = 0
        self.ok_pages = 0
        self.last_reason = ""
        self.lock = threading.RLock()
        self._session = None

    # пути
    @property
    def root(self) -> Path:
        return (self._root or guest_root()) / self.name

    @property
    def browser_dir(self) -> Path:
        return self.root / "browser"

    @property
    def cookies_path(self) -> Path:
        return self.root / "cookies.json"

    # состояние
    def cooling(self, now: float | None = None) -> float:
        return max(0.0, self.cooldown_until - (now or time.time()))

    def is_available(self, now: float | None = None) -> bool:
        return self.cooling(now) <= 0

    # куки (только гостевые)
    def load_cookies(self) -> list[dict]:
        try:
            data = json.loads(self.cookies_path.read_text(encoding="utf-8"))
            recs = data.get("cookie_records") if isinstance(data, dict) else None
            return strip_auth_cookies([r for r in (recs or []) if isinstance(r, dict)])
        except Exception:  # noqa: BLE001
            return []

    def save_cookies(self, records: list[dict]) -> int:
        clean: dict[tuple[str, str, str], dict] = {}
        for r in self.load_cookies() + strip_auth_cookies(records or []):
            if r.get("value") is None:
                continue
            key = (str(r["name"]), str(r.get("domain") or ".avito.ru"), str(r.get("path") or "/"))
            clean[key] = {"name": key[0], "value": str(r["value"]), "domain": key[1], "path": key[2]}
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self.cookies_path.write_text(json.dumps({
                "profile": self.name, "user_agent": self.user_agent, "updated_at": int(time.time()),
                "cookie_records": list(clean.values()),
            }, ensure_ascii=False, indent=1), encoding="utf-8")
            from app.privacy import harden_file

            harden_file(self.cookies_path)
        except Exception as e:  # noqa: BLE001
            log.debug("не сохранились куки %s: %s", self.name, e)
        return len(clean)

    def clear_cookies(self) -> None:
        with self.lock:
            try:
                if self.cookies_path.exists():
                    self.cookies_path.unlink()
            except Exception:  # noqa: BLE001
                pass
            self.drop_session()

    # HTTP-сессия профиля (curl_cffi с отпечатком этого профиля)
    def session(self, factory: Callable[[list[dict], str], object]):
        with self.lock:
            if self._session is None:
                self._session = factory(self.load_cookies(), self.impersonate)
            return self._session

    def drop_session(self) -> None:
        with self.lock:
            if self._session is not None:
                try:
                    self._session.close()  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001
                    pass
            self._session = None

    def status(self, now: float | None = None) -> dict:
        now = now or time.time()
        return {"name": self.name, "cooling_sec": int(self.cooling(now)), "blocks": self.blocks, "ok_pages": self.ok_pages,
                "fingerprint": self.impersonate, "last_reason": self.last_reason}


class MainProfile(GuestProfile):
    """
    v4.4: основной профиль Avito (как в 4.1) — data/avito_profile и data/avito_cookies.json. Здесь копятся куки
    и пройденная капча, поэтому Avito реже показывает проверку. Куки не вырезаются, профиль не «остывает».
    """

    def __init__(self):
        super().__init__(0)
        self.name = "main"
        self.impersonate = "chrome131"
        from app import config

        self.user_agent = config.USER_AGENT
        self.viewport = {"width": 1366, "height": 840}

    @property
    def root(self) -> Path:
        return Path(settings.SETTINGS_PATH).parent

    @property
    def browser_dir(self) -> Path:
        from app import config

        return Path(config.BROWSER_PROFILE_DIR)

    @property
    def cookies_path(self) -> Path:
        from app import config

        return Path(config.COOKIES_PATH)

    def load_cookies(self) -> list[dict]:
        try:
            data = json.loads(self.cookies_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return []
        recs = data.get("cookie_records") if isinstance(data, dict) else None
        if isinstance(recs, list):
            return [{"name": str(r["name"]), "value": str(r["value"]), "domain": str(r.get("domain") or ".avito.ru"),
                     "path": str(r.get("path") or "/")} for r in recs
                    if isinstance(r, dict) and r.get("name") and r.get("value") is not None]
        flat = data.get("cookies") if isinstance(data, dict) else None
        if isinstance(flat, dict):
            return [{"name": str(k), "value": str(v), "domain": ".avito.ru", "path": "/"} for k, v in flat.items()]
        return []

    def save_cookies(self, records: list[dict]) -> int:
        merged: dict[tuple[str, str, str], dict] = {}
        for r in self.load_cookies() + list(records or []):
            if not r.get("name") or r.get("value") is None:
                continue
            key = (str(r["name"]), str(r.get("domain") or ".avito.ru"), str(r.get("path") or "/"))
            merged[key] = {"name": key[0], "value": str(r["value"]), "domain": key[1], "path": key[2]}
        try:
            self.cookies_path.parent.mkdir(parents=True, exist_ok=True)
            self.cookies_path.write_text(json.dumps({
                "user_agent": self.user_agent, "updated_at": int(time.time()), "cookie_records": list(merged.values()),
            }, ensure_ascii=False, indent=1), encoding="utf-8")
            from app.privacy import harden_file

            harden_file(self.cookies_path)
        except Exception as e:  # noqa: BLE001
            log.debug("не сохранились куки основного профиля: %s", e)
        return len(merged)


class GuestPool:
    """Пул гостевых профилей + Circuit Breaker площадки (уровень паузы растёт с каждым блоком подряд)."""

    def __init__(self, size: int = POOL_SIZE, root: Path | None = None, main: bool = False):
        self.main = MainProfile() if main else None
        self.profiles = [GuestProfile(i, root) for i in range(size)]
        self._cur = 0
        self._lock = threading.RLock()
        self.level = 0
        self.last_block_ts = 0.0
        self.rotations = 0

    def _decay(self, now: float) -> None:
        if self.level and now - self.last_block_ts > LEVEL_DECAY_SEC:
            self.level = 0

    def use_main(self) -> bool:
        return self.main is not None

    def current(self) -> GuestProfile:
        if self.use_main():
            return self.main  # type: ignore[return-value]
        with self._lock:
            now = time.time()
            self._decay(now)
            for k in range(len(self.profiles)):
                p = self.profiles[(self._cur + k) % len(self.profiles)]
                if p.is_available(now):
                    self._cur = p.idx
                    return p
            # все остывают — отдаём тот, что освободится раньше (вызывающий сам решит, ждать ли)
            return min(self.profiles, key=lambda x: x.cooldown_until)

    def report_block(self, profile: GuestProfile, reason: str = "капча") -> float:
        """Профиль поймал капчу/тихий блок: «остывает», пул переключается на следующий. Возвращает паузу (с)."""
        if profile is self.main:
            # основной профиль не «остывает» и не переключается: как в 4.1 — пройдите капчу кнопкой «🔓 Капча / Куки»
            profile.blocks += 1
            profile.last_reason = reason
            profile.drop_session()
            return 0.0
        with self._lock:
            now = time.time()
            self._decay(now)
            self.level = min(self.level + 1, len(BACKOFF_STEPS))
            self.last_block_ts = now
            pause = backoff_for_level(self.level)
            profile.cooldown_until = now + pause
            profile.blocks += 1
            profile.last_reason = reason
            profile.drop_session()
            if self._cur == profile.idx:
                self._cur = (profile.idx + 1) % len(self.profiles)
            self.rotations += 1
            log.info("Гостевой профиль %s: %s → остывает %.0f с, дальше %s", profile.name, reason, pause,
                     self.profiles[self._cur].name)
            return pause

    def report_ok(self, profile: GuestProfile) -> None:
        with self._lock:
            profile.ok_pages += 1
            if self.level and time.time() - self.last_block_ts > 60:
                self.level = max(0, self.level - 1)

    def breaker_open(self, now: float | None = None) -> float:
        """>0 — все профили «остывают» (площадка на паузе), секунд до первого свободного."""
        if self.use_main():
            return 0.0
        now = now or time.time()
        return min(p.cooling(now) for p in self.profiles)

    def reset(self, clear_cookies: bool = False) -> None:
        with self._lock:
            for p in self.profiles + ([self.main] if self.main else []):
                p.cooldown_until = 0.0
                p.drop_session()
                if clear_cookies:
                    p.clear_cookies()
            self.level = 0

    def status(self) -> dict:
        now = time.time()
        return {
            "current": self.current().name, "level": self.level, "breaker_open_sec": int(self.breaker_open(now)),
            "rotations": self.rotations, "profiles": [p.status(now) for p in self.profiles],
            "mode": "main" if self.use_main() else "guest",
            "main": self.main.status(now) if self.main else None,
        }


POOL = GuestPool(main=True)
# ---------------------------------------------------------------------------
# Лимитер площадки: ≤ 2 одновременных запроса, между запросами слота 1.2–2.7 с
# ---------------------------------------------------------------------------
class SiteLimiter:
    """
    Не больше `slots` одновременных запросов к площадке; каждый поток между своими запросами выдерживает
    случайную паузу 1.2–2.7 с (у браузера — между страницами). Пауза «до следующего запроса», а не после
    последнего — одиночная догрузка не ждёт впустую.
    """

    def __init__(self, slots: int = MAX_PARALLEL_PER_SITE, site: str = "avito"):
        self.slots = slots
        self.site = site
        self._cond = threading.Condition()
        self._active = 0
        self._lock = threading.Lock()
        self._next: dict[int, float] = {}  # поток → когда ему можно следующий запрос

    def max_slots(self) -> int:
        """Профиль «Бережный» — 1 поток, остальные — 2 (но не больше slots). Avito на основном профиле — 1 поток, как в 4.1."""
        if self.site == "avito" and POOL.use_main():
            return 1
        return max(1, min(self.slots, parallel_limit()))

    @contextmanager
    def slot(self):
        ident = threading.get_ident()
        with self._lock:
            ready_at = self._next.get(ident, 0.0)
        wait = ready_at - time.time()
        if wait > 0:
            time.sleep(min(wait, 6.0))
        with self._cond:
            while self._active >= self.max_slots():
                self._cond.wait(0.5)
            self._active += 1
        try:
            yield
        finally:
            with self._lock:
                now = time.time()
                self._next[ident] = now + request_gap(self.site)
                if len(self._next) > 64:
                    self._next = {k: v for k, v in self._next.items() if v > now}
            with self._cond:
                self._active -= 1
                self._cond.notify()


LIMITERS: dict[str, SiteLimiter] = {s: SiteLimiter(site=s) for s in ("avito", "youla", "meshok")}


def limiter(site: str) -> SiteLimiter:
    if site not in LIMITERS:
        LIMITERS[site] = SiteLimiter(site=site)
    return LIMITERS[site]


# ---------------------------------------------------------------------------
# Ночной режим снайпера
# ---------------------------------------------------------------------------
def is_night(now: datetime | None = None) -> bool:
    h = (now or datetime.now()).hour
    return NIGHT_HOURS[0] <= h < NIGHT_HOURS[1]


def sniper_interval(cfg: dict, now: datetime | None = None) -> int:
    """Днём — из настроек (≥ 30 с) ± 15 %; ночью (00:00–08:00) — 240–420 с со случайным разбросом."""
    if is_night(now) and cfg.get("sniper_night_mode", True):
        return int(random.uniform(*NIGHT_INTERVAL))
    base = max(30, int(cfg.get("sniper_interval_sec", 45) or 45))
    return int(max(30, base * random.uniform(0.85, 1.15)))


def merge_metrics(items: list[dict]) -> dict:
    out: dict = {}
    for m in items:
        for k, v in (m or {}).items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[k] = round(out.get(k, 0) + v, 1) if isinstance(v, float) else out.get(k, 0) + v
    return out


def status() -> dict:
    return {**POOL.status(), "night": is_night()}


def reset_all(clear_cookies: bool = False) -> None:
    POOL.reset(clear_cookies=clear_cookies)
