"""
Сканер Юлы (youla.ru): одежда и обувь.

* Поиск: https://youla.ru/{город}?q=<запрос>&attributes[sort_field]=date_published
  &attributes[price][from]=<КОПЕЙКИ>&attributes[price][to]=<КОПЕЙКИ>  (цены в фильтре — в копейках!)
* Пустой запрос: листинг категорий /{город}/muzhskaya-odezhda, /zhenskaya-odezhda, .../obuv.
* Карточка: https://youla.ru/{город}/{категория}/{подкатегория}/{slug}-{24 hex id}
  — категория из ссылки отсекает электронику/авто/детское ещё до парсинга текста.
* Фото CDN: cdn*.youla.io/files/images/160_160_out/<hash>.jpg -> поднимаем до 720_720_out.
* Движок: быстрый Chrome-TLS HTTP -> при пустой JS-оболочке добор через тот же браузерный воркер.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Optional
from urllib.parse import quote, urljoin, urlparse

from app import fetcher, settings
from app.common import (
    all_prices_in_text,
    clean_text,
    collapse_clones,
    dedup_by_id,
    enrich_and_filter,
    enrich_item,
    jsonld_images,
    jsonld_offer_price,
    jsonld_products,
    make_soup,
    parse_seller_meta,
    price_from_text,
)
from app.config import YOULA_BASE, normalize_region
from app.fetcher import BlockedError

log = logging.getLogger("youla")

SITE = "youla"

# slug региона Avito -> slug города Юлы
YOULA_REGIONS = {
    "all": "all",
    "moskva": "moskva",
    "sankt-peterburg": "sankt-peterburg",
    "ekaterinburg": "ekaterinburg",
    "novosibirsk": "novosibirsk",
    "kazan": "kazan",
    "krasnodar": "krasnodar",
    "nizhniy_novgorod": "nizhniy-novgorod",
    "samara": "samara",
    "rostov-na-donu": "rostov-na-donu",
    "chelyabinsk": "chelyabinsk",
    "ufa": "ufa",
    "perm": "perm",
    "voronezh": "voronezh",
    "krasnoyarsk": "krasnoyarsk",
    "volgograd": "volgograd",
    "omsk": "omsk",
    "tyumen": "tyumen",
}
CITY_LABELS = {
    "moskva": "Москва", "sankt-peterburg": "Санкт-Петербург", "ekaterinburg": "Екатеринбург",
    "novosibirsk": "Новосибирск", "kazan": "Казань", "krasnodar": "Краснодар",
    "nizhniy-novgorod": "Нижний Новгород", "samara": "Самара", "rostov-na-donu": "Ростов-на-Дону",
    "chelyabinsk": "Челябинск", "ufa": "Уфа", "perm": "Пермь", "voronezh": "Воронеж",
    "krasnoyarsk": "Красноярск", "volgograd": "Волгоград", "omsk": "Омск", "tyumen": "Тюмень",
}

WARDROBE_CATS = {"muzhskaya-odezhda", "zhenskaya-odezhda"}
NON_WARDROBE_SUBCATS = {
    "aksessuary", "sumki", "sumki-ryukzaki", "chasy", "ukrasheniya", "kosmetika", "parfyumeriya",
    "bizhuteriya", "ochki", "golovnye-ubory", "remni", "koshelki", "nizhnee-bele",
}
FOOTWEAR_SUBCATS = {"obuv", "muzhskaya-obuv", "zhenskaya-obuv", "krossovki", "botinki", "kedy"}

ITEM_PATH_RE = re.compile(
    r"^/(?P<city>[a-z0-9\-]+)/(?P<cat>[a-z0-9\-]+)/(?:(?P<sub>[a-z0-9\-]+)/)?(?P<slug>[^/?#]*?)-?(?P<id>[0-9a-f]{24})/?(?:[?#].*)?$"
)
YOULA_IMG_RE = re.compile(r"https?://cdn\d*\.youla\.io/files/images/[^\"'\s<>()]+?\.(?:jpe?g|png|webp)", re.IGNORECASE)
_IMG_SIZE_RE = re.compile(r"/files/images/\d{2,4}_\d{2,4}(?:_out)?/")

OK_MARKERS = ("youla.io/files/images", "data-test-component", "productcard", "__youla_state__")
EMPTY_MARKERS = ("ничего не найдено", "по вашему запросу ничего", "ничего не нашлось", "нет объявлений")
BROWSER_WAIT_SELECTOR = 'a[href*="-"][href*="/muzhskaya-odezhda/"], a[href*="/zhenskaya-odezhda/"], [data-test-component]'


def upgrade_image(url: str) -> str:
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    return _IMG_SIZE_RE.sub("/files/images/720_720_out/", url)


def youla_region(region: str | None) -> str:
    return YOULA_REGIONS.get(normalize_region(region or "all"), "all")


def build_search_url(
    region: str,
    query: str,
    page: int = 1,
    min_price: int | None = None,
    max_price: int | None = None,
    category_path: str = "",
) -> str:
    reg = youla_region(region)
    base = f"{YOULA_BASE}/{reg}" + (f"/{category_path.strip('/')}" if category_path and not query.strip() else "")
    params: list[str] = []
    if query.strip():
        params.append(f"q={quote(query.strip())}")
    params.append("attributes%5Bsort_field%5D=date_published")
    eff_min = max(300, int(min_price)) if min_price else 300
    params.append(f"attributes%5Bprice%5D%5Bfrom%5D={eff_min * 100}")  # Юла принимает копейки!
    if max_price and int(max_price) > 0:
        params.append(f"attributes%5Bprice%5D%5Bto%5D={int(max_price) * 100}")
    if page > 1:
        params.append(f"page={page}")
    return f"{base}?{'&'.join(params)}"


def category_paths_for(item_type: str) -> list[str]:
    if item_type == "footwear":
        return ["muzhskaya-odezhda/obuv", "zhenskaya-odezhda/obuv"]
    if item_type == "clothing":
        return ["muzhskaya-odezhda", "zhenskaya-odezhda"]
    return ["muzhskaya-odezhda", "muzhskaya-odezhda/obuv"]


def is_youla_url(url: str) -> bool:
    try:
        return "youla.ru" in urlparse(url).netloc.lower()
    except Exception:
        return False


def parse_item_path(url: str) -> Optional[dict]:
    try:
        path = urlparse(urljoin(YOULA_BASE, url)).path
    except Exception:
        return None
    m = ITEM_PATH_RE.match(path)
    if not m:
        return None
    return m.groupdict()


def _category_hint(cat: str, sub: str | None) -> Optional[str]:
    if cat not in WARDROBE_CATS:
        return None
    if sub in FOOTWEAR_SUBCATS:
        return "footwear"
    return None


def _card_container(a):
    """Поднимаемся от ссылки к карточке: узел, где есть цена и нет ссылок на ДРУГИЕ товары."""
    my = parse_item_path(a.get("href") or "")
    my_id = my["id"] if my else ""
    node = a
    best = a
    for _ in range(7):
        parent = node.parent
        if parent is None or getattr(parent, "name", None) in (None, "[document]", "body", "html"):
            break
        other_ids = set()
        for link in parent.select("a[href]"):
            p = parse_item_path(link.get("href") or "")
            if p and p["id"] != my_id:
                other_ids.add(p["id"])
                if len(other_ids) > 0:
                    break
        if other_ids:
            break
        best = parent
        node = parent
        if "₽" in parent.get_text(" ", strip=True) and parent.select_one("img"):
            break
    return best


def _images_from_node(node) -> list[str]:
    urls: list[str] = []
    for img in node.select("img, source"):
        cands = []
        srcset = img.get("srcset") or img.get("data-srcset") or ""
        if srcset:
            cands.extend(re.findall(r"(https?://\S+|//\S+)", srcset))
        for attr in ("src", "data-src", "data-original"):
            if img.get(attr):
                cands.append(img.get(attr))
        for c in cands:
            c = c.strip().rstrip(",")
            if "youla.io" not in c and not c.startswith("http"):
                continue
            if c.endswith(".svg") or c.startswith("data:"):
                continue
            u = upgrade_image(c)
            if u not in urls:
                urls.append(u)
    return urls[:8]


def _parse_state_json(html: str) -> dict[str, dict]:
    """Достаёт товары из встроенного состояния страницы (window.__YOULA_STATE__ / __NEXT_DATA__)."""
    out: dict[str, dict] = {}
    blobs: list[str] = []
    for pat in (
        r"window\.__YOULA_STATE__\s*=\s*(\{.*?\});\s*(?:window\.|</script>)",
        r'<script[^>]+id="__NEXT_DATA__"[^>]*>(\{.*?\})</script>',
    ):
        for m in re.finditer(pat, html or "", re.DOTALL):
            blobs.append(m.group(1))

    def _walk(obj):
        if isinstance(obj, dict):
            pid = str(obj.get("id") or obj.get("idString") or "")
            if re.fullmatch(r"[0-9a-f]{24}", pid) and (obj.get("name") or obj.get("title")) and "price" in obj:
                url = str(obj.get("url") or obj.get("link") or obj.get("linkUrl") or "")
                raw_price = obj.get("price")
                price = None
                if isinstance(raw_price, (int, float)) and raw_price > 0:
                    # В API/состоянии Юлы цена хранится в копейках
                    price = int(round(raw_price / 100)) if raw_price >= 10000 else int(raw_price)
                elif isinstance(raw_price, dict):
                    v = raw_price.get("realPrice") or raw_price.get("price") or raw_price.get("value")
                    if isinstance(v, (int, float)):
                        price = int(round(v / 100)) if v >= 10000 else int(v)
                    elif v:
                        price = price_from_text(str(v))
                elif raw_price:
                    price = price_from_text(str(raw_price))
                imgs = []
                for im in obj.get("images") or []:
                    u = im.get("url") if isinstance(im, dict) else im
                    if isinstance(u, str) and u:
                        imgs.append(upgrade_image(u))
                loc = obj.get("location") or {}
                owner = obj.get("owner") or {}
                out[pid] = {
                    "external_id": pid,
                    "title": str(obj.get("name") or obj.get("title") or ""),
                    "description": str(obj.get("description") or ""),
                    "price": price,
                    "url": urljoin(YOULA_BASE, url) if url else "",
                    "images": imgs[:8],
                    "location": str(loc.get("description") or loc.get("city") or "") if isinstance(loc, dict) else "",
                    "seller": str(owner.get("name") or "") if isinstance(owner, dict) else "",
                    "seller_rating": str(owner.get("rating_mark") or owner.get("rating") or "") if isinstance(owner, dict) else "",
                    "has_delivery": bool(obj.get("delivery_available") or obj.get("isDeliveryAvailable") or obj.get("delivery")),
                }
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    _walk(v)
        elif isinstance(obj, list):
            for v in obj:
                _walk(v)

    for raw in blobs:
        try:
            _walk(json.loads(raw))
        except Exception:
            continue
    return out


def parse_search_html(html: str, base_url: str = YOULA_BASE) -> list[dict]:
    soup = make_soup(html)
    by_id: dict[str, dict] = {}
    order: list[str] = []

    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        info = parse_item_path(href)
        if not info:
            continue
        pid = info["id"]
        if info["cat"] not in WARDROBE_CATS:
            continue  # электроника, авто, детское и т.п.
        if (info.get("sub") or "") in NON_WARDROBE_SUBCATS:
            continue
        if pid in by_id:
            cur = by_id[pid]
            if not cur["title"]:
                cur["title"] = (a.get("title") or "").strip() or clean_text(a)
            continue

        card = _card_container(a)
        card_text = clean_text(card)
        title = (a.get("title") or a.get("aria-label") or "").strip()
        if not title:
            name_node = card.select_one('[data-test-block="ProductName"], [data-test-component="ProductName"], span[class*="name"], div[class*="title"]')
            title = clean_text(name_node)
        if not title:
            img = card.select_one("img[alt]")
            title = (img.get("alt") or "").strip() if img else ""
        if not title:
            title = re.sub(r"\d[\d\s\u00a0\u205f]*₽.*$", "", clean_text(a)).strip()

        prices = all_prices_in_text(card_text)
        price = prices[0] if prices else None
        old_price = prices[1] if len(prices) > 1 and prices[1] > (price or 0) else None
        images = _images_from_node(card)
        city_slug = info["city"]
        url = urljoin(YOULA_BASE, href).split("?")[0].split("#")[0]
        low = card_text.lower()
        by_id[pid] = {
            "source": SITE,
            "external_id": pid,
            "title": title,
            "description": "",
            "params": "",
            "price": price,
            "orig_price": old_price,
            "url": url,
            "image_url": images[0] if images else "",
            "images": images,
            "location": CITY_LABELS.get(city_slug, city_slug.replace("-", " ").title() if city_slug != "all" else ""),
            "seller": "",
            "seller_rating": "",
            "has_delivery": "доставк" in low,
            "posted_at": "",
            "image_hash": "",
            "deal_type": "fixed",
            "bids": 0,
            "category_hint": _category_hint(info["cat"], info.get("sub")),
        }
        order.append(pid)

    # Дополняем данными из встроенного JSON (цена, фото, продавец, город)
    state = _parse_state_json(html)
    for pid, js in state.items():
        if pid in by_id:
            cur = by_id[pid]
            for k in ("title", "description", "location", "seller", "seller_rating"):
                if not cur.get(k) and js.get(k):
                    cur[k] = js[k]
            if not cur.get("price") and js.get("price"):
                cur["price"] = js["price"]
            if len(js.get("images") or []) > len(cur.get("images") or []):
                cur["images"] = js["images"]
                cur["image_url"] = js["images"][0]
            cur["has_delivery"] = cur["has_delivery"] or js.get("has_delivery", False)
        elif js.get("url"):
            info = parse_item_path(js["url"])
            if not info or info["cat"] not in WARDROBE_CATS:
                continue
            by_id[pid] = {
                "source": SITE,
                "params": "",
                "posted_at": "",
                "image_hash": "",
                "deal_type": "fixed",
                "bids": 0,
                "image_url": (js.get("images") or [""])[0],
                "category_hint": _category_hint(info["cat"], info.get("sub")),
                **js,
            }
            order.append(pid)

    return [by_id[i] for i in order if by_id[i].get("title")]


def _fetch_pages(
    urls_plan: list[tuple[str, str]],
    engine_mode: str,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> tuple[list[dict], list[str], bool, str]:
    cards: list[dict] = []
    warnings: list[str] = []
    blocked = False
    engine = "chrome_tls"
    remaining: list[tuple[str, str]] = []
    referer = YOULA_BASE + "/"

    if engine_mode == "browser":
        remaining = list(urls_plan)
    else:
        for idx, (u, label) in enumerate(urls_plan):
            if idx and fetcher.out_of_time(12):
                warnings.append(f"Юла: лимит времени скана — обработано {idx} из {len(urls_plan)} страниц")
                break
            if on_progress:
                on_progress(idx + 1, len(urls_plan), f"Юла: {label}")
            try:
                resp = fetcher.market_get(SITE, u, referer=referer, ok_markers=OK_MARKERS, timeout=12)
                referer = resp.url
                if resp.status_code == 200:
                    page_cards = parse_search_html(resp.text, resp.url)
                    if not page_cards and not any(m in resp.text.lower() for m in EMPTY_MARKERS):
                        if engine_mode == "auto":
                            remaining = urls_plan[idx:]
                        else:
                            warnings.append("Юла отдала пустую JS-страницу — включите движок «Авто».")
                        break
                    cards.extend(page_cards)
                elif resp.status_code == 404:
                    continue
                else:
                    if engine_mode == "auto":
                        remaining = urls_plan[idx:]
                    else:
                        warnings.append(f"Юла вернула HTTP {resp.status_code}")
                    break
                if idx + 1 < len(urls_plan):
                    fetcher.market_delay()
            except BlockedError as be:
                if engine_mode == "auto":
                    remaining = urls_plan[idx:]
                else:
                    blocked = True
                    warnings.append(str(be))
                break

    if remaining:
        from app.avito import fetch_urls_via_browser  # локальный импорт: общий браузерный воркер

        pages, label, b_warns = fetch_urls_via_browser(
            remaining, site=SITE, wait_selector=BROWSER_WAIT_SELECTOR, ok_markers=OK_MARKERS, on_progress=on_progress,
        )
        engine = label if not cards else f"chrome_tls+{label}"
        warnings.extend(b_warns)
        for h in pages:
            cards.extend(parse_search_html(h, YOULA_BASE))
        if not cards and not pages and b_warns:
            blocked = True
    return cards, warnings, blocked, engine


def scan_youla(
    queries: list[str],
    item_type: str = "both",
    region: str = "all",
    pages: int = 1,
    min_price: int | None = None,
    max_price: int | None = None,
    exclude_keywords: str = "",
    raw_query: str = "",
    on_progress: Callable[[int, int, str], None] | None = None,
) -> dict:
    cfg = settings.load_settings()
    engine_mode = cfg.get("engine_mode", "auto")
    pages = max(1, min(3, int(pages or 1)))
    urls_plan: list[tuple[str, str]] = []
    qs = [q for q in queries if q is not None] or [""]
    for q in qs:
        if q.strip():
            per_q = pages if len(qs) == 1 else 1
            for pg in range(1, per_q + 1):
                urls_plan.append((build_search_url(region, q, pg, min_price, max_price), f"{q} (стр. {pg})"))
        else:
            for cp in category_paths_for(item_type):
                urls_plan.append((build_search_url(region, "", 1, min_price, max_price, category_path=cp), f"новинки {cp}"))
        if len(urls_plan) >= 6:
            break
    urls_plan = urls_plan[:6]

    cards, warnings, blocked, engine = _fetch_pages(urls_plan, engine_mode, on_progress)
    deduped = dedup_by_id(cards)
    clean, junk = enrich_and_filter(
        deduped,
        query=raw_query,
        exclude_keywords=exclude_keywords,
        item_type=item_type,
        strict_junk=cfg.get("strict_junk_filter", True),
        blocked_sellers=cfg.get("blocked_sellers") or [],
    )
    clean, collapsed = collapse_clones(clean)
    return {
        "source": SITE,
        "items": clean,
        "raw_found": len(deduped),
        "junk_filtered": junk + collapsed,
        "clones_collapsed": collapsed,
        "clothing_count": sum(1 for x in clean if x.get("category") == "clothing"),
        "footwear_count": sum(1 for x in clean if x.get("category") == "footwear"),
        "engine": engine,
        "blocked": blocked,
        "warnings": warnings,
        "urls_scanned": [u for u, _ in urls_plan],
    }


def _field_from_text(full_text: str, labels: tuple[str, ...]) -> str:
    for lab in labels:
        m = re.search(re.escape(lab) + r"\s*[:\-]?\s*\n?\s*([^\n]{1,48})", full_text, re.IGNORECASE)
        if m:
            val = m.group(1).strip(" :·-")
            if val and val.lower() not in (lab.lower(),):
                return val
    return ""


def parse_item_html(html: str, url: str) -> Optional[dict]:
    soup = make_soup(html)
    info = parse_item_path(url) or {}
    pid = info.get("id") or ""
    prods = jsonld_products(soup)
    prod = prods[0] if prods else {}

    def _meta(prop: str) -> str:
        node = soup.select_one(f'meta[property="{prop}"]') or soup.select_one(f'meta[name="{prop}"]')
        return (node.get("content") or "").strip() if node else ""

    title = str(prod.get("name") or "") or clean_text(soup.select_one("h1")) or _meta("og:title")
    title = re.sub(r"\s*[–—|-]\s*(?:купить|юла).*$", "", title, flags=re.IGNORECASE).strip()
    if not title:
        return None

    price = jsonld_offer_price(prod) if prod else None
    if price is None:
        pnode = soup.select_one('meta[itemprop="price"]') or soup.select_one('[itemprop="price"]')
        if pnode is not None:
            price = price_from_text(pnode.get("content") or clean_text(pnode))
    if price is None:
        pnode = soup.select_one('[data-test-component="Price"], [data-test-block="Price"], [class*="price"]')
        if pnode is not None:
            ps = all_prices_in_text(clean_text(pnode))
            price = ps[0] if ps else None

    desc_node = soup.select_one('[data-test-block="Description"], [data-test-component="Description"], [itemprop="description"]')
    description = clean_text(desc_node) or str(prod.get("description") or "") or _meta("og:description") or _meta("description")

    full_text = soup.get_text("\n", strip=True)
    size = _field_from_text(full_text, ("Размер",))
    cond_txt = _field_from_text(full_text, ("Состояние товара", "Состояние"))
    brand_txt = _field_from_text(full_text, ("Бренд",))
    subcat = _field_from_text(full_text, ("Подкатегория",))
    params = " · ".join(x for x in (size, cond_txt, brand_txt, subcat) if x)

    images: list[str] = []
    for u in jsonld_images(prod) + YOULA_IMG_RE.findall(html or ""):
        uu = upgrade_image(u)
        if uu not in images:
            images.append(uu)
    og_img = _meta("og:image")
    if og_img and not images:
        images.append(upgrade_image(og_img))
    images = images[:12]

    seller = ""
    m = re.search(r'"owner"\s*:\s*\{[^{}]*?"name"\s*:\s*"([^"]{1,60})"', html or "")
    if m:
        seller = m.group(1)
    rating = ""
    m = re.search(r"(\d[,.]\d)\s*(?:★|из\s*5|\(\d+\s*отзыв)", full_text)
    if m:
        rating = m.group(1).replace(",", ".")
    low = full_text.lower()
    city_slug = info.get("city") or ""

    item = {
        "source": SITE,
        "external_id": pid or url,
        "title": title,
        "description": description,
        "params": params,
        "price": price,
        "url": url.split("?")[0],
        "image_url": images[0] if images else "",
        "images": images,
        "location": CITY_LABELS.get(city_slug, city_slug.replace("-", " ").title() if city_slug and city_slug != "all" else ""),
        "seller": seller,
        "seller_rating": rating,
        "has_delivery": ("возможна доставка" in low) or ("безопасная сделка" in low) or ("доставка" in low),
        "posted_at": "",
        "image_hash": "",
        "deal_type": "fixed",
        "bids": 0,
        "size": size.upper() if size and len(size) <= 8 else "",
        "category_hint": _category_hint(info.get("cat") or "", info.get("sub")),
        **parse_seller_meta(full_text),
    }
    return enrich_item(item)


def fetch_youla_item(url: str) -> Optional[dict]:
    """Загружает карточку Юлы целиком: все фото 720px, описание, размер/состояние/бренд, продавца и доставку."""
    html = ""
    try:
        resp = fetcher.market_get(SITE, url, referer=YOULA_BASE + "/", ok_markers=OK_MARKERS)
        if resp.status_code == 200:
            html = resp.text
    except BlockedError:
        from app.avito import fetch_urls_via_browser

        pages, _, _ = fetch_urls_via_browser([(url, "карточка Юлы")], site=SITE, wait_selector="h1", ok_markers=OK_MARKERS)
        html = pages[0] if pages else ""
    except Exception as e:  # noqa: BLE001
        log.info("Юла: не удалось загрузить %s: %s", url, e)
        return None
    if not html:
        return None
    return parse_item_html(html, url)
