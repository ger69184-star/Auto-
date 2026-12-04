"""
Сканер Мешка (meshok.net): одежда, обувь, винтаж — аукционы и фиксированная цена.

* Поиск: https://meshok.net/listing?good=1613&search=<запрос>&sort=beg_date&way=desc&pN=<страница>
  (good=1613 — «Одежда, обувь и аксессуары»; pN — НОМЕР СТРАНИЦЫ, а не цена!)
  opt=3 — только фикс. цена, opt=2 — только аукционы, condition=Y/N — новое/б-у.
* Карточка: https://meshok.net/item/{id}_{slug} -> канонически https://meshok.net/item/{id}
* Фото: превью https://meshok.net/i/{id}.0.208x208s.jpg, полноразмерные — https://meshok.net/i/{id}.{0..N-1}.jpg
* Цены: «3 500 ₽», «3500.00 р.» (копейки!), иногда $ / € — переводим в рубли.
* Аукцион «от 1 ₽» — НЕ мусор: оцениваем реалистичный выкуп, а не стартовую ставку.
"""
from __future__ import annotations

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
    count_junk_reason,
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
from app.config import MESHOK_BASE
from app.fetcher import BlockedError

log = logging.getLogger("meshok")

SITE = "meshok"

CAT_ALL_WARDROBE = 1613   # Одежда, обувь и аксессуары
CAT_MEN_CLOTHING = 1116
CAT_WOMEN_CLOTHING = 1698
CAT_MEN_FOOTWEAR = 1697

ITEM_HREF_RE = re.compile(r"/item/(\d{5,})(?:_[^/?#\"']*)?")
PHOTO_COUNT_RE = re.compile(r"(?:показать\s+фото|show\s+photos?|фото)\s*[:(]?\s*(\d{1,2})", re.IGNORECASE)
# «Ставок: 3» / «3 ставки» / «bids: 2», но НЕ «Текущая ставка: 9 000 ₽» (это цена, а не число ставок)
BIDS_RE = re.compile(
    r"(?:ставок|ставки|bids?)\s*[:\-]?\s*(\d{1,4})(?![\d\s\u00a0]*(?:₽|руб|р\.|\$|€))"
    r"|(?<![\d\s\u00a0])\s?(\d{1,4})\s*(?:ставок|ставки|ставка|bids?)(?![а-яё])",
    re.IGNORECASE,
)

OK_MARKERS = ("/item/", "meshok.net/i/")
EMPTY_MARKERS = ("ничего не найдено", "по вашему запросу ничего", "лотов не найдено", "nothing found", "не найдено ни одного")
BROWSER_WAIT_SELECTOR = 'a[href*="/item/"]'


def is_meshok_url(url: str) -> bool:
    try:
        host = urlparse(url).netloc.lower()
        return "meshok.net" in host or "meshok.ru" in host
    except Exception:
        return False


def item_id_from_url(url: str) -> str:
    m = ITEM_HREF_RE.search(url or "")
    return m.group(1) if m else ""


def canonical_item_url(item_id: str) -> str:
    return f"{MESHOK_BASE}/item/{item_id}"


def full_images(item_id: str, count: int) -> list[str]:
    n = max(1, min(int(count or 1), 12))
    return [f"{MESHOK_BASE}/i/{item_id}.{k}.jpg" for k in range(n)]


def build_search_url(
    query: str,
    page: int = 1,
    item_type: str = "both",
    condition: str = "any",
    deal: str = "any",
) -> str:
    good = CAT_ALL_WARDROBE
    params = [f"good={good}"]
    if query.strip():
        params.append(f"search={quote(query.strip())}")
    params.append("sort=beg_date")
    params.append("way=desc")
    if condition == "new":
        params.append("condition=Y")
    if deal == "fixed":
        params.append("opt=3")
    elif deal == "auction":
        params.append("opt=2")
    if page > 1:
        params.append(f"pN={page}")
    return f"{MESHOK_BASE}/listing?{'&'.join(params)}"


def _card_container(a, my_id: str):
    node = a
    best = a
    for _ in range(7):
        parent = node.parent
        if parent is None or getattr(parent, "name", None) in (None, "[document]", "body", "html"):
            break
        foreign = False
        for link in parent.select('a[href*="/item/"]'):
            iid = item_id_from_url(link.get("href") or "")
            if iid and iid != my_id:
                foreign = True
                break
        if foreign:
            break
        best = parent
        node = parent
        txt = parent.get_text(" ", strip=True)
        if re.search(r"(₽|руб|р\.|\$|€)", txt) and parent.select_one("img"):
            break
    return best


def _deal_info(text: str) -> tuple[str, int]:
    low = text.lower()
    has_bid_word = bool(re.search(r"став(?:к|ок)", low))
    is_auction = has_bid_word or any(w in low for w in ("аукцион", "торги", "bid"))
    if any(w in low for w in ("купить сейчас", "фиксированная цена", "фикс. цена", "buy now")) and not has_bid_word:
        is_auction = False
    bids = 0
    if is_auction:
        m = BIDS_RE.search(low)
        if m:
            bids = int(m.group(1) or m.group(2) or 0)
        if "без ставок" in low or "нет ставок" in low:
            bids = 0
    return ("auction" if is_auction else "fixed"), bids


def parse_search_html(html: str, base_url: str = MESHOK_BASE) -> list[dict]:
    soup = make_soup(html)
    by_id: dict[str, dict] = {}
    order: list[str] = []

    for a in soup.select('a[href*="/item/"]'):
        href = (a.get("href") or "").strip()
        iid = item_id_from_url(href)
        if not iid:
            continue
        text_a = clean_text(a)
        if iid in by_id:
            cur = by_id[iid]
            if len(text_a) > len(cur["title"]) and not re.fullmatch(r"[\d\s₽.,р]+", text_a):
                cur["title"] = text_a
            continue

        card = _card_container(a, iid)
        card_text = clean_text(card)
        title = (a.get("title") or "").strip() or text_a
        if not title or re.fullmatch(r"[\d\s₽.,р]+", title):
            img = card.select_one("img[alt]")
            title = (img.get("alt") or "").strip() if img else ""

        # Цена: сначала явные узлы цены, потом весь текст карточки
        price = None
        pnode = card.select_one('[itemprop="price"], [class*="price"], [class*="Price"]')
        if pnode is not None:
            price = price_from_text(pnode.get("content") or clean_text(pnode))
        if price is None:
            ps = all_prices_in_text(card_text)
            if not ps:
                m = re.search(r"(\d[\d\s.,]*)\s*(\$|€)", card_text) or re.search(r"(\$|€)\s*(\d[\d\s.,]*)", card_text)
                if m:
                    price = price_from_text(m.group(0))
            else:
                price = ps[0]

        m_cnt = PHOTO_COUNT_RE.search(card_text)
        photo_cnt = int(m_cnt.group(1)) if m_cnt else (1 if card.select_one(f'img[src*="/i/{iid}."]') else 0)
        images = full_images(iid, min(photo_cnt, 8)) if photo_cnt else []
        if not images:
            img = card.select_one("img[src]")
            if img is not None:
                src = img.get("src") or ""
                if src.startswith("//"):
                    src = "https:" + src
                if src.startswith("/"):
                    src = urljoin(MESHOK_BASE, src)
                if src.startswith("http") and not src.endswith(".svg"):
                    images = [re.sub(r"\.(\d+)\.\d+x\d+s?\.jpg$", r".\1.jpg", src)]

        deal_type, bids = _deal_info(card_text)
        low = card_text.lower()
        params_parts = []
        if re.search(r"(?<![а-я])(?:новый|новое|новая|новые)(?![а-я])", low) and "б/у" not in low:
            params_parts.append("Новое")
        elif "б/у" in low or "бу " in low:
            params_parts.append("Б/у")

        seller = ""
        s_node = card.select_one('a[href*="/user"], a[href*="/seller"], a[href*="/profile"]')
        if s_node is not None:
            seller = clean_text(s_node)
        city = ""
        m_city = re.search(r"(?:город|г\.)\s*([А-ЯЁ][а-яё\-]+(?:\s[А-ЯЁ][а-яё\-]+)?)", card_text)
        if m_city:
            city = m_city.group(1)

        by_id[iid] = {
            "source": SITE,
            "external_id": iid,
            "title": title,
            "description": "",
            "params": " · ".join(params_parts),
            "price": price,
            "url": canonical_item_url(iid),
            "image_url": images[0] if images else "",
            "images": images,
            "location": city,
            "seller": seller,
            "seller_rating": "",
            "has_delivery": True,  # Мешок — площадка с пересылкой по РФ по умолчанию
            "posted_at": "",
            "image_hash": "",
            "deal_type": deal_type,
            "bids": bids,
        }
        order.append(iid)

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
    referer = MESHOK_BASE + "/"
    extra = {"Accept-Language": "ru-RU,ru;q=0.9"}

    if engine_mode == "browser":
        remaining = list(urls_plan)
    else:
        for idx, (u, label) in enumerate(urls_plan):
            if idx and fetcher.out_of_time(12):
                warnings.append(f"Мешок: лимит времени скана — обработано {idx} из {len(urls_plan)} страниц")
                break
            if on_progress:
                on_progress(idx + 1, len(urls_plan), f"Мешок: {label}")
            try:
                resp = fetcher.market_get(SITE, u, referer=referer, ok_markers=OK_MARKERS, extra_headers=extra, timeout=12)
                referer = resp.url
                if resp.status_code == 200:
                    page_cards = parse_search_html(resp.text, resp.url)
                    if not page_cards and not any(m in resp.text.lower() for m in EMPTY_MARKERS):
                        if engine_mode == "auto":
                            remaining = urls_plan[idx:]
                        else:
                            warnings.append("Мешок отдал пустую страницу без лотов.")
                        break
                    cards.extend(page_cards)
                else:
                    if engine_mode == "auto":
                        remaining = urls_plan[idx:]
                    else:
                        warnings.append(f"Мешок вернул HTTP {resp.status_code}")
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
        from app.avito import fetch_urls_via_browser

        pages, label, b_warns = fetch_urls_via_browser(
            remaining, site=SITE, wait_selector=BROWSER_WAIT_SELECTOR, ok_markers=OK_MARKERS, on_progress=on_progress,
        )
        engine = label if not cards else f"chrome_tls+{label}"
        warnings.extend(b_warns)
        for h in pages:
            cards.extend(parse_search_html(h, MESHOK_BASE))
        if not cards and not pages and b_warns:
            blocked = True
    return cards, warnings, blocked, engine


def scan_meshok(
    queries: list[str],
    item_type: str = "both",
    pages: int = 1,
    min_price: int | None = None,
    max_price: int | None = None,
    exclude_keywords: str = "",
    condition: str = "any",
    raw_query: str = "",
    on_progress: Callable[[int, int, str], None] | None = None,
) -> dict:
    cfg = settings.load_settings()
    engine_mode = cfg.get("engine_mode", "auto")
    pages = max(1, min(3, int(pages or 1)))
    qs = [q for q in queries if q is not None] or [""]
    urls_plan: list[tuple[str, str]] = []
    for q in qs:
        per_q = pages if len(qs) == 1 else 1
        for pg in range(1, per_q + 1):
            urls_plan.append((build_search_url(q, pg, item_type, condition), f"{q or 'новинки'} (стр. {pg})"))
        if len(urls_plan) >= 6:
            break
    urls_plan = urls_plan[:6]

    cards, warnings, blocked, engine = _fetch_pages(urls_plan, engine_mode, on_progress)
    deduped = dedup_by_id(cards)

    # pN — страница, а не цена: фильтр по цене делаем сами (аукционы оцениваем отдельно)
    price_filtered = 0
    in_range: list[dict] = []
    for c in deduped:
        p = c.get("price")
        if c.get("deal_type") != "auction":
            if min_price and p and p < min_price:
                price_filtered += 1
                count_junk_reason(SITE, "вне вашего диапазона цены")
                continue
        if max_price and p and p > max_price:
            price_filtered += 1
            count_junk_reason(SITE, "вне вашего диапазона цены")
            continue
        in_range.append(c)

    clean, junk = enrich_and_filter(
        in_range,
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
        "junk_filtered": junk + collapsed + price_filtered,
        "clones_collapsed": collapsed,
        "clothing_count": sum(1 for x in clean if x.get("category") == "clothing"),
        "footwear_count": sum(1 for x in clean if x.get("category") == "footwear"),
        "engine": engine,
        "blocked": blocked,
        "warnings": warnings,
        "urls_scanned": [u for u, _ in urls_plan],
    }


def parse_item_html(html: str, url: str) -> Optional[dict]:
    soup = make_soup(html)
    iid = item_id_from_url(url)
    prods = jsonld_products(soup)
    prod = prods[0] if prods else {}

    def _meta(prop: str) -> str:
        node = soup.select_one(f'meta[property="{prop}"]') or soup.select_one(f'meta[name="{prop}"]')
        return (node.get("content") or "").strip() if node else ""

    title = clean_text(soup.select_one("h1")) or str(prod.get("name") or "") or _meta("og:title")
    title = re.sub(r"\s*(?:[–—|]|-\s)\s*(?:купить|мешок|meshok).*$", "", title, flags=re.IGNORECASE).strip()
    if not title:
        return None

    price = None
    pnode = soup.select_one('[itemprop="price"]')
    if pnode is not None:
        price = price_from_text(pnode.get("content") or clean_text(pnode))
    if price is None and prod:
        price = jsonld_offer_price(prod)
    if price is None:
        pnode = soup.select_one('[class*="price"], [class*="Price"]')
        if pnode is not None:
            price = price_from_text(clean_text(pnode))

    desc_node = (
        soup.select_one('[itemprop="description"]')
        or soup.select_one("#description")
        or soup.select_one('[class*="description"]')
    )
    description = clean_text(desc_node) or str(prod.get("description") or "") or _meta("og:description")

    # Характеристики: таблица / список «Название — значение»
    chars: list[str] = []
    size = ""
    for row in soup.select("tr, dl > div, li"):
        cells = row.select("th, td, dt, dd, span")
        if len(cells) < 2:
            continue
        k = clean_text(cells[0]).strip(" :")
        v = clean_text(cells[1]).strip(" :")
        if not k or not v or len(k) > 40 or len(v) > 60:
            continue
        kl = k.lower()
        if any(w in kl for w in ("размер", "бренд", "новый или", "состояние", "цвет", "size", "brand", "condition", "материал", "страна")):
            chars.append(f"{k}: {v}")
            if ("размер" in kl or "size" in kl) and not size:
                size = v
    params = " · ".join(dict.fromkeys(chars))

    full_text = soup.get_text("\n", strip=True)
    m_cnt = PHOTO_COUNT_RE.search(full_text)
    photo_cnt = int(m_cnt.group(1)) if m_cnt else 0
    found_idx = {int(x) for x in re.findall(rf"/i/{iid}\.(\d+)\.", html or "")} if iid else set()
    if found_idx:
        photo_cnt = max(photo_cnt, max(found_idx) + 1)
    images = full_images(iid, photo_cnt) if iid and photo_cnt else []
    if not images:
        for u in jsonld_images(prod):
            if u not in images:
                images.append(u)
    if not images and _meta("og:image"):
        images = [_meta("og:image")]

    city = ""
    m = re.search(r"(?:Город|Местонахождение|City)\s*[:(]?\s*([А-ЯЁA-Z][^\n:)]{1,30})", full_text)
    if m:
        city = m.group(1).strip()
    seller = ""
    s_node = soup.select_one('a[href*="/user"], a[href*="/seller"], [itemprop="seller"] [itemprop="name"]')
    if s_node is not None:
        seller = clean_text(s_node)
    rating = ""
    m = re.search(r"(?<![\d.])([1-5][.,]\d)(?![\d])", clean_text(s_node.parent) if s_node is not None and s_node.parent else "")
    if m:
        rating = m.group(1).replace(",", ".")

    low_full = full_text.lower()
    if any(w in low_full for w in ("текущая ставка", "сделать ставку", "начальная ставка", "ставок:", "история ставок")):
        deal_type, bids = "auction", 0
        m_b = BIDS_RE.search(low_full)
        if m_b:
            bids = int(m_b.group(1) or m_b.group(2) or 0)
    else:
        deal_type, bids = "fixed", 0
    item = {
        "source": SITE,
        "external_id": iid or url,
        "title": title,
        "description": description,
        "params": params,
        "price": price,
        "url": canonical_item_url(iid) if iid else url.split("?")[0],
        "image_url": images[0] if images else "",
        "images": images[:12],
        "location": city,
        "seller": seller,
        "seller_rating": rating,
        "has_delivery": True,
        "posted_at": "",
        "image_hash": "",
        "deal_type": deal_type,
        "bids": bids,
        "size": size.upper() if size and len(size) <= 8 else "",
        **parse_seller_meta(full_text),
    }
    return enrich_item(item)


def fetch_meshok_item(url: str) -> Optional[dict]:
    """Загружает лот Мешка целиком: все фото в полном размере, описание, характеристики, тип торгов и продавца."""
    iid = item_id_from_url(url)
    target = canonical_item_url(iid) if iid else url
    html = ""
    try:
        resp = fetcher.market_get(
            SITE, target, referer=MESHOK_BASE + "/", ok_markers=OK_MARKERS,
            extra_headers={"Accept-Language": "ru-RU,ru;q=0.9"},
        )
        if resp.status_code == 200:
            html = resp.text
    except BlockedError:
        from app.avito import fetch_urls_via_browser

        pages, _, _ = fetch_urls_via_browser([(target, "лот Мешка")], site=SITE, wait_selector="h1", ok_markers=OK_MARKERS)
        html = pages[0] if pages else ""
    except Exception as e:  # noqa: BLE001
        log.info("Мешок: не удалось загрузить %s: %s", url, e)
        return None
    if not html:
        return None
    return parse_item_html(html, target)
