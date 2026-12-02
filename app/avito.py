"""
Парсер и сканер Avito (👕 Одежда + 👟 Обувь).

Улучшения:
  * Передача pmin/pmax прямо в поисковый URL Avito — вся выдача на странице сразу попадает в целевой бюджет!
  * Сбор полной галереи фотографий (все слайды из карточки + детальной страницы) для проверки бирок и швов.
  * Извлечение значка «Avito Доставка», имени и рейтинга продавца.
  * Опциональный добор русских написаний брендов («Стоун Айленд», «Нью Баланс», «Ральф Лорен»).
  * Колбэк живого прогресса по шагам для отображения статус-бара в UI.
  * Chrome TLS (curl_cffi + куки) -> авто-переключение на системный Microsoft Edge / Chrome (Playwright).
"""
import asyncio
from collections.abc import Callable
import json
import logging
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
    normalize_region,
)
from app.fetcher import AvitoHttpSession, BlockedError, is_blocked_html, save_cookies_dict
from app.matcher import (
    CLOTHING_KEYWORDS,
    FOOTWEAR_KEYWORDS,
    classify_item_type,
    detect_brand,
    detect_nuances,
    extract_size,
    is_junk_listing,
)

log = logging.getLogger("avito")

_BROWSER_LOCK = threading.Lock()
ITEM_HREF_RE = re.compile(r"_\d{7,}(?:[/?#]|$)")
HTTP_URL_RE = re.compile(r"https?://[^\s,\"'<>]+")

STEALTH_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
window.chrome = window.chrome || { runtime: {} };
Object.defineProperty(navigator, 'languages', { get: () => ['ru-RU', 'ru', 'en-US', 'en'] });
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
    if not text:
        return None
    m = re.search(r"(\d[\d\s\xa0\u2009\u202f]{0,12})\s*(?:₽|руб\.?|р\.)", text, re.IGNORECASE)
    if m:
        digits = re.sub(r"[^\d]", "", m.group(1))
        return int(digits) if digits else None
    m2 = re.match(r"^\s*(\d[\d\s\xa0\u2009\u202f]{0,9})(?:\.\d+)?\s*$", text)
    if m2:
        digits = re.sub(r"[^\d]", "", m2.group(1))
        return int(digits) if digits else None
    digits = re.sub(r"[^\d]", "", text)
    return int(digits) if digits and len(digits) <= 7 else None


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

    # 1) Все элементы слайдера li[data-marker^="slider-image/image-https://..."]
    for li in card.select('[data-marker^="slider-image/image-"]'):
        dm = li.get("data-marker") or ""
        idx = dm.find("http")
        if idx != -1:
            _add(dm[idx:])

    # 2) Теги img (берём максимальное разрешение из srcset либо src)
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

    if not results:
        results = _parse_embedded_json(html, base_url)

    return results


def _parse_embedded_json(html: str, base_url: str) -> list[dict]:
    found: list[dict] = []
    candidates: list[str] = []
    for m in re.finditer(r'window\.__initialData__\s*=\s*"([^"]+)"', html):
        try:
            candidates.append(unquote(m.group(1)))
        except Exception:
            pass
    for m in re.finditer(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', html, re.DOTALL):
        if "urlPath" in m.group(1):
            candidates.append(m.group(1))

    def _walk(obj):
        if isinstance(obj, dict):
            if obj.get("id") and obj.get("title") and obj.get("urlPath"):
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
                found.append({
                    "source": "avito",
                    "external_id": str(obj["id"]),
                    "title": str(obj.get("title") or "").strip(),
                    "description": str(obj.get("description") or "").strip(),
                    "params": "",
                    "price": int(price_val) if isinstance(price_val, (int, float)) else None,
                    "url": urljoin(base_url, str(obj["urlPath"])).split("?")[0],
                    "image_url": images[0] if images else "",
                    "images": images,
                    "location": str(geo.get("formattedAddress") or ""),
                    "seller": "",
                    "seller_rating": "",
                    "has_delivery": has_deliv,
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
    # Отсекаем 1-рублёвый мусор прямо на стороне поиска Avito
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
    ql = " " + q.lower().replace("ё", "е") + " "
    return any(k in ql for k in CLOTHING_KEYWORDS) or any(k in ql for k in FOOTWEAR_KEYWORDS)


def _plan_queries(
    raw_query: str,
    item_type: str,
    include_keywords: str = "",
    expand_cyrillic: bool = False,
) -> list[str]:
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

    # При включённой опции добираем русское написание бренда («Stone Island» -> «стоун айленд»)
    if expand_cyrillic and brands_or_parts:
        expanded: list[str] = []
        for b in brands_or_parts:
            expanded.append(b)
            cyr = BRAND_CYRILLIC_EQUIV.get(b.lower())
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

    return queries[:6]


def _launch_browser_context(pw, headless: bool, proxy: str | None = None):
    BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    args = [
        "--disable-blink-features=AutomationControlled",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if sys.platform.startswith("linux"):
        args.append("--no-sandbox")

    common_kwargs = dict(
        user_data_dir=str(BROWSER_PROFILE_DIR),
        headless=headless,
        args=args,
        locale="ru-RU",
        timezone_id="Europe/Moscow",
        user_agent=USER_AGENT,
        viewport={"width": 1366, "height": 820},
    )
    if proxy:
        common_kwargs["proxy"] = {"server": proxy}

    last_err = None
    for channel in ("msedge", "chrome", None):
        try:
            kw = dict(common_kwargs)
            if channel:
                kw["channel"] = channel
            ctx = pw.chromium.launch_persistent_context(**kw)
            ctx.add_init_script(STEALTH_INIT_SCRIPT)
            return ctx, (channel or "chromium")
        except Exception as e:  # noqa: BLE001
            last_err = e
            continue
    raise RuntimeError(
        f"Не удалось запустить браузер (Edge/Chrome/Chromium): {last_err}"
    )


def _export_context_cookies(ctx) -> int:
    try:
        cookies = ctx.cookies("https://www.avito.ru")
        cdict = {c["name"]: c["value"] for c in cookies if c.get("name") and c.get("value")}
        if cdict:
            save_cookies_dict(cdict, USER_AGENT)
        return len(cdict)
    except Exception:
        return 0


def _fetch_urls_via_browser(
    urls_with_labels: list[tuple[str, str]],
    headless: bool = True,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> tuple[list[str], str, list[str]]:
    if sys.platform == "win32":
        try:
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
        except Exception:
            pass

    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        return [], "none", ["Пакет playwright не установлен (запустите start.bat)."]

    cfg = settings.load_settings()
    proxies = cfg.get("proxies") or []
    proxy = proxies[0] if proxies else None

    html_pages: list[str] = []
    warnings: list[str] = []
    engine_used = "browser"
    total = len(urls_with_labels)

    with _BROWSER_LOCK:
        try:
            with sync_playwright() as pw:
                ctx, ch_name = _launch_browser_context(pw, headless=headless, proxy=proxy)
                engine_used = f"browser:{ch_name}"
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    for i, (target_url, label) in enumerate(urls_with_labels):
                        if on_progress:
                            on_progress(i + 1, total, f"[{ch_name}] {label}")
                        try:
                            page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
                            try:
                                page.wait_for_selector('[data-marker="item"], [class*="iva-item-root"]', timeout=6000)
                            except Exception:
                                page.wait_for_timeout(1400)
                            content = page.content()
                            if is_blocked_html(content):
                                warnings.append(
                                    "Avito запросил капчу. Нажмите «🔓 Капча / Куки», один раз пройдите проверку в браузере — куки сохранятся."
                                )
                                break
                            html_pages.append(content)
                            _export_context_cookies(ctx)
                            if i + 1 < total:
                                time.sleep(random.uniform(1.1, 2.2))
                        except Exception as e:  # noqa: BLE001
                            warnings.append(f"Таймаут загрузки страницы ({e}).")
                            break
                finally:
                    ctx.close()
        except Exception as e:  # noqa: BLE001
            warnings.append(str(e))

    return html_pages, engine_used, warnings


def unlock_avito_interactive(timeout_sec: int = 120) -> dict:
    if sys.platform == "win32":
        try:
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
        except Exception:
            pass

    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        return {"ok": False, "error": "Playwright не установлен."}

    cfg = settings.load_settings()
    proxies = cfg.get("proxies") or []
    proxy = proxies[0] if proxies else None

    with _BROWSER_LOCK:
        try:
            with sync_playwright() as pw:
                ctx, ch_name = _launch_browser_context(pw, headless=False, proxy=proxy)
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    page.goto(f"{AVITO_BASE}/all/{AVITO_CATEGORY_ALL}", wait_until="domcontentloaded", timeout=30000)
                    deadline = time.time() + timeout_sec
                    unlocked = False
                    while time.time() < deadline:
                        try:
                            html = page.content()
                            if not is_blocked_html(html) and (
                                'data-marker="item"' in html
                                or 'iva-item-root' in html
                                or 'data-marker="search-form' in html
                            ):
                                unlocked = True
                                break
                        except Exception:
                            pass
                        page.wait_for_timeout(1400)

                    saved = _export_context_cookies(ctx)
                    if unlocked:
                        return {
                            "ok": True,
                            "browser": ch_name,
                            "cookies_saved": saved,
                            "message": f"Доступ подтверждён ({ch_name}), сохранено кук: {saved}.",
                        }
                    return {
                        "ok": False,
                        "browser": ch_name,
                        "cookies_saved": saved,
                        "error": "Окно закрыто до загрузки Avito или истекло время ожидания.",
                    }
                finally:
                    try:
                        ctx.close()
                    except Exception:
                        pass
        except Exception as e:  # noqa: BLE001
            return {
                "ok": False,
                "error": f"Не удалось открыть окно браузера ({e}). Доступно при локальном запуске на ПК.",
            }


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
        query, item_type=item_type, include_keywords=include_keywords, expand_cyrillic=use_cyr
    )
    urls_plan: list[tuple[str, str]] = []
    for q in queries:
        per_q_pages = pages if len(queries) == 1 else min(pages, 2)
        for pg in range(1, per_q_pages + 1):
            u = _build_avito_search_url(
                reg, q, sort_avito=sort_avito, page=pg,
                min_price=min_price, max_price=max_price, only_delivery=only_delivery,
            )
            urls_plan.append((u, f"{q} (стр. {pg})"))
            if len(urls_plan) >= 6:
                break
        if len(urls_plan) >= 6:
            break

    raw_cards: list[dict] = []
    warnings: list[str] = []
    blocked = False
    engine_used = "chrome_tls"
    total_steps = len(urls_plan)

    need_browser = engine_mode == "browser"
    if not need_browser:
        http_sess = AvitoHttpSession()
        try:
            http_sess.warmup()
            for idx, (u, label) in enumerate(urls_plan):
                if on_progress:
                    on_progress(idx + 1, total_steps, f"Сканируем: {label}")
                try:
                    resp = http_sess.get(u, referer=AVITO_BASE + "/")
                    if resp.status_code == 200:
                        raw_cards.extend(_parse_search_html(resp.text, resp.url))
                    else:
                        warnings.append(f"Avito вернул HTTP {resp.status_code}")
                        break
                    if idx + 1 < total_steps:
                        fetcher.human_delay()
                except BlockedError as be:
                    if engine_mode == "auto":
                        log.info("Прямой TLS ограничен (%s) — переключаемся на браузер...", be)
                        need_browser = True
                    else:
                        blocked = True
                        warnings.append(f"{be}. Включите режим «Авто / Браузер» или добавьте прокси.")
                    break
        finally:
            http_sess.close()

    if need_browser and not raw_cards:
        html_pages, browser_label, b_warns = _fetch_urls_via_browser(
            urls_plan, headless=True, on_progress=on_progress
        )
        engine_used = browser_label
        warnings.extend(b_warns)
        for h in html_pages:
            raw_cards.extend(_parse_search_html(h, AVITO_BASE))
        if not html_pages and b_warns:
            blocked = True

    allow_kids = "детск" in (query or "").lower()
    deduped: list[dict] = []
    seen_ids: set[str] = set()
    for c in raw_cards:
        key = c.get("external_id") or c.get("url") or ""
        if not key or key in seen_ids:
            continue
        seen_ids.add(key)
        deduped.append(c)

    def _enrich_and_filter(cards_in: list[dict]) -> tuple[list[dict], int]:
        clean_out: list[dict] = []
        junk_cnt = 0
        for item in cards_in:
            title = item.get("title", "")
            desc = item.get("description", "")
            params = item.get("params", "")
            cat = classify_item_type(title, desc, params)
            brand = detect_brand(f"{title} {desc}")
            if cat == "other" and brand:
                cat = "clothing"
            item["category"] = cat
            item["brand"] = brand
            item["size"] = extract_size(title, desc, params)
            item["nuances"] = detect_nuances(title, desc)

            junk, _reason = is_junk_listing(
                item,
                extra_exclude=exclude_keywords,
                allow_kids=allow_kids,
                strict_clothing_footwear=strict_junk,
                blocked_sellers=blocked_sellers,
            )
            if junk:
                junk_cnt += 1
                continue

            if item_type == "clothing" and item["category"] != "clothing":
                junk_cnt += 1
                continue
            if item_type == "footwear" and item["category"] != "footwear":
                junk_cnt += 1
                continue
            if item_type == "both" and item["category"] not in ("clothing", "footwear"):
                junk_cnt += 1
                continue

            clean_out.append(item)
        return clean_out, junk_cnt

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
        if supp_q:
            supp_url = _build_avito_search_url(
                reg, supp_q, sort_avito=sort_avito, page=1,
                min_price=min_price, max_price=max_price, only_delivery=only_delivery,
            )
            supp_cards: list[dict] = []
            if engine_used.startswith("browser"):
                h_list, _, _ = _fetch_urls_via_browser([(supp_url, supp_q)], headless=True)
                for h in h_list:
                    supp_cards.extend(_parse_search_html(h, AVITO_BASE))
            else:
                s2 = AvitoHttpSession()
                try:
                    r2 = s2.get(supp_url, referer=AVITO_BASE + "/")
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

    clothing_count = sum(1 for x in clean_items if x.get("category") == "clothing")
    footwear_count = sum(1 for x in clean_items if x.get("category") == "footwear")

    return {
        "items": clean_items,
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
    """Загружает карточку товара Avito целиком: все фото в высоком разрешении, полное описание, параметры и продавца."""
    sess = AvitoHttpSession()
    html = ""
    try:
        resp = sess.get(url, referer=AVITO_BASE + "/")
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

    # Собираем все фото галереи (бирки, швы, артикул)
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

    # Также ищем полноразмерные фото в JSON-скриптах страницы (1280x960)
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

    cat = classify_item_type(title, description, params)
    brand = detect_brand(f"{title} {description} {params}")
    if cat == "other" and brand:
        cat = "clothing"

    return {
        "source": "avito",
        "external_id": _extract_id_from_url(url) or url,
        "title": title,
        "description": description,
        "params": params,
        "category": cat,
        "size": extract_size(title, description, params),
        "brand": brand,
        "nuances": detect_nuances(title, description),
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
    }


def is_avito_url(url: str) -> bool:
    try:
        return "avito.ru" in urlparse(url).netloc.lower()
    except Exception:
        return False
