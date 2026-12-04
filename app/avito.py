"""
Парсер и двухконтурный сканер Avito (👕 Одежда + 👟 Обувь) v3.0 (общие хелперы — app/common.py, мульти-площадки — app/scanner.py).

Ключевые улучшения стабильности и обхода:
  * Постоянный воркер браузера (_BrowserWorker) в выделенном потоке:
    больше никаких блокировок профиля Edge/Chrome (SingletonLock) после 1-го скана!
    Второй, третий и десятый сканы работают мгновенно в уже прогретом контексте.
  * Детектор «тихого блока» (HTTP 200 с пустой JS-заглушкой без карточек и без
    маркера «Ничего не найдено») с бесшовной передачей оставшихся URL в браузер.
  * Точный экспорт кук с сохранением domain/path в живую TLS-сессию curl_cffi.
  * Блокировка сторонних трекеров (метрики/рекламы) и плавный человеческий скролл.
  * Авто-оценка состояния вещи (4..10/10) и распознавание 200+ брендов (вкл. Raf Simons
    и динамический подхват редких архивных марок из поискового запроса).
"""
import asyncio
import atexit
from collections.abc import Callable
import json
import logging
import queue
import random
import re
import sys
import threading
import time
from typing import Optional
from urllib.parse import quote, unquote, urljoin, urlparse

from bs4 import BeautifulSoup

from app import fetcher, settings
from app.config import (
    AVITO_BASE,
    AVITO_CATEGORY_ALL,
    BRAND_CYRILLIC_EQUIV,
    BROWSER_PROFILE_DIR,
    DEFAULT_CLOTHING_QUERIES,
    DEFAULT_FOOTWEAR_QUERIES,
    USER_AGENT,
    folk_queries_for,
    normalize_region,
)
from app.fetcher import (
    AvitoHttpSession,
    BlockedError,
    inject_browser_cookies,
    is_blocked_html,
    is_genuine_empty_search_html,
    reset_http_session,
)
from app.common import collapse_clones, enrich_and_filter, enrich_item, parse_seller_meta, price_from_text
from app.seller_trust import classify_profile_titles, parse_profile_counters
from app.fetcher import looks_hard_blocked
from app.matcher import (
    CLOTHING_KEYWORDS,
    FOOTWEAR_KEYWORDS,
    detect_brand,
    kw_in,
)

log = logging.getLogger("avito")

ITEM_HREF_RE = re.compile(r"_\d{7,}(?:[/?#]|$)")
HTTP_URL_RE = re.compile(r"https?://[^\s,\"'<>]+")

BLOCKED_TRACKER_DOMAINS = (
    "mc.yandex.ru",
    "an.yandex.ru",
    "google-analytics.com",
    "googletagmanager.com",
    "top-fwz1.mail.ru",
    "vk.com/rtrg",
    "doubleclick.net",
)

STEALTH_INIT_SCRIPT = """
(() => {
  Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
  window.chrome = window.chrome || {
    app: { isInstalled: false },
    runtime: {},
    csi: () => ({}),
    loadTimes: () => ({})
  };
  Object.defineProperty(navigator, 'languages', { get: () => ['ru-RU', 'ru', 'en-US', 'en'] });
  Object.defineProperty(navigator, 'platform', { get: () => 'Win32' });
  Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8 });
  Object.defineProperty(navigator, 'deviceMemory', { get: () => 8 });
  if (navigator.permissions && navigator.permissions.query) {
    const origQuery = navigator.permissions.query.bind(navigator.permissions);
    navigator.permissions.query = (params) => (
      params && params.name === 'notifications'
        ? Promise.resolve({ state: Notification.permission })
        : origQuery(params)
    );
  }
})();
"""


def _make_soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:
        return BeautifulSoup(html, "html.parser")


def _extract_id_from_url(url: str) -> str:
    m = re.search(r"_(\d{7,})(?:[/?#]|$)", url or "")
    if m:
        return m.group(1)
    m = re.search(r"(\d{7,})(?:[/?#]|$)", url or "")
    return m.group(1) if m else ""


def _price_from_text(text: str) -> Optional[int]:
    """Цена из текста Avito (поддержка \u205f/NBSP-разделителей и копеек «.00»)."""
    return price_from_text(text)


def _clean_text(node) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip() if node else ""


def _extract_card_images(card) -> list[str]:
    """Собирает все доступные фото из слайдера карточки Avito (до 8 штук)."""
    urls: list[str] = []

    def _add(u: str):
        u = u.strip()
        if u.startswith("//"):
            u = "https:" + u
        if not u.startswith("http") or u.endswith(".svg") or "data:" in u:
            return
        if u not in urls:
            urls.append(u)

    for li in card.select('[data-marker^="slider-image/image-"]'):
        dm = li.get("data-marker") or ""
        idx = dm.find("http")
        if idx != -1:
            _add(dm[idx:])

    for img in card.select("img"):
        srcset = (img.get("srcset") or "").strip()
        if srcset:
            found_urls = HTTP_URL_RE.findall(srcset)
            if found_urls:
                _add(found_urls[-1])
                continue
        for attr in ("src", "data-src"):
            val = (img.get(attr) or "").strip()
            if val:
                _add(val)

    return urls[:8]


def _find_item_link(card):
    link = card.select_one('a[data-marker="item-title"]') or card.select_one('a[itemprop="url"]')
    if link and link.get("href"):
        return link
    for a in card.select("a[href]"):
        href = a.get("href") or ""
        if ITEM_HREF_RE.search(href):
            return a
    return None


def _parse_search_html(html: str, base_url: str = AVITO_BASE) -> list[dict]:
    soup = _make_soup(html)
    results: list[dict] = []

    cards = soup.select('[data-marker="item"]')
    if not cards:
        cards = soup.select('div[class*="iva-item-root"]')

    for card in cards:
        try:
            if card.get("data-marker") == "item-sold":
                continue

            link = _find_item_link(card)
            if not link:
                continue
            href = (link.get("href") or "").strip()
            url = urljoin(base_url, href).split("?")[0]
            ext_id = card.get("data-item-id") or _extract_id_from_url(url)
            if not ext_id:
                continue

            h3 = card.select_one('[itemprop="name"]') or card.select_one("h3")
            title = _clean_text(h3) or (link.get("title") or "").strip() or _clean_text(link)
            if not title:
                continue

            meta_price = card.select_one('meta[itemprop="price"]')
            price = None
            if meta_price and meta_price.get("content"):
                price = _price_from_text(meta_price.get("content", ""))
            if price is None:
                p_strong = card.select_one('[data-marker="item-price"] strong') or card.select_one('[data-marker="item-price"]')
                price = _price_from_text(_clean_text(p_strong))

            meta_desc = card.select_one('meta[itemprop="description"]')
            desc = (meta_desc.get("content") or "").strip() if meta_desc else ""
            if not desc:
                desc_node = (
                    card.select_one('[class*="iva-item-description"]')
                    or card.select_one('[data-marker="item-description"]')
                )
                desc = _clean_text(desc_node)

            params_node = card.select_one('[data-marker="item-specific-params"]')
            params = _clean_text(params_node)

            images = _extract_card_images(card)
            image_url = images[0] if images else ""

            loc_node = (
                card.select_one('[data-marker="item-address"]')
                or card.select_one('[class*="geo-root"]')
            )
            location = _clean_text(loc_node)

            date_node = card.select_one('[data-marker="item-date"]')
            posted_at = _clean_text(date_node)

            seller_node = (
                card.select_one('[data-marker*="seller-info/name"]')
                or card.select_one('[class*="iva-item-sellerInfo"] a')
            )
            seller = _clean_text(seller_node)

            rating_node = (
                card.select_one('[data-marker="seller-rating/score"]')
                or card.select_one('[class*="SellerRating"]')
            )
            seller_rating = _clean_text(rating_node)

            has_delivery = bool(
                card.select_one('[data-marker*="delivery"]')
                or "доставк" in _clean_text(card.select_one('[class*="delivery"]')).lower()
            )

            results.append({
                "source": "avito",
                "external_id": str(ext_id),
                "title": title,
                "description": desc,
                "params": params,
                "price": price,
                "url": url,
                "image_url": image_url,
                "images": images,
                "location": location,
                "seller": seller,
                "seller_rating": seller_rating,
                "has_delivery": has_delivery,
                "posted_at": posted_at,
                "image_hash": "",
            })
        except Exception as e:  # noqa: BLE001
            log.debug("Пропуск карточки: %s", e)
            continue

    # Дополняем или берём из встроенного Hydration JSON, если DOM отрендерился частично
    json_items = _parse_embedded_json(html, base_url)
    if not results:
        return json_items
    if json_items:
        by_id = {r["external_id"]: r for r in results}
        for ji in json_items:
            eid = ji["external_id"]
            if eid in by_id:
                cur = by_id[eid]
                if not cur.get("images") and ji.get("images"):
                    cur["images"] = ji["images"]
                    cur["image_url"] = ji["images"][0]
                if not cur.get("description") and ji.get("description"):
                    cur["description"] = ji["description"]
            else:
                results.append(ji)

    return results


def _category_name(cat) -> str:
    """v3.6: категория во встроенном JSON — строка или {"name": ...} (раньше читался ключ " category" с пробелом)."""
    if isinstance(cat, dict):
        return str(cat.get("name") or cat.get("title") or "")
    return str(cat or "")


def _parse_embedded_json(html: str, base_url: str) -> list[dict]:
    found: list[dict] = []
    seen: set[str] = set()
    candidates: list[str] = []
    for m in re.finditer(r'window\.__initialData__\s*=\s*"([^"]+)"', html):
        try:
            candidates.append(unquote(m.group(1)))
        except Exception:
            pass
    for m in re.finditer(r'<script[^>]*type="(?:application/json|mime/invalid)"[^>]*>(.*?)</script>', html, re.DOTALL):
        body = m.group(1).strip()
        if "urlPath" in body:
            candidates.append(unquote(body) if body.startswith("%7B") else body)

    def _walk(obj):
        if isinstance(obj, dict):
            if obj.get("id") and obj.get("title") and obj.get("urlPath"):
                eid = str(obj["id"])
                if eid in seen:
                    return
                seen.add(eid)
                price_val = None
                pd = obj.get("priceDetailed")
                if isinstance(pd, dict):
                    price_val = pd.get("value")
                images: list[str] = []
                imgs = obj.get("images")
                if isinstance(imgs, list):
                    for im_dict in imgs[:8]:
                        if isinstance(im_dict, dict):
                            vals = [v for v in im_dict.values() if isinstance(v, str) and v.startswith("http")]
                            if vals and vals[-1] not in images:
                                images.append(vals[-1])
                geo = obj.get("geo") if isinstance(obj.get("geo"), dict) else {}
                has_deliv = bool(obj.get("delivery") or obj.get("hasDelivery"))
                iva_step = str(obj.get("iva") or "")
                found.append({
                    "source": "avito",
                    "external_id": eid,
                    "title": str(obj.get("title") or "").strip(),
                    "description": str(obj.get("description") or "").strip(),
                    "params": _category_name(obj.get("category")),
                    "price": int(price_val) if isinstance(price_val, (int, float)) else None,
                    "url": urljoin(base_url, str(obj["urlPath"])).split("?")[0],
                    "image_url": images[0] if images else "",
                    "images": images,
                    "location": str(geo.get("formattedAddress") or ""),
                    "seller": "",
                    "seller_rating": "",
                    "has_delivery": has_deliv or ("delivery" in iva_step.lower()),
                    "posted_at": "",
                    "image_hash": "",
                })
                return
            for v in obj.values():
                _walk(v)
        elif isinstance(obj, list):
            for el in obj:
                _walk(el)

    for raw in candidates:
        try:
            _walk(json.loads(raw))
        except Exception:
            continue

    return found


def _build_avito_search_url(
    region: str,
    query: str,
    sort_avito: str = "date",
    page: int = 1,
    min_price: int | None = None,
    max_price: int | None = None,
    only_delivery: bool = False,
) -> str:
    reg = normalize_region(region)
    base = f"{AVITO_BASE}/{reg}/{AVITO_CATEGORY_ALL}"
    params: list[str] = []
    if reg != "all":
        params.append("cd=1")
    if only_delivery:
        params.append("d=1")
    eff_min = max(300, int(min_price)) if min_price else 300
    params.append(f"pmin={eff_min}")
    if max_price and int(max_price) > 0:
        params.append(f"pmax={int(max_price)}")
    if query.strip():
        params.append(f"q={quote(query.strip())}")
    if sort_avito == "date":
        params.append("s=104")
    elif sort_avito == "price_asc":
        params.append("s=1")
    if page > 1:
        params.append(f"p={page}")
    return f"{base}?{'&'.join(params)}"


def _has_type_keyword(q: str) -> bool:
    return kw_in(q, CLOTHING_KEYWORDS) or kw_in(q, FOOTWEAR_KEYWORDS)


def _plan_queries(
    raw_query: str,
    item_type: str,
    include_keywords: str = "",
    expand_cyrillic: bool = False,
    folk: bool | None = None,
    max_queries: int = 6,
) -> list[str]:
    if folk is None:
        try:
            folk = bool(settings.load_settings().get("folk_queries", True))
        except Exception:  # noqa: BLE001
            folk = True
    brands_or_parts = [p.strip() for p in (raw_query or "").split(",") if p.strip()]
    inc_parts = [k.strip() for k in (include_keywords or "").split(",") if k.strip()]

    if not brands_or_parts and not inc_parts:
        if item_type == "clothing":
            return list(DEFAULT_CLOTHING_QUERIES[:3])
        if item_type == "footwear":
            return list(DEFAULT_FOOTWEAR_QUERIES[:3])
        return [
            DEFAULT_CLOTHING_QUERIES[0],
            DEFAULT_FOOTWEAR_QUERIES[0],
            DEFAULT_CLOTHING_QUERIES[1],
            DEFAULT_FOOTWEAR_QUERIES[1],
        ]

    if expand_cyrillic and brands_or_parts:
        expanded: list[str] = []
        for b in brands_or_parts:
            expanded.append(b)
            cyr = BRAND_CYRILLIC_EQUIV.get(b.lower())
            if not cyr:
                canon = detect_brand(b)
                if canon:
                    cyr = BRAND_CYRILLIC_EQUIV.get(canon.lower())
            if cyr and cyr not in [x.lower() for x in expanded]:
                expanded.append(cyr)
        brands_or_parts = expanded

    queries: list[str] = []
    if brands_or_parts and inc_parts:
        for b in brands_or_parts[:4]:
            for kw in inc_parts[:2]:
                queries.append(f"{b} {kw}".strip())
    elif brands_or_parts:
        for b in brands_or_parts[:6]:
            if item_type == "footwear" and not _has_type_keyword(b):
                queries.append(f"{b} кроссовки")
            else:
                queries.append(b)
    else:
        queries.extend(inc_parts[:4])

    # v4.0: «народные» запросы для незнающих продавцов (C.P. Company → «кофта с очками»). Ставим их ПОСЛЕ
    # основных и не больше 3 — чтобы не раздувать число запросов к площадке.
    if folk and brands_or_parts and not inc_parts and item_type != "footwear":
        extra: list[str] = []
        for b in brands_or_parts[:3]:
            for fq in folk_queries_for(b):
                if fq.lower() not in [x.lower() for x in queries + extra]:
                    extra.append(fq)
        n_main = min(len(queries), max(1, max_queries - 3))
        queries = queries[:n_main] + extra[: max_queries - n_main]

    return queries[:max_queries]


def _clean_stale_profile_locks() -> None:
    """Удаляет зависшие lock-файлы профиля браузера, если предыдущий процесс завершился некорректно."""
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        p = BROWSER_PROFILE_DIR / name
        try:
            if p.exists() or p.is_symlink():
                p.unlink()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Постоянный браузерный движок в одном выделенном потоке (_BrowserWorker)
# ---------------------------------------------------------------------------
class _BrowserWorker:
    """
    Держит Playwright и контекст Chrome/Edge в ОДНОМ выделенном системном потоке.
    Это полностью решает проблему блокировки профиля data/avito_profile и падений
    на 2-м, 3-м и последующих сканах в Windows!
    """
    def __init__(self, persistent: bool = True, name: str = "avito-browser-worker") -> None:
        # persistent=True — общий профиль data/avito_profile (куки Avito, капча); False — «чистый» контекст
        # без профиля для Юлы/Мешка: работает ПАРАЛЛЕЛЬНО с Avito, а не ждёт его в очереди (v4.1)
        self._q: queue.Queue = queue.Queue()
        self._started = False
        self._start_lock = threading.Lock()
        self._persistent = persistent
        self._name = name

    def _ensure_started(self) -> None:
        with self._start_lock:
            if self._started:
                return
            t = threading.Thread(target=self._loop, name=self._name, daemon=True)
            t.start()
            self._started = True

    def submit(self, cmd: str, payload: dict, timeout: float = 150.0):
        self._ensure_started()
        res_q: queue.Queue = queue.Queue(maxsize=1)
        self._q.put((cmd, payload, res_q))
        try:
            ok, val = res_q.get(timeout=timeout)
            if ok:
                return val
            raise RuntimeError(str(val))
        except queue.Empty as e:
            raise RuntimeError("Превышено время ожидания ответа от браузера.") from e

    def _loop(self) -> None:
        if sys.platform == "win32":
            try:
                asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            except Exception:
                pass

        pw_cm = None
        pw = None
        ctx = None
        browser_obj = None
        ch_name = "browser"
        last_used = 0.0

        def _close_ctx():
            nonlocal ctx, browser_obj
            if ctx is not None:
                try:
                    ctx.close()
                except Exception:
                    pass
                ctx = None
            if browser_obj is not None:
                try:
                    browser_obj.close()
                except Exception:
                    pass
                browser_obj = None

        def _ensure_pw():
            nonlocal pw_cm, pw
            if pw is None:
                from playwright.sync_api import sync_playwright  # type: ignore
                pw_cm = sync_playwright()
                pw = pw_cm.start()
            return pw

        def _route_handler(block_media: bool):
            heavy = ("image", "media", "font") if block_media else ()

            def _h(route):
                try:
                    req = route.request
                    if any(d in req.url for d in BLOCKED_TRACKER_DOMAINS) or (heavy and req.resource_type in heavy):
                        return route.abort()
                    return route.continue_()
                except Exception:  # noqa: BLE001
                    try:
                        return route.continue_()
                    except Exception:  # noqa: BLE001
                        return None
            return _h

        def _open_ctx(headless: bool, proxy: str | None, block_media: bool = True):
            nonlocal ctx, ch_name, browser_obj
            p = _ensure_pw()
            if self._persistent:
                BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
                _clean_stale_profile_locks()

            args = [
                "--disable-blink-features=AutomationControlled",
                "--disable-background-mode",
                "--disable-backgrounding-occluded-windows",
                "--disable-features=Translate,msEdgeBackgroundMode,StartupBoost",
                "--no-first-run",
                "--no-default-browser-check",
                "--no-service-autorun",
            ]
            if sys.platform.startswith("linux"):
                args.append("--no-sandbox")

            common_kw = dict(
                user_data_dir=str(BROWSER_PROFILE_DIR),
                headless=headless,
                args=args,
                locale="ru-RU",
                timezone_id="Europe/Moscow",
                user_agent=USER_AGENT,
                viewport={"width": 1366, "height": 840},
            )
            if proxy:
                common_kw["proxy"] = {"server": proxy}

            # Сначала пробуем Chrome (не имеет фонового StartupBoost Windows), затем Edge, затем Chromium
            last_err = None
            for channel in ("chrome", "msedge", None):
                try:
                    kw = dict(common_kw)
                    if channel:
                        kw["channel"] = channel
                    if self._persistent:
                        c = p.chromium.launch_persistent_context(**kw)
                    else:
                        launch_kw = {k: kw[k] for k in ("headless", "args", "channel", "proxy") if k in kw}
                        b = p.chromium.launch(**launch_kw)
                        try:
                            c = b.new_context(**{k: kw[k] for k in ("locale", "timezone_id", "user_agent", "viewport") if k in kw})
                        except Exception:
                            b.close()
                            raise
                        browser_obj = b
                    c.add_init_script(STEALTH_INIT_SCRIPT)
                    # v4.1: режем трекеры, а при скане — ещё и картинки/шрифты/видео (ссылки на фото остаются в HTML):
                    # страница грузится в 2–4 раза быстрее, меньше таймаутов
                    c.route("**/*", _route_handler(block_media))
                    ctx = c
                    ch_name = channel or "chromium"
                    return ctx, ch_name
                except Exception as e:  # noqa: BLE001
                    last_err = e
                    continue
            short = str(last_err).strip().splitlines()[0][:160] if last_err else "нет Chrome/Edge"
            if "Executable doesn't exist" in str(last_err):
                short = "Chrome/Edge не найден — установите браузер или выполните «python -m playwright install chromium»"
            raise RuntimeError(f"Не удалось запустить браузер: {short}")

        def _sync_cookies_from_ctx(c) -> int:
            try:
                cookies = c.cookies("https://www.avito.ru")
                return inject_browser_cookies(cookies, user_agent=USER_AGENT)
            except Exception:
                return 0

        while True:
            try:
                item = self._q.get(timeout=45.0)
            except queue.Empty:
                # Закрываем простаивающий контекст через 4 минуты тишины, чтобы не держать ОЗУ
                if ctx is not None and (time.time() - last_used > 240):
                    _close_ctx()
                continue

            cmd, payload, res_q = item
            last_used = time.time()

            if cmd == "reset":
                if payload.get("clear_profile_cookies") and ctx is not None:
                    try:
                        ctx.clear_cookies()
                    except Exception:
                        pass
                _close_ctx()
                res_q.put((True, {"ok": True}))
                continue

            if cmd == "unlock":
                _close_ctx()
                cfg = settings.load_settings()
                proxies = cfg.get("proxies") or []
                proxy = proxies[0] if proxies else None
                timeout_sec = int(payload.get("timeout_sec", 120))
                try:
                    c, used_ch = _open_ctx(headless=False, proxy=proxy, block_media=False)
                    try:
                        page = c.pages[0] if c.pages else c.new_page()
                        page.goto(f"{AVITO_BASE}/all/{AVITO_CATEGORY_ALL}", wait_until="domcontentloaded", timeout=30000)
                        deadline = time.time() + timeout_sec
                        unlocked = False
                        while time.time() < deadline:
                            try:
                                html = page.content()
                                if not is_blocked_html(html) and (
                                    'data-marker="item"' in html
                                    or "iva-item-root" in html
                                    or 'data-marker="search-form' in html
                                ):
                                    unlocked = True
                                    break
                            except Exception:
                                pass
                            page.wait_for_timeout(1300)

                        saved = _sync_cookies_from_ctx(c)
                        if unlocked:
                            res_q.put((True, {
                                "ok": True,
                                "browser": used_ch,
                                "cookies_saved": saved,
                                "message": f"Доступ подтверждён ({used_ch}), сохранено кук: {saved}.",
                            }))
                        else:
                            res_q.put((True, {
                                "ok": False,
                                "browser": used_ch,
                                "cookies_saved": saved,
                                "error": "Окно закрыто до загрузки Avito или истекло время ожидания.",
                            }))
                    finally:
                        _close_ctx()
                except Exception as e:  # noqa: BLE001
                    _close_ctx()
                    res_q.put((True, {
                        "ok": False,
                        "error": f"Не удалось открыть окно браузера ({e}). Доступно при локальном запуске на ПК.",
                    }))
                continue

            if cmd == "fetch_urls":
                urls_with_labels: list[tuple[str, str]] = payload["urls"]
                on_progress = payload.get("on_progress")
                site = payload.get("site") or "avito"
                wait_sel = payload.get("wait_selector") or (
                    '[data-marker="item"], [class*="iva-item-root"], [data-marker="empty-results"]'
                )
                ok_markers = tuple(payload.get("ok_markers") or ())
                cfg = settings.load_settings()
                proxies = cfg.get("proxies") or []
                proxy = proxies[0] if proxies else None

                html_pages: list[str] = []
                warnings: list[str] = []
                total = len(urls_with_labels)

                try:
                    # Проверяем живость существующего контекста или поднимаем новый
                    if ctx is not None:
                        try:
                            _ = ctx.pages
                        except Exception:
                            _close_ctx()
                    if ctx is None:
                        _open_ctx(headless=True, proxy=proxy, block_media=bool(cfg.get("browser_block_media", True)))

                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    deadline = float(payload.get("deadline") or 0.0)
                    errors_in_row = 0
                    item_markers = ok_markers or ('data-marker="item"', "iva-item-root")
                    for i, (target_url, label) in enumerate(urls_with_labels):
                        if deadline and i and time.time() > deadline - 8:
                            warnings.append(f"{site}: лимит времени скана — загружено {len(html_pages)} из {total} страниц")
                            break
                        if on_progress:
                            try:
                                on_progress(i + 1, total, f"[{ch_name}] {label}")
                            except Exception:
                                pass
                        goto_ms = 18000
                        if deadline:
                            goto_ms = int(max(6000, min(goto_ms, (deadline - time.time() - 4) * 1000)))
                        try:
                            if page.is_closed():
                                page = ctx.new_page()
                            content = ""
                            try:
                                page.goto(target_url, wait_until="domcontentloaded", timeout=goto_ms)
                            except Exception as ge:  # noqa: BLE001
                                # v4.1: таймаут goto ≠ пустая страница — часто карточки уже в DOM, забираем их
                                try:
                                    content = page.content()
                                except Exception:  # noqa: BLE001
                                    content = ""
                                if not any(m in content for m in item_markers):
                                    raise ge
                                log.info("goto по таймауту, но карточки уже на странице (%s) — берём", label)
                            if not content:
                                try:
                                    page.wait_for_selector(wait_sel, timeout=4500)
                                except Exception:
                                    page.wait_for_timeout(900)

                                # Плавный микро-скролл для догрузки цен и слайдера фото
                                try:
                                    page.evaluate("window.scrollBy(0, 480)")
                                    page.wait_for_timeout(200)
                                    page.evaluate("window.scrollBy(0, 520)")
                                    page.wait_for_timeout(180)
                                except Exception:
                                    pass

                                content = page.content()
                            blocked_now = (
                                is_blocked_html(content) if site == "avito"
                                else looks_hard_blocked(content, ok_markers)
                            )
                            if blocked_now:
                                warnings.append(
                                    "Avito запросил капчу. Нажмите «🔓 Капча / Куки», один раз пройдите проверку в окне браузера — куки сохранятся."
                                    if site == "avito"
                                    else f"{site}: сайт показал антибот-проверку в браузере — повторите позже или включите прокси."
                                )
                                break

                            html_pages.append(content)
                            errors_in_row = 0
                            if site == "avito":
                                _sync_cookies_from_ctx(ctx)
                            if i + 1 < total:
                                time.sleep(random.uniform(0.8, 1.5) if site == "avito" else random.uniform(0.3, 0.7))
                        except Exception as e:  # noqa: BLE001
                            errors_in_row += 1
                            log.info("Ошибка загрузки вкладки (%s), переоткрываем вкладку...", e)
                            try:
                                page.close()
                            except Exception:
                                pass
                            try:
                                page = ctx.new_page()
                            except Exception:  # noqa: BLE001
                                _close_ctx()
                                _open_ctx(headless=True, proxy=proxy, block_media=bool(cfg.get("browser_block_media", True)))
                                page = ctx.new_page()
                            msg = str(e).strip().splitlines()[0][:90] if str(e).strip() else type(e).__name__
                            warnings.append(f"Таймаут страницы «{label}» ({msg}).")
                            # v4.1: одна медленная страница больше не обрывает весь скан — идём к следующему запросу
                            if errors_in_row >= 2:
                                warnings.append(f"{site}: две страницы подряд не загрузились — остальные пропущены")
                                break

                    res_q.put((True, (html_pages, f"browser:{ch_name}", warnings)))
                except Exception as e:  # noqa: BLE001
                    _close_ctx()
                    res_q.put((True, ([], "browser", [str(e)])))


_BROWSER_WORKER = _BrowserWorker()
# v4.1: отдельный браузер для Юлы и Мешка — не ждут в очереди за Avito, сканируются параллельно
_MARKET_BROWSER = _BrowserWorker(persistent=False, name="market-browser-worker")


def _fetch_urls_via_browser(
    urls_with_labels: list[tuple[str, str]],
    headless: bool = True,
    on_progress: Callable[[int, int, str], None] | None = None,
    site: str = "avito",
    wait_selector: str | None = None,
    ok_markers: tuple[str, ...] = (),
) -> tuple[list[str], str, list[str]]:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return [], "none", ["Пакет playwright не установлен (запустите start.bat)."]

    deadline = fetcher.scan_deadline()
    wait_sec = 140.0
    if deadline:
        wait_sec = max(20.0, min(wait_sec, deadline - time.time() + 12))
    worker = _BROWSER_WORKER if site == "avito" else _MARKET_BROWSER
    try:
        return worker.submit(
            "fetch_urls",
            {
                "urls": urls_with_labels,
                "headless": headless,
                "on_progress": on_progress,
                "site": site,
                "wait_selector": wait_selector,
                "ok_markers": ok_markers,
                "deadline": deadline,
            },
            timeout=wait_sec,
        )
    except Exception as e:  # noqa: BLE001
        return [], "browser", [str(e)]


def fetch_urls_via_browser(
    urls_with_labels: list[tuple[str, str]],
    site: str,
    wait_selector: str | None = None,
    ok_markers: tuple[str, ...] = (),
    on_progress: Callable[[int, int, str], None] | None = None,
) -> tuple[list[str], str, list[str]]:
    """Общий браузерный фолбэк для Юлы и Мешка (тот же прогретый воркер, без синхронизации кук Avito)."""
    return _fetch_urls_via_browser(
        urls_with_labels, headless=True, on_progress=on_progress,
        site=site, wait_selector=wait_selector, ok_markers=ok_markers,
    )


def unlock_avito_interactive(timeout_sec: int = 120) -> dict:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return {"ok": False, "error": "Playwright не установлен."}

    try:
        return _BROWSER_WORKER.submit("unlock", {"timeout_sec": timeout_sec}, timeout=timeout_sec + 25.0)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def reset_all_engines(clear_cookies: bool = False) -> dict:
    """Полный сброс живой TLS-сессии и перезапуск контекста браузера."""
    reset_http_session(clear_disk=clear_cookies)
    try:
        fetcher.reset_market_sessions()
    except Exception:
        pass
    if _BROWSER_WORKER._started:
        try:
            _BROWSER_WORKER.submit("reset", {"clear_profile_cookies": clear_cookies}, timeout=15.0)
        except Exception:
            pass
    if _MARKET_BROWSER._started:
        try:
            _MARKET_BROWSER.submit("reset", {}, timeout=10.0)
        except Exception:
            pass
    _clean_stale_profile_locks()
    return {"ok": True, "cookies_cleared": clear_cookies}


def _shutdown_browser_worker() -> None:
    for w in (_BROWSER_WORKER, _MARKET_BROWSER):
        if w._started:
            try:
                w.submit("reset", {}, timeout=4.0)
            except Exception:
                pass


atexit.register(_shutdown_browser_worker)


# ---------------------------------------------------------------------------
# Основной конвейер сканирования Avito
# ---------------------------------------------------------------------------
def scan_avito_pipeline(
    query: str = "",
    include_keywords: str = "",
    exclude_keywords: str = "",
    item_type: str = "both",
    region: str = "all",
    pages: int = 1,
    sort_avito: str = "date",
    min_price: int | None = None,
    max_price: int | None = None,
    only_delivery: bool = False,
    expand_cyrillic: bool | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
    folk: bool | None = None,
) -> dict:
    cfg = settings.load_settings()
    engine_mode = cfg.get("engine_mode", "auto")
    strict_junk = cfg.get("strict_junk_filter", True)
    blocked_sellers = cfg.get("blocked_sellers") or []
    use_cyr = cfg.get("expand_cyrillic_brands", False) if expand_cyrillic is None else bool(expand_cyrillic)
    pages = max(1, min(5, int(pages or cfg.get("max_pages", 2))))
    reg = normalize_region(region or cfg.get("region") or "all")
    item_type = (item_type or "both").lower()

    queries = _plan_queries(
        query, item_type=item_type, include_keywords=include_keywords, expand_cyrillic=use_cyr, folk=folk
    )
    urls_plan: list[tuple[str, str]] = []
    max_urls = 8 if len(queries) > 2 else 6
    for qi, q in enumerate(queries):
        # v4.0: основной запрос — глубже, «народные»/дополнительные — по одной странице
        per_q_pages = pages if len(queries) == 1 else (min(pages, 2) if qi == 0 else 1)
        for pg in range(1, per_q_pages + 1):
            u = _build_avito_search_url(
                reg, q, sort_avito=sort_avito, page=pg,
                min_price=min_price, max_price=max_price, only_delivery=only_delivery,
            )
            urls_plan.append((u, f"{q} (стр. {pg})"))
            if len(urls_plan) >= max_urls:
                break
        if len(urls_plan) >= max_urls:
            break

    raw_cards: list[dict] = []
    warnings: list[str] = []
    blocked = False
    engine_used = "chrome_tls"
    total_steps = len(urls_plan)
    remaining_for_browser: list[tuple[str, str]] = []

    if engine_mode == "browser":
        remaining_for_browser = list(urls_plan)
    else:
        http_sess = AvitoHttpSession()
        try:
            http_sess.warmup()
            for idx, (u, label) in enumerate(urls_plan):
                if idx and fetcher.out_of_time(15):
                    warnings.append(f"Avito: лимит времени скана — обработано {idx} из {total_steps} страниц")
                    break
                if on_progress:
                    on_progress(idx + 1, total_steps, f"Сканируем: {label}")
                try:
                    resp = http_sess.get(u)
                    if resp.status_code == 200:
                        parsed_page = _parse_search_html(resp.text, resp.url)
                        if not parsed_page and not is_genuine_empty_search_html(resp.text):
                            # Avito отдал пустую JS-оболочку без карточек — переключаемся на реальный браузер!
                            if engine_mode == "auto":
                                log.info("Пустой ответ без карточек на %s — добираем через браузер...", label)
                                remaining_for_browser = urls_plan[idx:]
                            else:
                                blocked = True
                                warnings.append("Avito потребовал JS-проверку браузера. Переключите движок на «Авто».")
                            break
                        raw_cards.extend(parsed_page)
                    else:
                        if engine_mode == "auto":
                            remaining_for_browser = urls_plan[idx:]
                        else:
                            warnings.append(f"Avito вернул HTTP {resp.status_code}")
                        break
                    if idx + 1 < total_steps:
                        fetcher.human_delay()
                except BlockedError as be:
                    if engine_mode == "auto":
                        log.info("Прямой TLS ограничен (%s) — передаём оставшиеся запросы в браузер...", be)
                        remaining_for_browser = urls_plan[idx:]
                    else:
                        blocked = True
                        warnings.append(f"{be}. Включите режим «Авто / Браузер» или нажмите «Капча / Куки».")
                    break
        finally:
            http_sess.close()

    if remaining_for_browser:
        html_pages, browser_label, b_warns = _fetch_urls_via_browser(
            remaining_for_browser, headless=True, on_progress=on_progress
        )
        engine_used = browser_label if not raw_cards else f"chrome_tls+{browser_label}"
        warnings.extend(b_warns)
        for h in html_pages:
            raw_cards.extend(_parse_search_html(h, AVITO_BASE))
        if not raw_cards and not html_pages and b_warns:
            blocked = True

    deduped: list[dict] = []
    seen_ids: set[str] = set()
    for c in raw_cards:
        key = c.get("external_id") or c.get("url") or ""
        if not key or key in seen_ids:
            continue
        seen_ids.add(key)
        deduped.append(c)

    def _enrich_and_filter(cards_in: list[dict]) -> tuple[list[dict], int]:
        return enrich_and_filter(
            cards_in,
            query=query,
            exclude_keywords=exclude_keywords,
            item_type=item_type,
            strict_junk=strict_junk,
            blocked_sellers=blocked_sellers,
        )

    clean_items, junk_filtered = _enrich_and_filter(deduped)

    # Балансировка Одежда + Обувь по одиночному бренду
    if (
        item_type == "both"
        and not blocked
        and clean_items
        and query.strip()
        and "," not in query
        and not _has_type_keyword(query)
    ):
        c_cnt = sum(1 for x in clean_items if x["category"] == "clothing")
        f_cnt = sum(1 for x in clean_items if x["category"] == "footwear")
        supp_q = f"{query.strip()} куртка" if c_cnt == 0 else (f"{query.strip()} кроссовки" if f_cnt == 0 else None)
        if supp_q and fetcher.out_of_time(35):
            supp_q = None  # v4.1: не тратим последние секунды скана на балансировочный запрос
        if supp_q:
            supp_url = _build_avito_search_url(
                reg, supp_q, sort_avito=sort_avito, page=1,
                min_price=min_price, max_price=max_price, only_delivery=only_delivery,
            )
            supp_cards: list[dict] = []
            if "browser" in engine_used:
                h_list, _, _ = _fetch_urls_via_browser([(supp_url, supp_q)], headless=True)
                for h in h_list:
                    supp_cards.extend(_parse_search_html(h, AVITO_BASE))
            else:
                s2 = AvitoHttpSession()
                try:
                    r2 = s2.get(supp_url)
                    if r2.status_code == 200:
                        supp_cards.extend(_parse_search_html(r2.text, r2.url))
                except Exception:
                    pass
                finally:
                    s2.close()
            new_supp = [c for c in supp_cards if (c.get("external_id") or c.get("url")) not in seen_ids]
            for c in new_supp:
                seen_ids.add(c.get("external_id") or c.get("url") or "")
            extra_clean, extra_junk = _enrich_and_filter(new_supp)
            deduped.extend(new_supp)
            clean_items.extend(extra_clean)
            junk_filtered += extra_junk

    clean_items, clones_collapsed = collapse_clones(clean_items)
    junk_filtered += clones_collapsed

    clothing_count = sum(1 for x in clean_items if x.get("category") == "clothing")
    footwear_count = sum(1 for x in clean_items if x.get("category") == "footwear")

    return {
        "items": clean_items,
        "source": "avito",
        "clones_collapsed": clones_collapsed,
        "raw_found": len(deduped),
        "junk_filtered": junk_filtered,
        "clothing_count": clothing_count,
        "footwear_count": footwear_count,
        "engine": engine_used,
        "blocked": blocked,
        "warnings": warnings,
        "urls_scanned": [u for u, _ in urls_plan],
    }


def search_avito(
    f: dict,
    pages: int | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> tuple[list[dict], list[str], dict]:
    res = scan_avito_pipeline(
        query=f.get("brands") or f.get("name") or "",
        include_keywords=f.get("include_keywords") or "",
        exclude_keywords=f.get("exclude_keywords") or "",
        item_type=f.get("item_type") or "both",
        region=f.get("region") or "",
        pages=pages or settings.load_settings().get("max_pages", 2),
        sort_avito="date",
        min_price=f.get("min_price"),
        max_price=f.get("max_price"),
        only_delivery=bool(f.get("only_delivery")),
        on_progress=on_progress,
    )
    return res["items"], res["warnings"], res


def fetch_avito_item(url: str) -> Optional[dict]:
    """Загружает карточку товара Avito целиком: все фото в высоком разрешении, полное описание, состояние и продавца."""
    sess = AvitoHttpSession()
    html = ""
    try:
        resp = sess.get(url)
        if resp.status_code == 200:
            html = resp.text
    except BlockedError:
        pages_html, _, _ = _fetch_urls_via_browser([(url, "карточка товара")], headless=True)
        if pages_html:
            html = pages_html[0]
    except Exception as e:  # noqa: BLE001
        log.info("Не удалось загрузить карточку %s: %s", url, e)
        return None
    finally:
        sess.close()

    if not html:
        return None

    soup = _make_soup(html)
    title_node = (
        soup.select_one('[data-marker="item-view/title-info"]')
        or soup.select_one("h1")
        or soup.select_one('span[itemprop="name"]')
    )
    title = _clean_text(title_node)
    if not title:
        return None

    price_node = (
        soup.select_one('meta[itemprop="price"]')
        or soup.select_one('span[data-marker="item-view/item-price"]')
        or soup.select_one('[itemprop="price"]')
    )
    price = _price_from_text(
        price_node.get("content") if price_node and price_node.get("content") else _clean_text(price_node)
    )

    desc_node = (
        soup.select_one('[data-marker="item-view/item-description"]')
        or soup.select_one('div[itemprop="description"]')
    )
    description = _clean_text(desc_node)

    params_node = soup.select_one('[data-marker="item-view/item-params"]')
    params = _clean_text(params_node)

    images: list[str] = []
    for sel in (
        '[data-marker="image-frame/image-wrapper"] img',
        '[data-marker*="image-preview"] img',
        'img[itemprop="image"]',
    ):
        for im in soup.select(sel):
            u = (im.get("src") or im.get("data-src") or "").strip()
            if u.startswith("//"):
                u = "https:" + u
            if u.startswith("http") and u not in images:
                images.append(u)

    for m in re.finditer(r'"1280x960"\s*:\s*"(https?:[^"]+)"', html):
        clean_u = m.group(1).replace("\\u002F", "/").replace("\\/", "/")
        if clean_u not in images:
            images.append(clean_u)

    images = images[:12]
    image_url = images[0] if images else ""

    loc_node = soup.select_one('[data-marker="item-view/item-address"]') or soup.select_one('[itemprop="address"]')
    location = _clean_text(loc_node)
    seller = _clean_text(soup.select_one('[data-marker="seller-info/name"]'))
    seller_rating = _clean_text(soup.select_one('[data-marker="seller-rating/score"]'))
    has_delivery = bool(soup.select_one('[data-marker*="delivery"]'))
    # v3.5: возраст аккаунта и число отзывов продавца — для светофора легитности
    seller_box = (
        soup.select_one('[data-marker="item-view/seller-info"]')
        or soup.select_one('[data-marker*="seller-info"]')
        or soup.select_one('[class*="seller-info"]')
    )
    meta = parse_seller_meta(seller_box.get_text(" ", strip=True) if seller_box else "")
    if not meta:
        meta = parse_seller_meta(soup.get_text(" ", strip=True)[:20000])
    # v4.0: ID/ссылка продавца (для «В бан» и траст-скора) + счётчики объявлений из блока продавца
    seller_url, seller_id = _seller_link(soup)
    meta.update(parse_profile_counters(seller_box.get_text(" ", strip=True) if seller_box else ""))

    item = {
        "source": "avito",
        "external_id": _extract_id_from_url(url) or url,
        "title": title,
        "description": description,
        "params": params,
        "price": price,
        "url": url.split("?")[0],
        "image_url": image_url,
        "images": images,
        "location": location,
        "seller": seller,
        "seller_rating": seller_rating,
        "has_delivery": has_delivery,
        "posted_at": "",
        "image_hash": "",
        "seller_url": seller_url,
        "seller_id": seller_id,
        "deep_fetched": 1,
        **meta,
    }
    return enrich_item(item)


_SELLER_HREF_RE = re.compile(r"/(?:user|brands)/([A-Za-z0-9_\-]{4,64})(?:/profile)?")


def _seller_link(soup) -> tuple[str, str]:
    for sel in ('a[data-marker="seller-link/link"]', '[data-marker="seller-info/name"] a', 'a[href*="/user/"]', 'a[href*="/brands/"]'):
        a = soup.select_one(sel)
        href = (a.get("href") or "") if a else ""
        m = _SELLER_HREF_RE.search(href)
        if m:
            url = href if href.startswith("http") else AVITO_BASE + href.split("?")[0]
            return url.split("?")[0], m.group(1)
    return "", ""


def fetch_avito_seller_profile(seller_url: str) -> dict:
    """
    v4.0 (ступень 2 траст-скора): открывает профиль продавца и считает активные объявления, сколько из них —
    «новая» одежда/обувь, есть ли бытовые категории (признак живого человека). Пустой dict, если не загрузилось.
    """
    if not seller_url:
        return {}
    sess = AvitoHttpSession()
    try:
        resp = sess.get(seller_url)
        if resp.status_code != 200:
            return {}
        html = resp.text
    except Exception as e:  # noqa: BLE001
        log.info("Профиль продавца не загрузился %s: %s", seller_url, e)
        return {}
    finally:
        sess.close()
    soup = _make_soup(html)
    titles = [_clean_text(n) for n in soup.select('[data-marker="item-title"], [itemprop="name"], h3')][:120]
    cls = classify_profile_titles(titles)
    out = parse_profile_counters(soup.get_text(" ", strip=True)[:30000])
    meta = parse_seller_meta(soup.get_text(" ", strip=True)[:20000])
    out.update({k: v for k, v in meta.items() if v not in (None, "", -1)})
    if cls["profile_ads"]:
        out.setdefault("seller_active_ads", cls["profile_ads"])
        out["seller_new_ads"] = cls["apparel_new_ads"]
        out["seller_household"] = cls["household_ads"]
    return out


def is_avito_url(url: str) -> bool:
    try:
        return "avito.ru" in urlparse(url).netloc.lower()
    except Exception:
        return False
