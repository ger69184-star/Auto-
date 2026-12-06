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
import re
import sys
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.parse import quote, unquote, urljoin, urlparse

from bs4 import BeautifulSoup

from app import fetcher, guest_engine, settings
from app.config import (
    AVITO_BASE,
    AVITO_CATEGORY_ALL,
    BRAND_CYRILLIC_EQUIV,
    BRAND_EST_RESALE,
    DEFAULT_CLOTHING_QUERIES,  # noqa: F401 (совместимость)
    DEFAULT_FOOTWEAR_QUERIES,  # noqa: F401
    ROTATION_CLOTHING_QUERIES,
    ROTATION_FOOTWEAR_QUERIES,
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

BLOCKED_TRACKER_DOMAINS = guest_engine.BLOCKED_AD_DOMAINS  # v4.2: + adfox, googlesyndication, criteo…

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


def foreign_category(url: str) -> bool:
    """
    v4.4: лот из ДРУГОЙ категории Avito (/город/<категория>/название_id). Ищем только в «Одежда, обувь, аксессуары»,
    поэтому чужая категория — это блок рекомендаций / «вам может понравиться» / продвижение магазинов
    (постельное бельё, товары для дома, детское, косметика) — такие карточки не берём.
    """
    try:
        parts = [p for p in urlparse(url).path.split("/") if p]
    except Exception:  # noqa: BLE001
        return False
    return len(parts) >= 3 and ITEM_HREF_RE.search("/" + parts[-1] + "/") is not None and parts[1] != AVITO_CATEGORY_ALL


def _parse_search_html(html: str, base_url: str = AVITO_BASE) -> list[dict]:
    raw = _parse_search_html_raw(html, base_url)
    results = [r for r in raw if not foreign_category(r.get("url") or "")]
    # v4.5: предохранитель — если «чужими» оказалась бОльшая часть страницы, значит Avito поменял формат ссылок,
    # а не подмешал рекомендации: ничего не выкидываем (раньше это дало бы пустую выдачу)
    if raw and len(results) < len(raw) * 0.5:
        log.info("Категория в ссылках не распознана (%d из %d) — фильтр чужих категорий пропущен", len(results), len(raw))
        return raw
    return results


def _parse_search_html_raw(html: str, base_url: str = AVITO_BASE) -> list[dict]:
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
            seller_id = ""
            seller_is_shop = False
            try:
                link = seller_node if (seller_node is not None and seller_node.name == "a") else (
                    card.select_one('[data-marker*="seller-info"] a[href]') or card.select_one('a[href*="/brands/"]')
                    or card.select_one('a[href*="/user/"]'))
                href = (link.get("href") or "") if link is not None else ""
                m_sid = re.search(r"/(?:brands|user)/([^/?#]+)", href)
                if m_sid:
                    seller_id = m_sid.group(1)[:64]
                    seller_is_shop = "/brands/" in href  # у магазинов Avito страница /brands/<name>
                info_txt = _clean_text(card.select_one('[class*="sellerInfo"], [data-marker*="seller-info"]')).lower()
                if re.search(r"(?<![а-я])(магазин|компания)(?![а-я])", info_txt):
                    seller_is_shop = True
            except Exception:  # noqa: BLE001
                pass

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
                "seller_id": seller_id,
                "seller_is_shop": seller_is_shop,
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
        # v4.4: если выдача отрисована (≥ 10 карточек), лоты, которых НЕТ в выдаче, — это блоки «Похожие» /
        # «Вам может понравиться» / продвижение магазинов (носки, постельное, перекупы) — их больше не добавляем
        dom_full = len(results) >= 10
        for ji in json_items:
            eid = ji["external_id"]
            if eid in by_id:
                cur = by_id[eid]
                if not cur.get("images") and ji.get("images"):
                    cur["images"] = ji["images"]
                    cur["image_url"] = ji["images"][0]
                if not cur.get("description") and ji.get("description"):
                    cur["description"] = ji["description"]
                if not cur.get("seller") and ji.get("seller"):
                    cur["seller"] = ji["seller"]
                if ji.get("seller_is_shop"):
                    cur["seller_is_shop"] = True
                if ji.get("seller_id") and not cur.get("seller_id"):
                    cur["seller_id"] = ji["seller_id"]
            elif not dom_full:
                results.append(ji)

    return results


def _category_name(cat) -> str:
    """v3.6: категория во встроенном JSON — строка или {"name": ...} (раньше читался ключ " category" с пробелом)."""
    if isinstance(cat, dict):
        return str(cat.get("name") or cat.get("title") or "")
    return str(cat or "")


_SELLER_NAME_KEYS = ("sellerName", "userName", "shopName", "companyName", "sellerTitle", "contactName")
_SELLER_ID_KEYS = ("sellerId", "userId", "userHash", "shopId", "companyId", "sellerHash")
_SHOP_FLAG_KEYS = ("isShop", "isCompany", "isPro", "isBusiness", "hasShop", "isShopSeller", "isReseller")


def _json_seller(obj: dict) -> tuple[str, str, bool]:
    """
    v4.4: продавец из встроенного JSON карточки (раньше всегда был пустым → перекупы из JSON не распознавались).
    Ищем в глубину ≤ 3 по типовым ключам: имя, id, флаги магазина/компании, userType/sellerType.
    """
    name, sid, shop = "", "", False

    def walk(o, depth: int, under_seller: bool):
        nonlocal name, sid, shop
        if depth > 3 or not isinstance(o, dict):
            return
        for k, v in o.items():
            kl = k.lower()
            if isinstance(v, str):
                if not name and (k in _SELLER_NAME_KEYS or (under_seller and kl in ("name", "title"))):
                    name = v.strip()[:80]
                elif not sid and (k in _SELLER_ID_KEYS or (under_seller and kl in ("id", "hash"))):
                    sid = v.strip()[:64]
                elif kl in ("usertype", "sellertype", "accounttype", "type") and (under_seller or kl != "type"):
                    # v4.5: только точные значения — «profile»/«promo»/«product» больше не считаются магазином
                    if re.fullmatch(r"\s*(?:shop|company|business|pro|магазин|компания)\s*", v, re.IGNORECASE):
                        shop = True
            elif isinstance(v, bool):
                if v and k in _SHOP_FLAG_KEYS:
                    shop = True
            elif isinstance(v, (int, float)) and not sid and (k in _SELLER_ID_KEYS or (under_seller and kl == "id")):
                sid = str(v)
            elif isinstance(v, dict):
                walk(v, depth + 1, under_seller or any(x in kl for x in ("seller", "user", "shop", "company", "owner")))
            elif isinstance(v, list) and kl in ("badges", "labels", "sellerbadges"):
                txt = json.dumps(v, ensure_ascii=False)[:2000].lower()
                if re.search(r"магазин|компания|shop|company", txt):
                    shop = True
            elif isinstance(v, list):
                sub = under_seller or any(x in kl for x in ("seller", "user", "shop", "company", "owner"))
                for el in v[:6]:
                    walk(el, depth + 1, sub)

    for key in ("iva", "seller", "user", "shop", "company", "sellerInfo", "userInfo", "owner"):
        if isinstance(obj.get(key), (dict, list)):
            val = obj[key]
            if isinstance(val, dict):
                walk(val, 1, key != "iva")
            else:
                txt = json.dumps(val, ensure_ascii=False)[:6000]
                m = re.search(r'"(?:sellerName|userName|shopName|companyName)"\s*:\s*"([^"]{2,80})"', txt)
                if m and not name:
                    name = m.group(1)
                if re.search(r'"(?:isShop|isCompany)"\s*:\s*true|"(?:userType|sellerType)"\s*:\s*"(?:shop|company)', txt):
                    shop = True
    for k in _SELLER_NAME_KEYS:
        if not name and isinstance(obj.get(k), str):
            name = obj[k].strip()[:80]
    for k in _SHOP_FLAG_KEYS:
        if obj.get(k) is True:
            shop = True
    return name, sid, shop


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
                s_name, s_id, s_shop = _json_seller(obj)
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
                    "seller": s_name,
                    "seller_id": s_id,
                    "seller_is_shop": s_shop,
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
            folk = bool(settings.load_settings().get("folk_queries", False))
        except Exception:  # noqa: BLE001
            folk = False
    brands_or_parts = [p.strip() for p in (raw_query or "").split(",") if p.strip()]
    inc_parts = [k.strip() for k in (include_keywords or "").split(",") if k.strip()]

    if not brands_or_parts and not inc_parts:
        # v4.5: ротация — каждый скан берёт следующие запросы из большого пула ликвидных брендов
        step = rotation_step()
        if item_type == "clothing":
            return _rot(ROTATION_CLOTHING_QUERIES, step, 3)
        if item_type == "footwear":
            return _rot(ROTATION_FOOTWEAR_QUERIES, step, 3)
        c, f = _rot(ROTATION_CLOTHING_QUERIES, step, 2), _rot(ROTATION_FOOTWEAR_QUERIES, step, 2)
        return [c[0], f[0], c[1], f[1]]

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

    # «Народные» запросы для незнающих продавцов (C.P. Company → «кофта с очками») — по желанию (выключено).
    # v4.5: только ДОБАВЛЯЮТСЯ в свободные места и никогда не вытесняют бренды пользователя
    if folk and brands_or_parts and not inc_parts and item_type != "footwear" and len(queries) < max_queries:
        extra: list[str] = []
        for b in brands_or_parts[:2]:
            for fq in folk_queries_for(b)[:1]:
                if fq.lower() not in [x.lower() for x in queries + extra]:
                    extra.append(fq)
        queries = queries + extra[: max_queries - len(queries)]

    return queries[:max_queries]


def _rotation_path() -> Path:
    return Path(settings.SETTINGS_PATH).parent / "query_rotation.json"


def rotation_step() -> int:
    try:
        return int(json.loads(_rotation_path().read_text(encoding="utf-8")).get("step") or 0)
    except Exception:  # noqa: BLE001
        return 0


def advance_rotation() -> int:
    """Сдвигает ротацию запросов «по умолчанию» на следующий скан (вызывается один раз на скан)."""
    step = rotation_step() + 1
    try:
        _rotation_path().parent.mkdir(parents=True, exist_ok=True)
        _rotation_path().write_text(json.dumps({"step": step}), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return step


def _rot(pool: list[str], step: int, n: int) -> list[str]:
    if not pool:
        return []
    start = (step * n) % len(pool)
    return [pool[(start + i) % len(pool)] for i in range(min(n, len(pool)))]


def smart_price_cap(query: str, max_price: int | None) -> int | None:
    """
    v4.5: потолок цены в запросе к Avito, если пользователь его не задал. Для запроса по одному бренду —
    ≈ 1.6× типичной цены перепродажи бренда (запас на дорогие линейки): дороже вещь почти не даёт маржи, а такие лоты магазинов
    занимали половину страницы. Страница из 50 лотов теперь — только потенциальные сделки.
    """
    if max_price:
        return max_price
    try:
        if not settings.load_settings().get("smart_price_cap", True):
            return None
    except Exception:  # noqa: BLE001
        return None
    parts = [p for p in (query or "").split(",") if p.strip()]
    if len(parts) != 1:
        return None
    brand = detect_brand(parts[0])
    base = BRAND_EST_RESALE.get(brand) if brand else None
    if not base:
        return None
    return int(round(max(4000, base * 1.6) / 500.0) * 500)


def _clean_stale_profile_locks(profile_dir: Path | None = None) -> None:
    """Удаляет зависшие lock-файлы профиля браузера, если предыдущий процесс завершился некорректно."""
    allp = guest_engine.POOL.profiles + ([guest_engine.POOL.main] if guest_engine.POOL.main else [])
    dirs = [profile_dir] if profile_dir else [p.browser_dir for p in allp]
    for d in dirs:
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            p = Path(d) / name
            try:
                if p.exists() or p.is_symlink():
                    p.unlink()
            except Exception:
                pass


_DATA_MARKERS_AVITO = ('data-marker="item"', "iva-item-root", "__initialData__", 'data-marker="empty-results"')


def _has_page_data(html: str, markers: tuple[str, ...]) -> bool:
    return bool(html) and any(m in html for m in markers)


def _xhr_scripts(bodies: list[str]) -> str:
    """Перехваченные JSON-ответы выдачи → <script type="application/json"> (их разбирает _parse_embedded_json)."""
    out = []
    for b in bodies:
        if b and ("urlPath" in b or '"items"' in b or '"products"' in b):
            out.append('<script type="application/json" data-xhr="1">' + b.replace("</", "<\\/") + "</script>")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Постоянный браузерный движок в одном выделенном потоке (_BrowserWorker)
# ---------------------------------------------------------------------------
class _BrowserWorker:
    """
    Держит Playwright и контекст Chrome/Edge в ОДНОМ выделенном системном потоке.

    v4.2 «Zero-Login»:
      * persistent=True — контекст живёт в каталоге ТЕКУЩЕГО гостевого профиля data/guest_profiles/pN/browser;
        при смене профиля (капча) контекст переоткрывается в другом каталоге. Авторизационные куки
        вычищаются из контекста при каждом открытии — поиск всегда идёт как гость.
      * Выдача (stage="search"): режем image / media / font / stylesheet + рекламу и аналитику.
        Догрузка кандидатов (stage="deep"): картинки разрешены (превью и фото-проверка оригинальности).
      * domcontentloaded без ожидания отрисовки: если в HTML уже есть карточки или __initialData__ — забираем
        сразу; дополнительно перехватываем XHR/Fetch-ответы выдачи. Вкладка закрывается сразу после данных.
      * По каждой ссылке возвращается исход (ok / captcha / error / skipped) — для очереди повторов.
    """
    def __init__(self, persistent: bool = True, name: str = "avito-browser-worker") -> None:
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

    def _loop(self) -> None:  # noqa: C901 — один поток держит весь Playwright
        if sys.platform == "win32":
            try:
                asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            except Exception:
                pass

        pw_cm = None
        pw = None
        ctx = None
        ctx_dir = ""
        browser_obj = None
        ch_name = "browser"
        last_used = 0.0
        block_state = {"types": guest_engine.BLOCK_TYPES_SEARCH}

        def _close_ctx():
            nonlocal ctx, browser_obj, ctx_dir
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
            ctx_dir = ""

        def _ensure_pw():
            nonlocal pw_cm, pw
            if pw is None:
                from playwright.sync_api import sync_playwright  # type: ignore
                pw_cm = sync_playwright()
                pw = pw_cm.start()
            return pw

        def _route(route):
            try:
                req = route.request
                url = req.url
                if any(d in url for d in BLOCKED_TRACKER_DOMAINS) or req.resource_type in block_state["types"]:
                    return route.abort()
                return route.continue_()
            except Exception:  # noqa: BLE001
                try:
                    return route.continue_()
                except Exception:  # noqa: BLE001
                    return None

        def _sanitize_ctx(c) -> None:
            """Zero-Login: выкидываем из контекста авторизационные куки (если кто-то вошёл в аккаунт в окне капчи)."""
            if not guest_engine.guest_mode():
                return  # v4.4: основной профиль (как в 4.1) — куки не трогаем
            try:
                cookies = c.cookies()
                if any(guest_engine.is_auth_cookie(x.get("name")) for x in cookies):
                    keep = [x for x in cookies if not guest_engine.is_auth_cookie(x.get("name"))]
                    c.clear_cookies()
                    if keep:
                        c.add_cookies(keep)
                    log.info("Гостевой режим: из профиля браузера удалены авторизационные куки")
            except Exception:  # noqa: BLE001
                pass

        def _open_ctx(headless: bool, proxy: str | None, profile_dir: str = "", block: bool = True):
            nonlocal ctx, ch_name, browser_obj, ctx_dir
            p = _ensure_pw()
            if self._persistent:
                Path(profile_dir).mkdir(parents=True, exist_ok=True)
                _clean_stale_profile_locks(Path(profile_dir))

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

            allp = guest_engine.POOL.profiles + ([guest_engine.POOL.main] if guest_engine.POOL.main else [])
            prof = next((x for x in allp if str(x.browser_dir) == profile_dir), None)
            common_kw = dict(
                user_data_dir=profile_dir,
                headless=headless,
                args=args,
                locale="ru-RU",
                timezone_id="Europe/Moscow",
                user_agent=USER_AGENT,
                viewport=(prof.viewport if prof else {"width": 1366, "height": 840}),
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
                    if block:
                        c.route("**/*", _route)
                    _sanitize_ctx(c)
                    ctx = c
                    ctx_dir = profile_dir
                    ch_name = channel or "chromium"
                    return ctx, ch_name
                except Exception as e:  # noqa: BLE001
                    last_err = e
                    continue
            short = str(last_err).strip().splitlines()[0][:160] if last_err else "нет Chrome/Edge"
            if "Executable doesn't exist" in str(last_err):
                short = "Chrome/Edge не найден — установите браузер или выполните «python -m playwright install chromium»"
            raise RuntimeError(f"Не удалось запустить браузер: {short}")

        def _sync_cookies_from_ctx(c, prof) -> int:
            try:
                cookies = c.cookies("https://www.avito.ru")
                return inject_browser_cookies(cookies, user_agent=USER_AGENT, profile=prof)
            except Exception:
                return 0

        def _safe_content(page) -> str:
            try:
                return page.content()
            except Exception:  # noqa: BLE001
                return ""

        def _read_xhr(captured: list) -> list[str]:
            bodies: list[str] = []
            for r in captured[:4]:
                try:
                    if "json" not in (r.headers.get("content-type") or ""):
                        continue
                    bodies.append(r.text())
                except Exception:  # noqa: BLE001
                    continue
            return bodies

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
                prof = guest_engine.POOL.current()
                try:
                    c, used_ch = _open_ctx(headless=False, proxy=proxy, profile_dir=str(prof.browser_dir), block=False)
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

                        _sanitize_ctx(c)
                        saved = _sync_cookies_from_ctx(c, prof)
                        if unlocked:
                            prof.cooldown_until = 0.0
                            res_q.put((True, {
                                "ok": True,
                                "browser": used_ch,
                                "cookies_saved": saved,
                                "profile": prof.name,
                                "message": f"Доступ подтверждён ({used_ch}, гостевой профиль {prof.name}), гостевых кук: {saved}.",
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
                stage = payload.get("stage") or "search"
                wait_sel = payload.get("wait_selector") or (
                    '[data-marker="item"], [class*="iva-item-root"], [data-marker="empty-results"]'
                )
                ok_markers = tuple(payload.get("ok_markers") or ())
                data_markers = ok_markers or _DATA_MARKERS_AVITO
                cfg = settings.load_settings()
                proxies = cfg.get("proxies") or []
                proxy = proxies[0] if proxies else None
                if stage == "search":
                    block_state["types"] = (guest_engine.BLOCK_TYPES_SEARCH if cfg.get("browser_block_media", True)
                                            else frozenset({"media", "font"}))
                else:
                    block_state["types"] = guest_engine.BLOCK_TYPES_DEEP
                prof = guest_engine.POOL.current() if self._persistent else None
                want_dir = str(prof.browser_dir) if prof else ""
                # v4.4: основной профиль — поведение 4.1: одна вкладка (переходы с Referer), ждём отрисовку и
                # даём отработать скриптам страницы (антибот ставит свои куки), микро-скролл, куки после каждой страницы
                classic = prof is not None and prof.name == "main"

                def _is_block(h: str, _site=site, _ok=ok_markers) -> bool:
                    return is_blocked_html(h) if _site == "avito" else looks_hard_blocked(h, _ok)

                html_pages: list[str] = []
                outcomes: list[tuple[str, str]] = []
                warnings: list[str] = []
                total = len(urls_with_labels)

                try:
                    if ctx is not None:
                        try:
                            _ = ctx.pages
                            if self._persistent and ctx_dir != want_dir:
                                _close_ctx()  # гостевой профиль сменился после капчи
                        except Exception:
                            _close_ctx()
                    if ctx is None:
                        _open_ctx(headless=True, proxy=proxy, profile_dir=want_dir)

                    deadline = float(payload.get("deadline") or 0.0)
                    errors_in_row = 0
                    stop_reason = ""
                    for i, (target_url, label) in enumerate(urls_with_labels):
                        if stop_reason:
                            outcomes.append(("skipped", ""))
                            continue
                        if deadline and i and time.time() > deadline - 8:
                            warnings.append(f"{site}: лимит времени скана — загружено {len(html_pages)} из {total} страниц")
                            stop_reason = "deadline"
                            outcomes.append(("skipped", ""))
                            continue
                        if on_progress:
                            try:
                                on_progress(i + 1, total, f"[{ch_name}{'·' + prof.name if prof else ''}] {label}")
                            except Exception:
                                pass
                        goto_ms = 18000
                        if deadline:
                            goto_ms = int(max(6000, min(goto_ms, (deadline - time.time() - 4) * 1000)))
                        page = None
                        try:
                            try:
                                with guest_engine.limiter(site).slot():
                                    if classic:
                                        page = ctx.pages[0] if ctx.pages else ctx.new_page()
                                        if page.is_closed():
                                            page = ctx.new_page()
                                    else:
                                        page = ctx.new_page()
                                    content = ""
                                    try:
                                        page.goto(target_url, wait_until="domcontentloaded", timeout=goto_ms)
                                    except Exception as ge:  # noqa: BLE001
                                        # таймаут goto ≠ пустая страница — часто карточки уже в DOM, забираем их
                                        content = _safe_content(page)
                                        if not _has_page_data(content, data_markers):
                                            raise ge
                                    if not content:
                                        content = _safe_content(page)
                                        if classic and not _is_block(content):
                                            try:
                                                page.wait_for_selector(wait_sel, timeout=4500)
                                            except Exception:
                                                page.wait_for_timeout(900)
                                            try:
                                                page.evaluate("window.scrollBy(0, 480)")
                                                page.wait_for_timeout(200)
                                                page.evaluate("window.scrollBy(0, 520)")
                                                page.wait_for_timeout(180)
                                            except Exception:  # noqa: BLE001
                                                pass
                                            content = _safe_content(page)
                                        elif not _has_page_data(content, data_markers) and not _is_block(content):
                                            try:
                                                page.wait_for_selector(wait_sel, timeout=4500)
                                            except Exception:
                                                page.wait_for_timeout(600)
                                            content = _safe_content(page)
                                    # v4.4: перехваченные XHR больше НЕ подмешиваются — в них приходили рекомендации и
                                    # продвигаемые лоты магазинов из других категорий (носки, постельное, перекупы)
                            finally:
                                if page is not None and not classic:
                                    try:
                                        page.close()  # гостевой режим: вкладку закрываем сразу после получения данных
                                    except Exception:
                                        pass
                            blocked_now = (
                                is_blocked_html(content) if site == "avito"
                                else looks_hard_blocked(content, ok_markers)
                            )
                            if blocked_now:
                                outcomes.append(("captcha", content))
                                warnings.append(
                                    "Avito запросил капчу. Нажмите «🔓 Капча / Куки», один раз пройдите проверку в окне браузера — куки сохранятся."
                                    if classic else
                                    f"Avito показал капчу гостевому профилю {prof.name if prof else ''} — профиль сменён, страница в очереди повторов."
                                    if site == "avito"
                                    else f"{site}: сайт показал антибот-проверку — страница в очереди повторов."
                                )
                                stop_reason = "captcha"  # на «сгоревшем» профиле дальше не идём
                                continue
                            html_pages.append(content)
                            outcomes.append(("ok", content))
                            errors_in_row = 0
                            if classic:
                                _sync_cookies_from_ctx(ctx, prof)
                        except Exception as e:  # noqa: BLE001
                            errors_in_row += 1
                            outcomes.append(("error", ""))
                            log.info("Ошибка загрузки вкладки (%s)", e)
                            try:
                                _ = ctx.pages
                            except Exception:  # noqa: BLE001
                                _close_ctx()
                                _open_ctx(headless=True, proxy=proxy, profile_dir=want_dir)
                            msg = str(e).strip().splitlines()[0][:90] if str(e).strip() else type(e).__name__
                            warnings.append(f"Таймаут страницы «{label}» ({msg}).")
                            if errors_in_row >= 2:
                                warnings.append(f"{site}: две страницы подряд не загрузились — остальные в очередь повторов")
                                stop_reason = "errors"
                    if site == "avito" and prof is not None and html_pages:
                        _sync_cookies_from_ctx(ctx, prof)
                    res_q.put((True, (html_pages, f"browser:{ch_name}", warnings, outcomes)))
                except Exception as e:  # noqa: BLE001
                    _close_ctx()
                    res_q.put((True, ([], "browser", [str(e)], [("error", "")] * total)))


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
    stage: str = "search",
):
    """
    Возвращает (html_pages, engine_label, warnings, outcomes), где outcomes — исход по каждой ссылке
    [(ok|captcha|error|skipped, html)] для очереди повторов. stage="search" — без картинок/CSS, "deep" — с картинками.
    """
    try:
        import playwright  # noqa: F401
    except ImportError:
        return [], "none", ["Пакет playwright не установлен (запустите start.bat)."], [("error", "")] * len(urls_with_labels)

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
                "stage": stage,
            },
            timeout=wait_sec,
        )
    except Exception as e:  # noqa: BLE001
        return [], "browser", [str(e)], [("error", "")] * len(urls_with_labels)


def fetch_urls_via_browser(
    urls_with_labels: list[tuple[str, str]],
    site: str,
    wait_selector: str | None = None,
    ok_markers: tuple[str, ...] = (),
    on_progress: Callable[[int, int, str], None] | None = None,
    stage: str = "search",
):
    """Браузер для Юлы и Мешка (отдельный «чистый» гостевой контекст, параллельно с Avito)."""
    return _fetch_urls_via_browser(
        urls_with_labels, headless=True, on_progress=on_progress,
        site=site, wait_selector=wait_selector, ok_markers=ok_markers, stage=stage,
    )


def run_market_pages(
    site: str,
    urls_plan: list[tuple[str, str]],
    *,
    parse: Callable[[str, str], list[dict]],
    base: str,
    empty_markers: tuple[str, ...],
    ok_markers: tuple[str, ...],
    wait_selector: str,
    engine_mode: str = "auto",
    on_progress: Callable[[int, int, str], None] | None = None,
    label: str = "",
    extra_headers: dict | None = None,
) -> tuple[list[dict], list[str], bool, str, dict]:
    """
    v4.2: общий гостевой конвейер для Юлы и Мешка — HTTP (до 2 потоков, лимитер 1.2–2.7 с) → «чистый» браузер
    без картинок/CSS → очередь повторов с паузой 30 с → 2 мин → 5 мин. Возвращает (cards, warnings, blocked, engine, metrics).
    v4.4: без гостевого режима — проверенная загрузка 4.1 (classic_market_pages).
    """
    if not guest_engine.guest_mode():
        return classic_market_pages(site, urls_plan, parse=parse, base=base, empty_markers=empty_markers,
                                    ok_markers=ok_markers, wait_selector=wait_selector, engine_mode=engine_mode,
                                    on_progress=on_progress, label=label, extra_headers=extra_headers)
    referer = {"r": base + "/"}

    def _http(url: str, _profile) -> tuple[int, str, str]:
        resp = fetcher.market_get(site, url, referer=referer["r"], ok_markers=ok_markers, extra_headers=extra_headers, timeout=12)
        referer["r"] = resp.url
        return resp.status_code, resp.text, resp.url

    def _browser(ts: list) -> list[tuple[str, str]]:
        res = fetch_urls_via_browser([(t.url, t.label) for t in ts], site=site, wait_selector=wait_selector,
                                     ok_markers=ok_markers, on_progress=on_progress)
        return browser_outcomes(res, len(ts))

    pf = guest_engine.PageFetcher(
        site,
        http_fetch=_http,
        browser_fetch=_browser,
        parse=lambda h, u: parse(h, u or base),
        is_empty=lambda h: any(m in (h or "").lower() for m in empty_markers),
        is_block=lambda h: looks_hard_blocked(h, ok_markers),
        engine_mode=engine_mode if engine_mode in ("auto", "browser", "http") else "auto",
        pool=guest_engine.pool_for(site),
        on_progress=on_progress,
        label=label or site,
    )
    tasks = [guest_engine.PageTask(url=u, label=lbl) for u, lbl in urls_plan]
    tasks.extend(guest_engine.tasks_from_queue(site, limit=2))
    pf.run(tasks)
    cards = [c for t in tasks for c in t.cards]
    blocked = bool(tasks) and not any(t.status in ("ok", "empty") for t in tasks)
    engine = "+".join(dict.fromkeys(pf.engines)) or "chrome_tls"
    return cards, pf.warnings, blocked, engine, pf.metrics.as_dict()


def browser_outcomes(res, n: int) -> list[tuple[str, str]]:
    """Совместимость: старый формат (pages, label, warnings) → исходы по ссылкам (пропавшие — skipped)."""
    if len(res) > 3 and res[3] is not None:
        out = list(res[3])
        return (out + [("skipped", "")] * n)[:n]
    pages = list(res[0] or [])
    if not pages and (res[2] if len(res) > 2 else None):
        return [("error", "")] * n
    return ([("ok", h) for h in pages] + [("empty", "")] * n)[:n]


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
    guest_engine.reset_all(clear_cookies=clear_cookies)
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
    mode: str = "normal",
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
    # v5.0 🎯 Smart Hunter, этап 1 — матрица запросов: «Свежий улов» (сначала новые + коридор цены),
    # основной поиск на всю глубину (как в 4.5), «Опечатки и сленг», «Несезонный арбитраж» (20 % бюджета).
    # При выключенном Smart Hunter — план 4.5 без изменений.
    from app import hunter

    def _build(q: str, pg: int, pmin: int | None, pmax: int | None, fresh: bool = False) -> str:
        # «Свежий улов» и несезон — всегда «сначала новые» (s=104); основной поиск — сортировка пользователя
        return _build_avito_search_url(reg, q, sort_avito="date" if fresh else sort_avito, page=pg, min_price=pmin,
                                       max_price=pmax, only_delivery=only_delivery)

    urls_plan: list[tuple[str, str]] = hunter.build_plan(
        queries, pages=pages, build=_build, cap=smart_price_cap, min_price=min_price, max_price=max_price,
        item_type=item_type, mode=mode, cfg=cfg, step=rotation_step(),
    )

    warnings: list[str] = []
    raw_cards: list[dict] = []
    foreign_cards: dict[tuple[str, str], list[dict]] = {}
    if guest_engine.guest_mode():
        # гостевой движок (по желанию) — HTTP (гостевые профили) → браузер → очередь повторов
        tasks = [guest_engine.PageTask(url=u, label=lbl, query=query, item_type=item_type) for u, lbl in urls_plan]
        tasks.extend(guest_engine.tasks_from_queue("avito", limit=3))  # не догруженные прошлым сканом страницы
        pf = avito_page_fetcher(engine_mode, on_progress)
        pf.run(tasks)
        warnings.extend(pf.warnings)
        for t in tasks:
            if t.from_queue and (t.query != query or t.item_type != item_type):
                foreign_cards.setdefault((t.query, t.item_type), []).extend(t.cards)
            else:
                raw_cards.extend(t.cards)
        engine_used = "+".join(dict.fromkeys(pf.engines)) or "chrome_tls"
        blocked = bool(tasks) and not any(t.status in ("ok", "empty") for t in tasks)
        if blocked and engine_mode != "auto" and not pf.warnings:
            warnings.append("Avito ограничил доступ. Включите движок «Авто» или нажмите «🔓 Капча / Куки».")
        fetch_metrics = pf.metrics.as_dict()
    else:
        # v4.4: основной профиль — проверенный конвейер 4.1 (последовательно, одна сессия, добор браузером)
        raw_cards, warnings, blocked, engine_used, fetch_metrics = classic_avito_pages(urls_plan, engine_mode, on_progress)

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
    # страницы из очереди повторов от прошлых запросов — фильтруем по СВОЕМУ запросу
    for (fq, ftype), fcards in foreign_cards.items():
        fresh = [c for c in fcards if (c.get("external_id") or c.get("url")) not in seen_ids]
        for c in fresh:
            seen_ids.add(c.get("external_id") or c.get("url") or "")
        if fresh:
            extra_clean, extra_junk = enrich_and_filter(
                fresh, query=fq, exclude_keywords=exclude_keywords, item_type=ftype or "both",
                strict_junk=strict_junk, blocked_sellers=blocked_sellers,
            )
            deduped.extend(fresh)
            clean_items.extend(extra_clean)
            junk_filtered += extra_junk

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
            if guest_engine.guest_mode():
                supp_task = guest_engine.PageTask(url=supp_url, label=supp_q, query=supp_q, item_type=item_type)
                pf2 = avito_page_fetcher("browser" if engine_used == "browser" else engine_mode, None)
                pf2.max_cycles = 1
                pf2.run([supp_task])
                supp_cards: list[dict] = list(supp_task.cards)
            else:
                supp_cards = classic_avito_pages([(supp_url, supp_q)],
                                                 "browser" if engine_used.startswith("browser") else engine_mode, None)[0]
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
        "fetch": fetch_metrics,
    }


def _classic_metrics(total: int, ok_http: int, ok_browser: int, captchas: int, t0: float) -> dict:
    """Метрики загрузки в том же формате, что и у гостевого конвейера (PageMetrics.as_dict)."""
    ok = min(total, ok_http + ok_browser)
    return {"pages_total": total, "first_try": ok, "via_retry": 0, "failed": max(0, total - ok), "queued": 0,
            "from_queue": 0, "captchas": captchas, "stubs": 0, "rotations": 0, "http_pages": ok_http,
            "browser_pages": ok_browser, "elapsed_sec": round(time.time() - t0, 1), "profile": "main", "paused_sec": 0.0}


def classic_avito_pages(
    urls_plan: list[tuple[str, str]],
    engine_mode: str = "auto",
    on_progress: Callable[[int, int, str], None] | None = None,
) -> tuple[list[dict], list[str], bool, str, dict]:
    """
    v4.4: конвейер загрузки выдачи из версии 4.1 (с ним было меньше капч): одна постоянная Chrome TLS-сессия
    основного профиля, страницы строго по очереди с человеческой паузой; при пустой JS-оболочке / капче / ошибке —
    оставшиеся страницы добирает прогретый браузер (data/avito_profile). Возвращает (cards, warnings, blocked, engine, metrics).
    """
    t0 = time.time()
    raw_cards: list[dict] = []
    warnings: list[str] = []
    blocked = False
    engine_used = "chrome_tls"
    total = len(urls_plan)
    remaining: list[tuple[str, str]] = []
    ok_http = 0
    captchas = 0
    if engine_mode == "browser":
        remaining = list(urls_plan)
    else:
        sess = AvitoHttpSession()
        try:
            sess.warmup()
            for idx, (u, label) in enumerate(urls_plan):
                if idx and fetcher.out_of_time(15):
                    warnings.append(f"Avito: лимит времени скана — обработано {idx} из {total} страниц")
                    break
                if on_progress:
                    on_progress(idx + 1, total, f"Сканируем: {label}")
                try:
                    resp = sess.get(u)
                    if resp.status_code == 200:
                        parsed = _parse_search_html(resp.text, resp.url)
                        if not parsed and not is_genuine_empty_search_html(resp.text):
                            if engine_mode == "auto":
                                log.info("Пустой ответ без карточек на %s — добираем через браузер...", label)
                                remaining = urls_plan[idx:]
                            else:
                                blocked = True
                                warnings.append("Avito потребовал JS-проверку браузера. Переключите движок на «Авто».")
                            break
                        raw_cards.extend(parsed)
                        ok_http += 1
                        guest_engine.POOL.report_ok(sess.profile)
                    else:
                        if engine_mode == "auto":
                            remaining = urls_plan[idx:]
                        else:
                            warnings.append(f"Avito вернул HTTP {resp.status_code}")
                        break
                    # пауза между страницами — лимитер площадки (профиль скорости), отдельный sleep не нужен
                except BlockedError as be:
                    captchas += 1
                    guest_engine.POOL.report_block(sess.profile, str(be))
                    if engine_mode == "auto":
                        log.info("Прямой TLS ограничен (%s) — передаём оставшиеся запросы в браузер...", be)
                        remaining = urls_plan[idx:]
                    else:
                        blocked = True
                        warnings.append(f"{be}. Включите режим «Авто / Браузер» или нажмите «🔓 Капча / Куки».")
                    break
        finally:
            sess.close()
    ok_browser = 0
    if remaining:
        res = _fetch_urls_via_browser(remaining, headless=True, on_progress=on_progress)
        html_pages, browser_label, b_warns = res[0], res[1], res[2]
        outcomes = res[3] if len(res) > 3 else []
        captchas += sum(1 for o in outcomes if o[0] == "captcha")
        engine_used = browser_label if not raw_cards else f"chrome_tls+{browser_label}"
        warnings.extend(b_warns)
        for h in html_pages:
            raw_cards.extend(_parse_search_html(h, AVITO_BASE))
        ok_browser = len(html_pages)
        if not raw_cards and not html_pages and b_warns:
            blocked = True
    metrics = _classic_metrics(total, ok_http, ok_browser, captchas, t0)
    return raw_cards, list(dict.fromkeys(warnings)), blocked, engine_used, metrics


def classic_market_pages(
    site: str,
    urls_plan: list[tuple[str, str]],
    *,
    parse: Callable[[str, str], list[dict]],
    base: str,
    empty_markers: tuple[str, ...],
    ok_markers: tuple[str, ...],
    wait_selector: str,
    engine_mode: str = "auto",
    on_progress: Callable[[int, int, str], None] | None = None,
    label: str = "",
    extra_headers: dict | None = None,
) -> tuple[list[dict], list[str], bool, str, dict]:
    """v4.4: загрузка Юлы / Мешка как в 4.1 — HTTP по очереди, остаток добирает «чистый» браузер."""
    t0 = time.time()
    name = label or site
    cards: list[dict] = []
    warnings: list[str] = []
    blocked = False
    engine = "chrome_tls"
    remaining: list[tuple[str, str]] = []
    referer = base + "/"
    if engine_mode == "browser":
        remaining = list(urls_plan)
    else:
        for idx, (u, lbl) in enumerate(urls_plan):
            if idx and fetcher.out_of_time(12):
                warnings.append(f"{name}: лимит времени скана — обработано {idx} из {len(urls_plan)} страниц")
                break
            if on_progress:
                on_progress(idx + 1, len(urls_plan), f"{name}: {lbl}")
            try:
                resp = fetcher.market_get(site, u, referer=referer, ok_markers=ok_markers, extra_headers=extra_headers, timeout=12)
                referer = resp.url
                if resp.status_code == 200:
                    page_cards = parse(resp.text, resp.url)
                    if not page_cards and not any(m in resp.text.lower() for m in empty_markers):
                        if engine_mode == "auto":
                            remaining = urls_plan[idx:]
                        else:
                            warnings.append(f"{name} отдал(а) пустую JS-страницу — включите движок «Авто».")
                        break
                    cards.extend(page_cards)
                elif resp.status_code == 404:
                    continue
                else:
                    if engine_mode == "auto":
                        remaining = urls_plan[idx:]
                    else:
                        warnings.append(f"{name}: HTTP {resp.status_code}")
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
        res = fetch_urls_via_browser(remaining, site=site, wait_selector=wait_selector, ok_markers=ok_markers,
                                     on_progress=on_progress)
        pages, blabel, b_warns = res[0], res[1], res[2]
        engine = blabel if not cards else f"chrome_tls+{blabel}"
        warnings.extend(b_warns)
        for h in pages:
            cards.extend(parse(h, base))
        if not cards and not pages and b_warns:
            blocked = True
    metrics = _classic_metrics(len(urls_plan), len(urls_plan) - len(remaining), len(pages) if remaining else 0, 0, t0)
    return cards, warnings, blocked, engine, metrics


def _avito_http_fetch(url: str, profile) -> tuple[int, str, str]:
    sess = AvitoHttpSession(profile)
    try:
        sess.warmup()
        resp = sess.get(url)
        return resp.status_code, resp.text, resp.url
    finally:
        sess.close()


def _avito_browser_fetch(tasks: list, on_progress=None, stage: str = "search") -> list[tuple[str, str]]:
    res = _fetch_urls_via_browser([(t.url, t.label) for t in tasks], headless=True, on_progress=on_progress, stage=stage)
    return browser_outcomes(res, len(tasks))


def avito_page_fetcher(engine_mode: str = "auto", on_progress=None) -> guest_engine.PageFetcher:
    return guest_engine.PageFetcher(
        "avito",
        http_fetch=_avito_http_fetch,
        browser_fetch=lambda ts: _avito_browser_fetch(ts, on_progress),
        parse=lambda html, url: _parse_search_html(html, url or AVITO_BASE),
        is_empty=is_genuine_empty_search_html,
        is_block=is_blocked_html,
        engine_mode=engine_mode if engine_mode in ("auto", "browser", "http") else "auto",
        on_progress=on_progress,
        label="Avito",
    )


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
    # v4.2: гостевой профиль по HTTP; при капче — профиль «остывает», карточка берётся браузером (2-я ступень:
    # картинки разрешены — нужны для превью и фото-проверки оригинальности)
    sess = AvitoHttpSession()
    html = ""
    try:
        resp = sess.get(url)
        if resp.status_code == 200:
            html = resp.text
    except BlockedError as be:
        if int(getattr(be, "status_code", 0) or 0) in (401, 403, 429, 439, 503):
            guest_engine.POOL.report_block(sess.profile, "карточка: капча")
        res = _fetch_urls_via_browser([(url, "карточка товара")], headless=True, stage="deep")
        if res[0]:
            html = res[0][0]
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
    out["profile_titles"] = titles[:80]  # v5.0: концентрация бренда/категории в профиле (Smart Hunter, этап 4)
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
