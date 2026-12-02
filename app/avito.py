"""
Парсер и сканер Avito (Одежда + Обувь).

Особенности:
  * Корректные URL категории Avito (`odezhda_obuv_aksessuary`) и регионов (`all`, `moskva`, ...).
  * Раздельный обход брендов/запросов (без склейки через запятую, ломающей поиск Avito).
  * Двухуровневый движок: быстрый Chrome TLS (curl_cffi + куки) -> автоматический фолбэк
    на установленный в системе браузер Microsoft Edge / Google Chrome / Chromium (Playwright)
    с сохранением профиля и кук при HTTP 429 / 439 / капче.
  * Строгий отсев мусора (реплики, байеры, размерные ряды, коробки/пакеты/патчи, услуги)
    и классификация каждого объявления на 👕 Одежду и 👟 Обувь.
"""
import asyncio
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
    extract_size,
    is_junk_listing,
)

log = logging.getLogger("avito")

_BROWSER_LOCK = threading.Lock()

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
    # Сначала ищем первую сумму перед знаком валюты (чтобы не склеить новую и старую перечёркнутую цену)
    m = re.search(r"(\d[\d\s\xa0\u2009\u202f]{0,12})\s*(?:₽|руб\.?|р\.)", text, re.IGNORECASE)
    if m:
        digits = re.sub(r"[^\d]", "", m.group(1))
        return int(digits) if digits else None
    # Если это число из meta content="4500"
    m2 = re.match(r"^\s*(\d+)(?:\.\d+)?\s*$", text)
    if m2:
        return int(m2.group(1))
    digits = re.sub(r"[^\d]", "", text)
    return int(digits) if digits and len(digits) <= 7 else None


def _clean_text(node) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip() if node else ""


def _extract_card_image(card) -> str:
    # 1) Слайдер фото Avito: li[data-marker^="slider-image/image-https://..."]
    slider_li = card.select_one('[data-marker^="slider-image/image-"]')
    if slider_li:
        dm = slider_li.get("data-marker") or ""
        idx = dm.find("http")
        if idx != -1:
            return dm[idx:].strip()

    # 2) Обычные теги img (srcset -> самое крупное, иначе src)
    for img in card.select("img"):
        srcset = (img.get("srcset") or "").strip()
        if srcset:
            parts = [p.strip().split(" ")[0] for p in srcset.split(",") if p.strip()]
            for candidate in reversed(parts):
                if candidate.startswith("http") or candidate.startswith("//"):
                    return ("https:" + candidate) if candidate.startswith("//") else candidate
        for attr in ("src", "data-src"):
            val = (img.get(attr) or "").strip()
            if not val or val.startswith("data:") or val.endswith(".svg"):
                continue
            if val.startswith("//"):
                return "https:" + val
            if val.startswith("http"):
                return val
    return ""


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

            link = (
                card.select_one('a[data-marker="item-title"]')
                or card.select_one('a[itemprop="url"]')
                or card.select_one('a[href*="_"]')
            )
            if not link:
                continue
            href = (link.get("href") or "").strip()
            if not href:
                continue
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

            image_url = _extract_card_image(card)

            loc_node = (
                card.select_one('[data-marker="item-address"]')
                or card.select_one('[class*="geo-root"]')
            )
            location = _clean_text(loc_node)

            date_node = card.select_one('[data-marker="item-date"]')
            posted_at = _clean_text(date_node)

            seller_node = card.select_one('[class*="iva-item-sellerInfo"]')
            seller = _clean_text(seller_node)

            results.append({
                "source": "avito",
                "external_id": str(ext_id),
                "title": title,
                "description": desc,
                "params": params,
                "price": price,
                "url": url,
                "image_url": image_url,
                "location": location,
                "seller": seller,
                "posted_at": posted_at,
                "image_hash": "",
            })
        except Exception as e:  # noqa: BLE001
            log.debug("Пропуск карточки при разборе: %s", e)
            continue

    if not results:
        results = _parse_embedded_json(html, base_url)

    return results


def _parse_embedded_json(html: str, base_url: str) -> list[dict]:
    """Резервный парсер JSON-состояния (__initialData__), если Avito отдал SPA-разметку."""
    found: list[dict] = []
    # Ищем блоки URL-encoded или обычного JSON с urlPath и priceDetailed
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
                img_url = ""
                imgs = obj.get("images")
                if isinstance(imgs, list) and imgs and isinstance(imgs[0], dict):
                    # берём самое большое разрешение из словаря картинок
                    vals = [v for v in imgs[0].values() if isinstance(v, str) and v.startswith("http")]
                    if vals:
                        img_url = vals[-1]
                geo = obj.get("geo") if isinstance(obj.get("geo"), dict) else {}
                found.append({
                    "source": "avito",
                    "external_id": str(obj["id"]),
                    "title": str(obj.get("title") or "").strip(),
                    "description": str(obj.get("description") or "").strip(),
                    "params": "",
                    "price": int(price_val) if isinstance(price_val, (int, float)) else None,
                    "url": urljoin(base_url, str(obj["urlPath"])).split("?")[0],
                    "image_url": img_url,
                    "location": str(geo.get("formattedAddress") or ""),
                    "seller": "",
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
            data = json.loads(raw)
            _walk(data)
        except Exception:
            continue

    return found


def _build_avito_search_url(region: str, query: str, sort_avito: str = "date", page: int = 1) -> str:
    reg = normalize_region(region)
    base = f"{AVITO_BASE}/{reg}/{AVITO_CATEGORY_ALL}"
    params: list[str] = []
    if reg != "all":
        params.append("cd=1")
    if query.strip():
        params.append(f"q={quote(query.strip())}")
    if sort_avito == "date":
        params.append("s=104")
    elif sort_avito == "price_asc":
        params.append("s=1")
    if page > 1:
        params.append(f"p={page}")
    return f"{base}?{'&'.join(params)}" if params else base


def _has_type_keyword(q: str) -> bool:
    ql = " " + q.lower().replace("ё", "е") + " "
    return any(k in ql for k in CLOTHING_KEYWORDS) or any(k in ql for k in FOOTWEAR_KEYWORDS)


def _plan_queries(raw_query: str, item_type: str, include_keywords: str = "") -> list[str]:
    """
    Формирует список отдельных поисковых запросов к Avito:
      * Разбивает бренды по запятой (чтобы Avito не искал два бренда одновременно в одном лоте!).
      * Если запрос пустой — подставляет сбалансированный набор реальных запросов на одежду и обувь.
    """
    brands_or_parts = [p.strip() for p in (raw_query or "").split(",") if p.strip()]
    inc_parts = [k.strip() for k in (include_keywords or "").split(",") if k.strip()]

    if not brands_or_parts and not inc_parts:
        if item_type == "clothing":
            return list(DEFAULT_CLOTHING_QUERIES[:3])
        if item_type == "footwear":
            return list(DEFAULT_FOOTWEAR_QUERIES[:3])
        # both: и одежда, и обувь пополам!
        return [
            DEFAULT_CLOTHING_QUERIES[0],
            DEFAULT_FOOTWEAR_QUERIES[0],
            DEFAULT_CLOTHING_QUERIES[1],
            DEFAULT_FOOTWEAR_QUERIES[1],
        ]

    queries: list[str] = []
    if brands_or_parts and inc_parts:
        # Комбинируем каждый бренд с первым/каждым ключом по отдельности (до 6 запросов макс.)
        for b in brands_or_parts[:4]:
            for kw in inc_parts[:2]:
                queries.append(f"{b} {kw}".strip())
    elif brands_or_parts:
        for b in brands_or_parts[:5]:
            if item_type == "footwear" and not _has_type_keyword(b):
                queries.append(f"{b} кроссовки")
            else:
                queries.append(b)
    else:
        queries.extend(inc_parts[:4])

    return queries


def _launch_browser_context(pw, headless: bool, proxy: str | None = None):
    """
    Запускает браузер с постоянным профилем data/avito_profile.
    На Windows сначала использует уже установленный системный Microsoft Edge или Google Chrome
    (не требует скачивания 300 МБ Chromium!).
    """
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
        f"Не удалось запустить браузер (Edge/Chrome/Chromium): {last_err}. "
        "Убедитесь, что установлен Microsoft Edge / Google Chrome, или выполните: playwright install chromium"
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


def _fetch_urls_via_browser(urls: list[str], headless: bool = True) -> tuple[list[str], str, list[str]]:
    """
    Обходит список URL через реальный браузер (Edge / Chrome / Chromium).
    Возвращает (html_pages, engine_label, warnings).
    """
    if sys.platform == "win32":
        try:
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
        except Exception:
            pass

    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        return [], "none", ["Пакет playwright не установлен (запустите start.bat для автоустановки)."]

    cfg = settings.load_settings()
    proxies = cfg.get("proxies") or []
    proxy = proxies[0] if proxies else None

    html_pages: list[str] = []
    warnings: list[str] = []
    engine_used = "browser"

    with _BROWSER_LOCK:
        try:
            with sync_playwright() as pw:
                ctx, ch_name = _launch_browser_context(pw, headless=headless, proxy=proxy)
                engine_used = f"browser:{ch_name}"
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    for i, target_url in enumerate(urls):
                        try:
                            page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
                            # ждём появления карточек или блока капчи
                            try:
                                page.wait_for_selector('[data-marker="item"], [class*="iva-item-root"]', timeout=6000)
                            except Exception:
                                page.wait_for_timeout(1500)
                            content = page.content()
                            if is_blocked_html(content):
                                warnings.append(
                                    "Avito запросил капчу для вашего IP. Нажмите кнопку "
                                    "«🔓 Разблокировать Avito в браузере», пройдите капчу один раз — куки сохранятся автоматически."
                                )
                                break
                            html_pages.append(content)
                            _export_context_cookies(ctx)
                            if i + 1 < len(urls):
                                time.sleep(random.uniform(1.2, 2.4))
                        except Exception as e:  # noqa: BLE001
                            warnings.append(f"Таймаут загрузки страницы в браузере ({e}).")
                            break
                finally:
                    ctx.close()
        except Exception as e:  # noqa: BLE001
            warnings.append(str(e))

    return html_pages, engine_used, warnings


def unlock_avito_interactive(timeout_sec: int = 120) -> dict:
    """
    Открывает видимое окно Edge / Chrome на avito.ru, ждёт прохождения капчи пользователем
    (или автоматической загрузки главной), сохраняет куки и закрывает окно.
    """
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
                        page.wait_for_timeout(1500)

                    saved = _export_context_cookies(ctx)
                    if unlocked:
                        return {
                            "ok": True,
                            "browser": ch_name,
                            "cookies_saved": saved,
                            "message": f"Доступ к Avito подтверждён ({ch_name}), сохранено кук: {saved}. Теперь можно запускать скан!",
                        }
                    return {
                        "ok": False,
                        "browser": ch_name,
                        "cookies_saved": saved,
                        "error": "Окно закрыто или время ожидания капчи истекло.",
                    }
                finally:
                    try:
                        ctx.close()
                    except Exception:
                        pass
        except Exception as e:  # noqa: BLE001
            return {
                "ok": False,
                "error": f"Не удалось открыть окно браузера ({e}). Функция работает при локальном запуске на ПК.",
            }


def scan_avito_pipeline(
    query: str = "",
    include_keywords: str = "",
    exclude_keywords: str = "",
    item_type: str = "both",
    region: str = "all",
    pages: int = 1,
    sort_avito: str = "date",
) -> dict:
    """
    Полноценный конвейер сканирования Avito:
      1. Строит корректные поисковые URL (одежда + обувь или выбранный тип).
      2. Забирает страницы через Chrome TLS, а при HTTP 429/439/капче — автоматически
         переключается на реальный браузер (Edge/Chrome).
      3. Разбирает объявления, определяет бренд, размер и тип (👕 Одежда / 👟 Обувь).
      4. Жёстко отсеивает мусор, фейки, пустые коробки и размерные ряды.
    """
    cfg = settings.load_settings()
    engine_mode = cfg.get("engine_mode", "auto")
    strict_junk = cfg.get("strict_junk_filter", True)
    pages = max(1, min(5, int(pages or cfg.get("max_pages", 2))))
    reg = normalize_region(region or cfg.get("region") or "all")
    item_type = (item_type or "both").lower()

    queries = _plan_queries(query, item_type=item_type, include_keywords=include_keywords)
    urls: list[str] = []
    for q in queries:
        # Если запросов несколько, берём по 1..pages страниц разумно (не более 6 страниц суммарно за раз)
        per_q_pages = pages if len(queries) == 1 else min(pages, 2)
        for pg in range(1, per_q_pages + 1):
            urls.append(_build_avito_search_url(reg, q, sort_avito=sort_avito, page=pg))
            if len(urls) >= 6:
                break
        if len(urls) >= 6:
            break

    raw_cards: list[dict] = []
    warnings: list[str] = []
    blocked = False
    engine_used = "chrome_tls"

    # Этап 1: быстрый Chrome TLS (если не выбран принудительно browser)
    need_browser = engine_mode == "browser"
    if not need_browser:
        http_sess = AvitoHttpSession()
        try:
            http_sess.warmup()
            for idx, u in enumerate(urls):
                try:
                    resp = http_sess.get(u, referer=AVITO_BASE + "/")
                    if resp.status_code == 200:
                        cards = _parse_search_html(resp.text, resp.url)
                        raw_cards.extend(cards)
                    else:
                        warnings.append(f"Avito вернул HTTP {resp.status_code}")
                        break
                    if idx + 1 < len(urls):
                        fetcher.human_delay()
                except BlockedError as be:
                    if engine_mode == "auto":
                        log.info("Прямой запрос ограничен (%s) — переключаемся на браузер...", be)
                        need_browser = True
                    else:
                        blocked = True
                        warnings.append(
                            f"{be}. Включите режим «Авто / Браузер» в настройках или добавьте прокси."
                        )
                    break
        finally:
            http_sess.close()

    # Этап 2: автоматический фолбэк на локальный браузер Edge / Chrome
    if need_browser and not raw_cards:
        html_pages, browser_label, b_warns = _fetch_urls_via_browser(urls, headless=True)
        engine_used = browser_label
        warnings.extend(b_warns)
        for h in html_pages:
            raw_cards.extend(_parse_search_html(h, AVITO_BASE))
        if not html_pages and b_warns:
            blocked = True

    # Если при режиме "both" по одному бренду нашлась только обувь (0 одежды) или наоборот — добираем 1 страницу второго типа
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
            cat = classify_item_type(item.get("title", ""), item.get("description", ""), item.get("params", ""))
            brand = detect_brand(f"{item.get('title', '')} {item.get('description', '')}")
            # Если категория не распознана, но бренд известный и нет стоп-слов аксессуаров — относим к одежде по умолчанию
            if cat == "other" and brand:
                cat = "clothing"
            item["category"] = cat
            item["brand"] = brand
            item["size"] = extract_size(item.get("title", ""), item.get("description", ""), item.get("params", ""))

            junk, _reason = is_junk_listing(
                item,
                extra_exclude=exclude_keywords,
                allow_kids=allow_kids,
                strict_clothing_footwear=strict_junk,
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

    # Добор второй категории, если пользователь ввёл один бренд (напр. "Nike") с режимом "Одежда и обувь",
    # а на первой странице оказалась только обувь или только одежда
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
        supp_q = None
        if c_cnt == 0:
            supp_q = f"{query.strip()} куртка"
        elif f_cnt == 0:
            supp_q = f"{query.strip()} кроссовки"
        if supp_q:
            supp_url = _build_avito_search_url(reg, supp_q, sort_avito=sort_avito, page=1)
            supp_cards: list[dict] = []
            if engine_used.startswith("browser"):
                h_list, _, _ = _fetch_urls_via_browser([supp_url], headless=True)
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
        "urls_scanned": urls,
    }


def search_avito(f: dict, pages: int | None = None) -> tuple[list[dict], list[str], dict]:
    """Обёртка для запуска скана по сохранённому фильтру `f`."""
    res = scan_avito_pipeline(
        query=f.get("brands") or f.get("name") or "",
        include_keywords=f.get("include_keywords") or "",
        exclude_keywords=f.get("exclude_keywords") or "",
        item_type=f.get("item_type") or "both",
        region=f.get("region") or "",
        pages=pages or settings.load_settings().get("max_pages", 2),
        sort_avito="date",
    )
    return res["items"], res["warnings"], res


def fetch_avito_item(url: str) -> Optional[dict]:
    """Парсит одно конкретное объявление Avito по прямой ссылке (для вкладки Импорт)."""
    sess = AvitoHttpSession()
    html = ""
    try:
        resp = sess.get(url, referer=AVITO_BASE + "/")
        if resp.status_code == 200:
            html = resp.text
    except BlockedError:
        pages_html, _, _ = _fetch_urls_via_browser([url], headless=True)
        if pages_html:
            html = pages_html[0]
    except Exception as e:  # noqa: BLE001
        log.info("Не удалось загрузить %s: %s", url, e)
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
        soup.select_one('span[data-marker="item-view/item-price"]')
        or soup.select_one('meta[itemprop="price"]')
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

    img = (
        soup.select_one('[data-marker="image-frame/image-wrapper"] img')
        or soup.select_one('img[itemprop="image"]')
        or soup.select_one("img")
    )
    image_url = ""
    if img:
        image_url = img.get("src") or img.get("data-src") or ""
        if image_url.startswith("//"):
            image_url = "https:" + image_url

    loc_node = soup.select_one('[data-marker="item-view/item-address"]') or soup.select_one('[itemprop="address"]')
    location = _clean_text(loc_node)
    seller = _clean_text(soup.select_one('[data-marker="seller-info/name"]'))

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
        "price": price,
        "url": url.split("?")[0],
        "image_url": image_url,
        "location": location,
        "seller": seller,
        "posted_at": "",
        "image_hash": "",
    }


def is_avito_url(url: str) -> bool:
    try:
        return "avito.ru" in urlparse(url).netloc.lower()
    except Exception:
        return False
