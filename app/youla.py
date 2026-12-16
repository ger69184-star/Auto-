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

import datetime as _dt
import json
import logging
import re
import time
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


# ───────────────────────── v5.6: JSON-API Юлы (GraphQL-поиск + карточка) ─────────────────────────
# Сайт Юлы стал SPA: в HTML выдачи нет ни ссылок на товары, ни встроенного состояния — поэтому «Юла не находила
# вообще ничего». Сам сайт берёт выдачу из GraphQL api-gw.youla.ru (анонимно, без входа), карточку — из
# api.youla.ru/api/v1/product/{id}. Цены в API — целые КОПЕЙКИ. HTML-путь остаётся запасным.
GRAPHQL_URL = "https://api-gw.youla.ru/graphql"
CARD_API_URL = "https://api.youla.ru/api/v1/product/{id}"
API_HEADERS = {"Origin": YOULA_BASE, "x-app-id": "web/3", "appId": "web/3", "Accept-Language": "ru-RU,ru;q=0.9"}
# id городов Юлы (24 hex). Остальные — через geo-поиск сайта (кэш в памяти), при неудаче — вся Россия
# + фильтр по городу из ссылки объявления
CITY_IDS = {"moskva": "576d0612d53f3d80945f8b5d", "sankt-peterburg": "576d0612d53f3d80945f8b5e"}
GEO_SEARCH_URL = YOULA_BASE + "/web-api/geo/search?query={q}"
_CITY_CACHE: dict[str, str] = {}
SKIP_TYPENAMES = {"LocationLabelPlacementItem", "AdvertItem"}
FREE_PRICE_MARKERS = ("бесплатно", "даром", "договорн", "обмен")
_HEX24 = re.compile(r"[0-9a-f]{24}")
API_MAX_PAGES = 4  # страниц ленты (по ~30 объявлений) на запрос
# какие фильтры понимает GraphQL: 0 — цена+категории, 1 — только цена, 2 — без фильтров (всё отсекаем сами).
# Запоминаем рабочий уровень на сессию, чтобы не повторять отвергнутый запрос в каждом скане.
_ATTR_LEVEL = {"level": 0}

SEARCH_GRAPHQL_QUERY = """
query catalogProductsBoard($sort: Sort, $attributes: [AttributeItem!], $location: LocationInput, $cursor: Cursor!, $search: String, $datePublished: DateInput) {
  feed(input: {sort: $sort, attributes: $attributes, location: $location, search: $search, datePublished: $datePublished}, after: $cursor) {
    items {
      __typename
      ... on ProductItem { product { ...P } }
      ... on PromotedProductItem { product: productPromoted { ...P } }
    }
    pageInfo { cursor hasNextPage }
  }
}
fragment P on Product {
  id
  categoryId: category
  subcategoryId: subcategory
  price { origPrice { price } realPrice { price } realPriceText discount }
  url
  images { id num url }
  name
  location { cityName city addressText description }
  distanceText
  isPromoted
  deliveryAvailable
  paymentAvailable
}
"""


def kop_to_rub(v) -> int | None:
    """Копейки API → рубли; 0/мусор → None («цена не указана»)."""
    try:
        k = int(v)
    except (TypeError, ValueError):
        return None
    return int(round(k / 100)) if k > 0 else None


def _is_free_text(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in FREE_PRICE_MARKERS)


def graphql_attributes(min_price: int | None, max_price: int | None, level: int) -> list[dict]:
    if level >= 2:
        return []
    eff_min = max(300, int(min_price)) if min_price else 300
    attrs: list[dict] = [{"slug": "price", "value": None, "from": eff_min * 100,
                          "to": int(max_price) * 100 if max_price and int(max_price) > 0 else None}]
    if level == 0:
        attrs.append({"slug": "categories", "value": sorted(WARDROBE_CATS), "from": None, "to": None})
    return attrs


def build_graphql_body(query: str, city_id: str = "", cursor: str = "", min_price: int | None = None,
                       max_price: int | None = None, level: int = 0) -> dict:
    location = {"city": city_id, "distanceMax": None, "latitude": None, "longitude": None} if city_id else None
    return {
        "operationName": "catalogProductsBoard",
        "variables": {"sort": "DATE_PUBLISHED_DESC", "attributes": graphql_attributes(min_price, max_price, level),
                      "location": location, "cursor": cursor or "", "search": (query or "").strip(),
                      "datePublished": None},
        "query": SEARCH_GRAPHQL_QUERY,
    }


def _wardrobe_path(url: str) -> dict | None:
    """Ссылка объявления → {city, cat, sub, id}, только для одежды/обуви (без сумок, часов, косметики)."""
    info = parse_item_path(url or "")
    if not info or info["cat"] not in WARDROBE_CATS:
        return None
    if (info.get("sub") or "") in NON_WARDROBE_SUBCATS:
        return None
    return info


def product_to_item(p: dict, city_slug: str = "") -> dict | None:
    """Товар из GraphQL-ленты → карточка сканера (до enrich). None — не одежда/обувь, чужой город или битые данные."""
    if not isinstance(p, dict):
        return None
    pid = str(p.get("id") or "")
    url = str(p.get("url") or "")
    if not _HEX24.fullmatch(pid) or not url:
        return None
    info = _wardrobe_path(url)
    if info is None:
        return None
    if city_slug and city_slug != "all" and info["city"] != city_slug:
        return None
    pr = p.get("price") or {}
    real = kop_to_rub(((pr.get("realPrice") or {}).get("price")))
    orig = kop_to_rub(((pr.get("origPrice") or {}).get("price")))
    price = None if _is_free_text(str(pr.get("realPriceText") or "")) else (real or orig)
    images = []
    for im in sorted((x for x in (p.get("images") or []) if isinstance(x, dict)), key=lambda x: x.get("num") or 0):
        u = upgrade_image(str(im.get("url") or ""))
        if u and u not in images:
            images.append(u)
    loc = p.get("location") or {}
    city_name = str(loc.get("cityName") or loc.get("description") or "") if isinstance(loc, dict) else ""
    return {
        "source": SITE,
        "external_id": pid,
        "title": str(p.get("name") or "").strip(),
        "description": "",
        "params": "",
        "price": price,
        "orig_price": orig if (price and orig and orig > price) else None,
        "url": urljoin(YOULA_BASE, url).split("?")[0],
        "image_url": images[0] if images else "",
        "images": images[:12],
        "location": city_name or CITY_LABELS.get(info["city"], ""),
        "seller": "",
        "seller_rating": "",
        "has_delivery": bool(p.get("deliveryAvailable")),
        "posted_at": "",
        "image_hash": "",
        "deal_type": "fixed",
        "bids": 0,
        "category_hint": _category_hint(info["cat"], info.get("sub")),
    }


def parse_graphql_feed(data, city_slug: str = "") -> dict:
    """
    Ответ catalogProductsBoard → {items, raw, cursor, has_next, empty, error}. raw — сколько товаров было в ленте
    до отсева не-одежды. error — текст GraphQL-ошибки (схема не приняла запрос/фильтры).
    """
    out = {"items": [], "raw": 0, "cursor": "", "has_next": False, "empty": False, "error": ""}
    if not isinstance(data, dict):
        out["error"] = "пустой ответ"
        return out
    feed = ((data.get("data") or {}).get("feed")) if isinstance(data.get("data"), dict) else None
    if not isinstance(feed, dict):
        errs = data.get("errors") or []
        msg = "; ".join(str((e or {}).get("message") or e)[:120] for e in errs[:2]) if isinstance(errs, list) else str(errs)
        out["error"] = msg or "нет ленты в ответе"
        return out
    seen: set[str] = set()
    for it in feed.get("items") or []:
        if not isinstance(it, dict):
            continue
        tn = it.get("__typename") or ""
        if tn == "EmptyResultItem":
            out["empty"] = True
            continue
        if tn in SKIP_TYPENAMES or "product" not in it:
            continue
        p = it.get("product") or {}
        pid = str(p.get("id") or "")
        if not _HEX24.fullmatch(pid) or pid in seen:
            continue
        seen.add(pid)
        out["raw"] += 1
        item = product_to_item(p, city_slug)
        if item and item["title"]:
            out["items"].append(item)
    pi = feed.get("pageInfo") or {}
    out["cursor"] = str(pi.get("cursor") or "")
    out["has_next"] = bool(pi.get("hasNextPage")) and bool(out["cursor"])
    return out


def city_id_for(region: str) -> str:
    """Slug города Юлы → id (24 hex) или '' (вся Россия / не удалось узнать)."""
    slug = youla_region(region)
    if slug == "all":
        return ""
    if slug in CITY_IDS:
        return CITY_IDS[slug]
    if slug in _CITY_CACHE:
        return _CITY_CACHE[slug]
    cid = ""
    name = CITY_LABELS.get(slug, "")
    if name:
        try:
            res = fetcher.market_request_json(SITE, GEO_SEARCH_URL.format(q=quote(name)), referer=YOULA_BASE + "/",
                                              timeout=10, extra_headers=API_HEADERS)
            rows = res if isinstance(res, list) else ((res or {}).get("data") if isinstance(res, dict) else None) or []
            for row in rows:
                if isinstance(row, dict) and _HEX24.fullmatch(str(row.get("id") or "")):
                    if str(row.get("name") or "").lower().startswith(name.lower()[:5]) or not cid:
                        cid = str(row["id"])
                        if str(row.get("name") or "").lower() == name.lower():
                            break
        except Exception as e:  # noqa: BLE001
            log.info("Юла: не нашли id города %s: %s", name, e)
    _CITY_CACHE[slug] = cid
    return cid


def _search_plan(queries: list[str], pages: int) -> list[tuple[str, int]]:
    """[(запрос, сколько страниц ленты)] — первые запросы на всю глубину, остальные по 2 стр."""
    qs = [q.strip() for q in queries if q is not None]
    qs = list(dict.fromkeys(qs)) or [""]
    plan: list[tuple[str, int]] = []
    total = 0
    for i, q in enumerate(qs):
        per_q = pages if (i == 0 or len(qs) <= 2) else min(pages, 2)
        plan.append((q, per_q))
        total += per_q
        if total >= MAX_URLS:
            break
    return plan


def api_search(
    queries: list[str],
    region: str = "all",
    pages: int = 1,
    min_price: int | None = None,
    max_price: int | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> dict:
    """
    Поиск через GraphQL. → {items, raw, pages_ok, pages_total, warnings, failed}. failed=True — API недоступно
    с самого начала (антибот/сеть/смена схемы): вызывающий уходит на HTML-путь.
    """
    t0 = time.time()
    pages = max(1, min(API_MAX_PAGES, int(pages or 1)))
    plan = _search_plan(queries, pages)
    total = sum(n for _, n in plan)
    slug = youla_region(region)
    cid = city_id_for(region)
    filter_city = slug if (slug != "all" and not cid) else ""
    items: list[dict] = []
    warnings: list[str] = []
    raw = ok = done = 0
    failed = False
    for q, n in plan:
        cursor = ""
        label = q or "новинки одежды"
        for pg in range(1, n + 1):
            if fetcher.time_left() < 8:
                warnings.append("Юла: остановились по общему лимиту времени скана")
                break
            res = None
            while True:
                level = _ATTR_LEVEL["level"]
                body = build_graphql_body(q, cid, cursor, min_price, max_price, level)
                try:
                    data = fetcher.market_request_json(SITE, GRAPHQL_URL, body, referer=YOULA_BASE + "/",
                                                       timeout=15, extra_headers=API_HEADERS)
                except BlockedError as e:
                    warnings.append(f"Юла API: {e}")
                    failed = failed or ok == 0
                    res = None
                    break
                except ValueError as e:
                    warnings.append(f"Юла API: {e}")
                    failed = failed or ok == 0
                    res = None
                    break
                res = parse_graphql_feed(data, filter_city)
                if res["error"] and level < 2:
                    log.info("Юла GraphQL отверг фильтры (уровень %s): %s", level, res["error"])
                    _ATTR_LEVEL["level"] = level + 1
                    continue
                break
            done += 1
            if on_progress:
                try:
                    on_progress(done, total, f"Юла: {label} (стр. {pg})")
                except Exception:  # noqa: BLE001
                    pass
            if res is None:
                break
            if res["error"]:
                warnings.append(f"Юла API: {res['error']}")
                failed = failed or ok == 0
                break
            ok += 1
            raw += res["raw"]
            # цена фильтруется и на клиенте: на уровне 2 (без фильтров) API отдаёт всё подряд
            items.extend(x for x in res["items"] if _price_ok(x.get("price"), min_price, max_price))
            if res["empty"] or not res["has_next"]:
                break
            cursor = res["cursor"]
        if failed and ok == 0:
            break
    if cid == "" and slug != "all":
        warnings.append(f"Юла: id города «{CITY_LABELS.get(slug, slug)}» не найден — ищем по России и оставляем только этот город")
    return {"items": items, "raw": raw, "pages_ok": ok, "pages_total": done, "warnings": warnings,
            "failed": failed and ok == 0, "elapsed_sec": round(time.time() - t0, 1)}


def _price_ok(price, min_price: int | None, max_price: int | None) -> bool:
    if price is None:
        return True  # «бесплатно/договорная» отсеет общий фильтр мусора с понятной причиной
    if min_price and price < int(min_price):
        return False
    return not (max_price and int(max_price) > 0 and price > int(max_price))


def card_to_item(data: dict, url: str = "") -> dict | None:
    """Ответ api/v1/product/{id} → полная карточка (фото, описание, состояние, продавец, доставка) до enrich."""
    d = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else data
    if not isinstance(d, dict) or not d.get("name"):
        return None
    pid = str(d.get("id") or "")
    if d.get("is_deleted") or d.get("is_blocked") or d.get("is_sold") or d.get("is_archived"):
        return None
    base = kop_to_rub(d.get("price"))
    disc = kop_to_rub(d.get("discounted_price"))
    try:
        disc_pct = int(d.get("discount") or 0)
    except (TypeError, ValueError):
        disc_pct = 0
    price = disc if (disc and base and 0 < disc_pct < 100 and disc < base) else base
    if _is_free_text(str(d.get("price_text") or "")):
        price = None
    images: list[str] = []
    for im in d.get("images") or []:
        u = upgrade_image(str((im or {}).get("url") or "")) if isinstance(im, dict) else ""
        if u and u not in images:
            images.append(u)
    attrs: dict[str, str] = {}
    for a in d.get("attributes") or []:
        if not isinstance(a, dict) or a.get("slug") in ("category", "subcategory"):
            continue
        vals = [str((v or {}).get("value") or "") for v in (a.get("values") or []) if isinstance(v, dict)]
        vals = [v for v in vals if v]
        if vals:
            attrs[str(a.get("slug"))] = ", ".join(vals)
    size = next((v for k, v in attrs.items() if "razmer" in k or "size" in k), "")
    cond = attrs.get("sostojanie_general") or next((v for k, v in attrs.items() if "sostojanie" in k), "")
    brand = next((v for k, v in attrs.items() if "brend" in k or "brand" in k), "")
    params = " · ".join(x for x in (size, cond, brand) if x)
    _o = d.get("owner")
    owner: dict = _o if isinstance(_o, dict) else {}
    deliv = [x for x in (d.get("delivery") or []) if isinstance(x, dict)]
    has_delivery = bool(d.get("delivery_available")) or any(str(x.get("type") or "") != "self_pickup" for x in deliv)
    _l = d.get("location")
    loc: dict = _l if isinstance(_l, dict) else {}
    path = str(d.get("url") or "")
    info = parse_item_path(path) or parse_item_path(url) or {}
    item = {
        "source": SITE,
        "external_id": pid or (info.get("id") or url),
        "title": str(d.get("name") or "").strip(),
        "description": str(d.get("description") or ""),
        "params": params,
        "price": price,
        "orig_price": base if (price and base and base > price) else None,
        "url": urljoin(YOULA_BASE, path).split("?")[0] if path else url.split("?", maxsplit=1)[0],
        "image_url": images[0] if images else "",
        "images": images[:12],
        "location": str(loc.get("description") or "") or CITY_LABELS.get(info.get("city") or "", ""),
        "seller": str(owner.get("name") or ""),
        "seller_rating": str(owner.get("rating_mark") or "") if owner.get("rating_mark_cnt") else "",
        "seller_is_shop": bool(owner.get("is_shop")) or str(owner.get("type") or "person") not in ("person", ""),
        "has_delivery": has_delivery,
        "posted_at": _epoch_text(d.get("date_published")),
        "image_hash": "",
        "deal_type": "fixed",
        "bids": 0,
        "size": size.upper() if size and len(size) <= 8 else "",
        "category_hint": _category_hint(info.get("cat") or "", info.get("sub")),
    }
    if owner.get("id"):
        item["seller_id"] = str(owner.get("id"))
    for src, dst in (("rating_mark_cnt", "seller_reviews"), ("prods_active_cnt", "seller_active_ads")):
        try:
            if owner.get(src) is not None:
                item[dst] = int(owner[src])
        except (TypeError, ValueError):
            pass
    try:
        reg = int(owner.get("date_registered") or 0)
        if reg > 0:
            item["seller_since"] = _dt.datetime.fromtimestamp(reg, _dt.timezone.utc).strftime("%Y-%m")
    except (OverflowError, OSError, ValueError, TypeError):
        pass
    return item


def _epoch_text(v) -> str:
    try:
        ts = int(v or 0)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    try:
        return _dt.datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def item_id_from_url(url: str) -> str:
    info = parse_item_path(url or "")
    if info:
        return info["id"]
    m = re.search(r"(?:/p|[-/])([0-9a-f]{24})(?:[/?#]|$)", url or "")
    return m.group(1) if m else ""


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
    if sub in FOOTWEAR_SUBCATS or "obuv" in (sub or "") or "krossovk" in (sub or ""):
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


MAX_URLS = 10  # v5.1: было 6


def _fetch_pages(
    urls_plan: list[tuple[str, str]],
    engine_mode: str,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> tuple[list[dict], list[str], bool, str, dict]:
    """HTTP по очереди → «чистый» браузер для остатка — см. avito.run_market_pages."""
    from app.avito import run_market_pages  # локальный импорт: общий браузерный воркер

    return run_market_pages(
        SITE, urls_plan, parse=parse_search_html, base=YOULA_BASE, empty_markers=EMPTY_MARKERS, ok_markers=OK_MARKERS,
        wait_selector=BROWSER_WAIT_SELECTOR, engine_mode=engine_mode, on_progress=on_progress, label="Юла",
        extra_headers=None,
    )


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
    pages = max(1, min(4, int(pages or 1)))
    urls_plan: list[tuple[str, str]] = []
    qs = [q for q in queries if q is not None] or [""]
    # v5.1: первый запрос (и второй, если запросов ≤ 2 — обычно бренд + его кириллица) — на всю глубину
    for i, q in enumerate(qs):
        if q.strip():
            per_q = pages if (i == 0 or len(qs) <= 2) else min(pages, 2)
            for pg in range(1, per_q + 1):
                urls_plan.append((build_search_url(region, q, pg, min_price, max_price), f"{q} (стр. {pg})"))
        else:
            for cp in category_paths_for(item_type):
                urls_plan.append((build_search_url(region, "", 1, min_price, max_price, category_path=cp), f"новинки {cp}"))
        if len(urls_plan) >= MAX_URLS:
            break
    urls_plan = urls_plan[:MAX_URLS]

    # v5.6: сначала JSON-API (GraphQL) — HTML выдачи Юлы теперь пустая SPA-оболочка
    api = api_search(qs, region, pages, min_price, max_price, on_progress) if cfg.get("youla_api", True) else None
    if api is not None and not api["failed"]:
        cards, warnings, blocked, engine = api["items"], api["warnings"], False, "api"
        from app.avito import _classic_metrics  # локальный импорт: avito тяжёлый и сам импортирует площадки

        fetch_metrics = _classic_metrics(api["pages_total"], api["pages_ok"], 0, 0, time.time() - api["elapsed_sec"])
        urls_plan = [(f"{GRAPHQL_URL}#{q or 'новинки'}", q) for q, _n in _search_plan(qs, pages)]
    else:
        cards, warnings, blocked, engine, fetch_metrics = _fetch_pages(urls_plan, engine_mode, on_progress)
        if api is not None:
            warnings = api["warnings"][:2] + ["Юла: API недоступно — пробуем HTML-страницы"] + warnings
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
        "fetch": fetch_metrics,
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
        "url": url.split("?", maxsplit=1)[0],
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
    """Загружает карточку Юлы целиком: все фото, описание, размер/состояние/бренд, продавца и доставку."""
    # v5.6: сначала JSON-API карточки (HTML страницы — SPA без данных), при неудаче — старый HTML-путь
    pid = item_id_from_url(url)
    if pid:
        try:
            data = fetcher.market_request_json(SITE, CARD_API_URL.format(id=pid), referer=YOULA_BASE + "/",
                                               timeout=15, extra_headers=API_HEADERS)
            if data is None:
                return None  # 404 — объявление удалено
            item = card_to_item(data, url) if isinstance(data, dict) else None
            if item is not None:
                return enrich_item(item)
            if isinstance(data, dict) and isinstance(data.get("data"), dict):
                return None  # продано/снято/заблокировано
        except (BlockedError, ValueError) as e:
            log.info("Юла API карточки %s: %s — пробуем HTML", pid, e)
        except Exception as e:  # noqa: BLE001
            log.info("Юла API карточки %s: %s", pid, e)
    html = ""
    try:
        resp = fetcher.market_get(SITE, url, referer=YOULA_BASE + "/", ok_markers=OK_MARKERS)
        if resp.status_code == 200:
            html = resp.text
    except BlockedError:
        from app.avito import fetch_urls_via_browser

        res = fetch_urls_via_browser([(url, "карточка Юлы")], site=SITE, wait_selector="h1", ok_markers=OK_MARKERS,
                                     stage="deep")
        html = res[0][0] if res[0] else ""
    except Exception as e:  # noqa: BLE001
        log.info("Юла: не удалось загрузить %s: %s", url, e)
        return None
    if not html:
        return None
    return parse_item_html(html, url)
