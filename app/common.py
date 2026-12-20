"""
Общие утилиты для всех площадок (Avito / Юла / Мешок):
  * надёжный парсер цен (Unicode-пробелы, копейки «3500.00 р.», $ / €);
  * единое обогащение карточек (категория, бренд, размер, нюансы, состояние) и фильтр мусора;
  * схлопывание клонов одного продавца (магазины, выкладывающие 10 одинаковых лотов);
  * разбор JSON-LD Product (schema.org), который отдают и Юла, и Мешок.
"""
from __future__ import annotations

import json
import re
import threading
from typing import Optional

from bs4 import BeautifulSoup

from app.matcher import (
    OTHER_ACCESSORY_KEYWORDS,
    assess_condition,
    classify_item_type,
    detect_brand,
    detect_nuances,
    detect_seller_type,
    extract_size,
    fuzzy_brand,
    infer_brand_from_query,
    is_junk_listing,
    kw_in,
    normalize_title_for_clone,
    strip_comparison_mentions,
)

# Все виды пробелов, которыми площадки разделяют разряды: обычный, NBSP, thin, narrow NBSP, medium math (\u205f) и т.д.
_UNICODE_SPACES_RE = re.compile(r"[\s\u00a0\u1680\u2000-\u200b\u202f\u205f\u3000]+")
_KOPECKS_TAIL_RE = re.compile(r"(?<=\d)[.,]\d{1,2}(?!\d)")
_CURRENCY_RE = re.compile(r"(₽|руб\.?|р\.|rub|\$|usd|€|eur)", re.IGNORECASE)

USD_RUB = 92.0
EUR_RUB = 100.0


def make_soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html or "", "lxml")
    except Exception:
        return BeautifulSoup(html or "", "html.parser")


def clean_text(node) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip() if node else ""


def price_from_text(text, max_digits: int = 7) -> Optional[int]:
    """
    Достаёт цену в рублях из строк любых площадок:
      «35 000 ₽», «35\u205f000\u00a0₽», «3500.00 р.», «1 299,50 руб.», «$120», «95 €», «15000».
    Копейки отбрасываются (а не приклеиваются к рублям: 3500.00 != 350000).
    """
    if text is None:
        return None
    if isinstance(text, (int, float)):
        val = int(round(float(text)))
        return val if val > 0 else None
    raw = str(text).strip()
    if not raw:
        return None

    rate = 1.0
    low = raw.lower()
    if "$" in low or "usd" in low:
        rate = USD_RUB
    elif "€" in low or "eur" in low:
        rate = EUR_RUB

    compact = _UNICODE_SPACES_RE.sub("", raw)
    # «12,5 тыс», «15к», «15k» -> тысячи рублей
    mk = re.fullmatch(r"(\d{1,4}(?:[.,]\d{1,2})?)(?:тыс\.?|т\.р\.?|k|к)(?:₽|руб\.?|р\.?)?", compact, re.IGNORECASE)
    if mk:
        val = int(round(float(mk.group(1).replace(",", ".")) * 1000 * rate))
        return val if val > 0 else None
    # Первое число, за которым следует валюта
    m = re.search(r"(\d[\d.,]{0,14})(?=(?:₽|руб|р\.|rub|\$|usd|€|eur))", compact, re.IGNORECASE)
    if not m:
        # Валюта перед числом ($120 / €95)
        m = re.search(r"(?:\$|€|usd|eur)(\d[\d.,]{0,14})", compact, re.IGNORECASE)
    if not m:
        m = re.fullmatch(r"(\d[\d.,]{0,14})", compact)
    if not m:
        digits = re.sub(r"\D", "", compact)
        if digits and len(digits) <= max_digits:
            return int(digits)
        return None

    num = m.group(1).rstrip(".,")
    num = _KOPECKS_TAIL_RE.sub("", num)  # срезаем копейки: «3500.00» -> «3500», «1299,5» -> «1299»
    digits = re.sub(r"\D", "", num)
    if not digits or len(digits) > max_digits:
        return None
    val = int(round(int(digits) * rate))
    return val if val > 0 else None


PRICE_CAP_RUB = 100_000_000  # v5.9: «любая цена» — выше этого считаем опечаткой и границу не ставим
DEFAULT_MIN_PRICE = 300  # пол цены, когда «Цена от» не задана (отсекает «1 ₽»-заглушки); настраивается, 0 = без пола


def _price_num(v) -> int | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        n = int(float(str(v).replace(" ", "").replace("\u00a0", "").replace(",", ".")))
    except (TypeError, ValueError, OverflowError):
        return None
    if n < 0:
        return None
    return n if n <= PRICE_CAP_RUB else None


def junk_price_window(min_price=None, max_price=None) -> tuple[int, int]:
    """
    (порог заглушки, порог аномалии) для фильтра мусора. «Цена от» не задана — как раньше 300 ₽;
    задана явно (даже 0) — порог не выше неё (минимум 1 ₽: «0 ₽ / договорная» — всё равно заглушка).
    """
    lo = _price_num(min_price)
    hi = _price_num(max_price) or 0
    floor = 300 if lo is None else max(1, min(300, lo))
    return floor, max(600_000, hi)


def search_price_bounds(min_price=None, max_price=None, default_min: int | None = None) -> tuple[int, int]:
    """
    v5.9 💰 Любая цена в поиске. → (от, до) в рублях для запроса к площадке, 0 — граница не ставится.
    * «Цена от» задана (в том числе 0 или 50 ₽) — берём как есть, никаких принудительных «минимум 300 ₽»;
    * не задана (None/пусто) — пол из настройки default_min_price (по умолчанию 300, 0 = без пола);
    * «Цена до» — любая; 0/пусто — без потолка; перепутанные местами границы меняются.
    """
    lo = _price_num(min_price)
    hi = _price_num(max_price) or 0
    if lo is None:
        if default_min is None:
            try:
                from app import settings as _settings

                default_min = int(_settings.load_settings().get("default_min_price", DEFAULT_MIN_PRICE) or 0)
            except Exception:  # noqa: BLE001
                default_min = DEFAULT_MIN_PRICE
        lo = max(0, int(default_min or 0))
        if hi and lo >= hi:
            lo = 0  # пол по умолчанию не должен «съесть» узкий потолок пользователя (например, «до 200 ₽»)
    if lo and hi and lo > hi:
        lo, hi = hi, lo
    return lo, hi


def all_prices_in_text(text: str) -> list[int]:
    """Все цены в тексте карточки по порядку (нужно для «новая цена / старая цена»)."""
    out: list[int] = []
    for m in re.finditer(r"\d[\d\s\u00a0\u2009\u202f\u205f.,]{0,14}\s*(?:₽|руб\.?|р\.)", text or ""):
        p = price_from_text(m.group(0))
        if p:
            out.append(p)
    return out


def jsonld_products(soup: BeautifulSoup) -> list[dict]:
    """Возвращает все объекты schema.org Product из <script type="application/ld+json">."""
    found: list[dict] = []

    def _walk(obj):
        if isinstance(obj, dict):
            t = obj.get("@type")
            types = t if isinstance(t, list) else [t]
            if "Product" in types:
                found.append(obj)
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    _walk(v)
        elif isinstance(obj, list):
            for v in obj:
                _walk(v)

    for sc in soup.select('script[type="application/ld+json"]'):
        raw = sc.string or sc.get_text() or ""
        try:
            _walk(json.loads(raw))
        except Exception:
            continue
    return found


def jsonld_offer_price(prod: dict) -> Optional[int]:
    offers = prod.get("offers")
    if isinstance(offers, list):
        offers = offers[0] if offers else None
    if isinstance(offers, dict):
        p = offers.get("price") or offers.get("lowPrice")
        cur = str(offers.get("priceCurrency") or "RUB").upper()
        val = price_from_text(str(p)) if p is not None else None
        if val and cur == "USD":
            val = int(val * USD_RUB)
        elif val and cur == "EUR":
            val = int(val * EUR_RUB)
        return val
    return None


def jsonld_images(prod: dict) -> list[str]:
    img = prod.get("image")
    if isinstance(img, str):
        return [img]
    if isinstance(img, list):
        out = []
        for x in img:
            if isinstance(x, str):
                out.append(x)
            elif isinstance(x, dict) and x.get("url"):
                out.append(str(x["url"]))
        return out
    if isinstance(img, dict) and img.get("url"):
        return [str(img["url"])]
    return []


def enrich_item(item: dict, query: str = "") -> dict:
    """Единое обогащение карточки любой площадки: категория, бренд, размер, нюансы, состояние, тип продавца."""
    title = item.get("title", "") or ""
    desc = item.get("description", "") or ""
    params = item.get("params", "") or ""

    cat = item.get("category_hint") or classify_item_type(title, desc, params)
    if cat not in ("clothing", "footwear"):
        cat = classify_item_type(title, desc, params)
    # v4.1: «похоже на Armani, Versace» / «в стиле Stone Island» в описании — сравнение, а не бренд вещи
    brand_txt = f"{title} {strip_comparison_mentions(desc)} {params}"
    brand = detect_brand(brand_txt) or infer_brand_from_query(brand_txt, query)
    if not brand:
        # v5.6 🔤 бренд с опечаткой в заголовке («Stone Islend», «Moncller») — такую вещь видят немногие
        fb = fuzzy_brand(title)
        if fb:
            brand, item["brand_typo"] = fb[0], fb[1]
    # Ищем конкретный бренд, а в заголовке нет слова «куртка» (например «Raf Simons Archive SS04») —
    # не выбрасываем вещь как 'other'!
    if cat == "other" and brand:
        if not kw_in(title, OTHER_ACCESSORY_KEYWORDS):
            sz_hint = extract_size(title, desc, params)
            if re.match(r"^(?:3[6-9]|4[0-5])(?:\.5)?$", sz_hint):
                cat = "footwear"
            else:
                cat = "clothing"

    try:
        from app.query_intent import detect_kind

        item["kind"] = detect_kind(title, params, desc) or ("footwear" if cat == "footwear" else "")
    except Exception:  # noqa: BLE001
        item.setdefault("kind", "")

    nuances = detect_nuances(title, desc)
    if not item.get("seller_type"):
        item["seller_type"] = detect_seller_type(f"{title} {desc}", item.get("seller") or "", bool(item.get("seller_is_shop")))
    cond = assess_condition(
        title, desc, params, nuances=nuances, price=item.get("price"),
        photos=len(item.get("images") or []), seller_type=item.get("seller_type") or "",
    )

    item["category"] = cat
    item["brand"] = brand
    item["size"] = item.get("size") or extract_size(title, desc, params)
    item["nuances"] = nuances
    item["condition_grade"] = cond["grade"]
    item["condition_score"] = cond["score_10"]
    item.pop("category_hint", None)
    return item


_RU_MONTHS = {
    "январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6, "июл": 7,
    "август": 8, "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12,
}
_SINCE_RE = re.compile(
    r"(?:на\s+(?:авито|юле|мешке|сайте|площадке)|зарегистрирован\w*|с\s+нами)\s+с\s+"
    r"(?:(\d{1,2})\s+)?([а-я]+)?\s*(\d{4})",
    re.IGNORECASE,
)
_REVIEWS_RE = re.compile(r"(\d{1,5})\s+(?:отзыв\w*|оценк\w*)", re.IGNORECASE)
_NO_REVIEWS_RE = re.compile(r"(?:нет\s+отзывов|отзывов\s+(?:пока\s+)?нет|пока\s+нет\s+отзывов)", re.IGNORECASE)


def parse_seller_meta(text: str) -> dict:
    """
    v3.5: «На Авито с марта 2024» / «На сайте с 2019» → seller_since='2024-03';
    «12 отзывов» → seller_reviews=12; «Нет отзывов» → 0. Пустой dict, если ничего не нашли.
    """
    out: dict = {}
    if not text:
        return out
    t = re.sub(r"\s+", " ", str(text)).lower().replace("ё", "е")
    m = _SINCE_RE.search(t)
    if m:
        month = 1
        word = (m.group(2) or "").strip()
        for stem, num in _RU_MONTHS.items():
            if word.startswith(stem) and (stem != "ма" or word.startswith(("май", "мая"))):
                month = num
                break
        out["seller_since"] = f"{int(m.group(3)):04d}-{month:02d}"
    if _NO_REVIEWS_RE.search(t):
        out["seller_reviews"] = 0
    else:
        m = _REVIEWS_RE.search(t)
        if m:
            out["seller_reviews"] = int(m.group(1))
    return out


# v4.0: счётчик ступени 1 антифейк-конвейера за текущий скан (сканы сериализованы общей блокировкой)
_STAGE1_LOCK = threading.Lock()
_STAGE1: dict = {"total": 0, "rules": {}, "examples": []}


# v4.1: почему отсеяно — по площадкам («Мешок: 82 мусора» → цена < 300 ₽ / аксессуар / не тот тип…)
_JUNK_REASONS: dict[str, dict[str, int]] = {}
_STAGE1_RULE_LABELS = {"size_run": "размерный ряд", "china": "под заказ / Китай", "bait": "цена-приманка",
                       "stuffing": "спам брендами", "new_cheap": "«новое» за копейки"}


def _junk_group(reason: str) -> str:
    r = (reason or "").strip()
    if not r:
        return "другое"
    if r.startswith("фейковая/договорная цена"):
        return "цена-заглушка" if "< 300 ₽" not in r else "цена < 300 ₽"
    if r.startswith("реплика/спам"):
        return "реплика / спам-фраза"
    if r.startswith("стоп-слово"):
        return "ваши стоп-слова"
    if r.startswith("продавец в ЧС"):
        return "продавец в ЧС"
    return r.split(" (")[0][:40]


def count_junk_reason(source: str, reason: str) -> None:
    with _STAGE1_LOCK:
        bucket = _JUNK_REASONS.setdefault(source or "avito", {})
        g = _junk_group(reason)
        bucket[g] = bucket.get(g, 0) + 1


def junk_reasons_snapshot(source: str | None = None, top: int = 5) -> dict | list:
    with _STAGE1_LOCK:
        if source is not None:
            items = sorted((_JUNK_REASONS.get(source) or {}).items(), key=lambda kv: -kv[1])[:top]
            return [{"reason": k, "count": v} for k, v in items]
        return {k: dict(v) for k, v in _JUNK_REASONS.items()}


def junk_reasons_reset() -> None:
    with _STAGE1_LOCK:
        _JUNK_REASONS.clear()


def stage1_reset() -> None:
    with _STAGE1_LOCK:
        _STAGE1.update({"total": 0, "rules": {}, "examples": []})
        _JUNK_REASONS.clear()
        _UNRELIABLE.clear()


def stage1_snapshot() -> dict:
    with _STAGE1_LOCK:
        return {"total": _STAGE1["total"], "rules": dict(_STAGE1["rules"]), "examples": list(_STAGE1["examples"])}


def _stage1_count(rule: str, title: str, why: str) -> None:
    with _STAGE1_LOCK:
        _STAGE1["total"] += 1
        _STAGE1["rules"][rule] = _STAGE1["rules"].get(rule, 0) + 1
        if len(_STAGE1["examples"]) < 8:
            _STAGE1["examples"].append(f"{title[:60]} — {why}")


def _antifake_enabled() -> bool:
    try:
        from app import settings

        cfg = settings.load_settings()
        return bool(cfg.get("replica_ai_enabled", True)) and bool(cfg.get("replica_ai_drop", True))
    except Exception:  # noqa: BLE001
        return True


def _cred_cfg() -> dict:
    try:
        from app import settings

        cfg = settings.load_settings()
        return {k: cfg.get(k) for k in ("cred_enabled", "min_photos", "cred_min_score", "vision_ai_hide")}
    except Exception:  # noqa: BLE001
        return {"cred_enabled": True}


# v5.2: счётчик отсеянных как недостоверные (по кодам) — для отчёта скана
_UNRELIABLE: dict[str, int] = {}


def count_unreliable(cred: dict) -> None:
    with _STAGE1_LOCK:
        hard = [i["code"] for i in cred.get("issues") or [] if i["sev"] == "hard"] or ["low_score"]
        _UNRELIABLE[hard[0]] = _UNRELIABLE.get(hard[0], 0) + 1


def unreliable_snapshot(reset: bool = False) -> dict[str, int]:
    with _STAGE1_LOCK:
        snap = dict(_UNRELIABLE)
        if reset:
            _UNRELIABLE.clear()
        return snap


def _hide_resellers() -> bool:
    from app import settings

    try:
        return bool(settings.load_settings().get("hide_resellers", True))
    except Exception:  # noqa: BLE001
        return True


RESELLER_REPEAT_MIN = 3
# v4.5: тексты бейджей, которые парсер мог принять за имя продавца, — по ним продавцов не группируем
_GENERIC_SELLER_NAMES = {
    "частное лицо", "продавец", "пользователь", "компания", "магазин", "документы проверены", "реквизиты проверены",
    "надёжный продавец", "надежный продавец", "нет отзывов", "проверенный продавец", "суперпродавец", "pro",
}


def seller_key(item: dict) -> str:
    sid = str(item.get("seller_id") or "").strip().lower()
    if sid:
        return f"{item.get('source') or ''}:id:{sid}"
    name = re.sub(r"\s+", " ", str(item.get("seller") or "").strip().lower())
    if len(name) < 2 or name in _GENERIC_SELLER_NAMES or re.fullmatch(r"[\d\s.,★()]+", name) or "отзыв" in name:
        return ""
    return f"{item.get('source') or ''}:n:{name}"


def reseller_reason(item: dict, repeats: int = 0) -> str:
    """v4.4: причина считать продавца перекупом/магазином ('' — частник)."""
    if item.get("seller_is_shop"):
        return "магазин на площадке"
    # 3+ лота одного продавца в выдаче — перекуп (частник с «разбором гардероба» — только с 5+)
    if repeats >= RESELLER_REPEAT_MIN + (2 if (item.get("seller_type") or "") == "private" else 0):
        return f"{repeats} объявл. одного продавца в выдаче"
    if (item.get("seller_type") or "") == "shop":
        return "текст/имя магазина или перекупа"
    return ""


def deep_reseller_reason(item: dict) -> str:
    """v4.4: перекуп по данным догруженной карточки и профиля продавца ('' — похоже на частника)."""
    from app.seller_trust import nick_markers

    def _i(k):
        try:
            v = int(item.get(k))
            return v if v >= 0 else None
        except (TypeError, ValueError):
            return None

    base = reseller_reason(item)
    if base:
        return base
    new_ads, active, household = _i("seller_new_ads"), _i("seller_active_ads"), _i("seller_household")
    # v5.0: Hidden Gem (бренд с ошибкой/сленгом) — порог мягче: незнающий продавец часто «разбирает всё подряд»
    from app import hunter

    hc = hunter.hcfg()
    gem = bool(hc.get("hunter_enabled", True)) and bool(hunter.gem_hit(item))
    if new_ads is not None and new_ads > (18 if gem else 12):
        return f"{new_ads} объявлений «новое» в профиле"
    if active is not None and active > (60 if gem else 40) and not household:
        return f"{active} активных объявлений в профиле"
    # v5.0, этап 4: концентрация бренда/категории. > N — флаг «Перекуп/Магазин» (скрыт из «Жира», не удаляется);
    # > 2N без бытовых вещей — однозначно магазин, отсеиваем
    if hc.get("hunter_enabled", True):
        lim = int(hc.get("hunter_profile_same_max", 5)) * 2
        b_ads, c_ads = _i("seller_brand_ads"), _i("seller_cat_ads")
        if not household and ((b_ads or 0) > lim or (c_ads or 0) > lim):
            return f"в профиле {max(b_ads or 0, c_ads or 0)} объявл. одного бренда/вида вещи"
    marks = nick_markers(item.get("seller") or "")
    if marks:
        return "ник байера: " + ", ".join(marks[:2])
    return ""


def enrich_and_filter(
    cards_in: list[dict],
    query: str = "",
    exclude_keywords: str = "",
    item_type: str = "both",
    strict_junk: bool = True,
    blocked_sellers: list[str] | None = None,
    antifake: bool | None = None,
    min_price=None,
    max_price=None,
) -> tuple[list[dict], int]:
    """
    Обогащает карточки и отсекает мусор/реплики/аксессуары/не тот тип. Возвращает (чистые, отсеяно).
    v4.0: ступень 1 антифейк-конвейера (размерные ряды, цены-приманки, спам брендами) + ЧС продавцов из blacklist.json.
    v5.9 💰: min_price / max_price — коридор цены из поиска. Явное «от 50 ₽» опускает порог заглушек (300 ₽) до 50,
    «до 2 000 000 ₽» поднимает порог «аномальной цены» — иначе фильтр мусора молча съедал то, что человек сам просил.
    """
    junk_floor, junk_ceiling = junk_price_window(min_price, max_price)
    from app import blacklist, credibility, hunter
    from app.replica_ai import stage1_check

    cred_cfg = _cred_cfg()

    if antifake is None:
        antifake = _antifake_enabled()
    allow_kids = "детск" in (query or "").lower()
    item_type = (item_type or "both").lower()
    # v5.4: item_type="all" — ищут очки / аксессуары: сумки, рюкзаки, кепки, ремни, очки проходят (носки, бельё,
    # бижутерия, часы и зонты — по-прежнему мусор)
    from app.query_intent import accessory_ok
    clean_out: list[dict] = []
    soft_rejects: list[dict] = []  # не тот тип / не одежда-обувь, но НЕ мусор и НЕ реплика
    junk_cnt = 0
    hide_resellers = _hide_resellers()
    # v4.4: сколько объявлений у каждого продавца в этой выдаче (3+ — перекуп с ассортиментом)
    seller_counts: dict[str, int] = {}
    seen_ids: set[str] = set()
    for item in cards_in:
        k = seller_key(item)
        eid = f"{item.get('source')}:{item.get('external_id') or item.get('url')}"
        if k and eid not in seen_ids:
            seller_counts[k] = seller_counts.get(k, 0) + 1
        seen_ids.add(eid)
    # v4.5: предохранители от ошибок парсинга — один «продавец» на 40 %+ выдачи или «магазин» у 60 %+ лотов —
    # это не перекупы, а неверно прочитанное поле: такие признаки игнорируем, а не выкидываем всю выдачу
    n_ids = len(seen_ids)
    if n_ids >= 10:
        seller_counts = {k: v for k, v in seller_counts.items() if v < max(5, n_ids * 0.4)}
        shop_flags = sum(1 for it in cards_in if it.get("seller_is_shop"))
        if shop_flags >= n_ids * 0.6:
            for it in cards_in:
                it["seller_is_shop"] = False
    for item in cards_in:
        enrich_item(item, query)
        reps = seller_counts.get(seller_key(item), 0)
        if reps:
            item["seller_listings_in_scan"] = reps
        if reps >= RESELLER_REPEAT_MIN and (item.get("seller_type") or "") != "private":
            item["seller_type"] = "shop"
        acc_wanted = item_type == "all" and item.get("category") == "other" and accessory_ok(item.get("title") or "")
        junk, _reason = is_junk_listing(
            item,
            extra_exclude=exclude_keywords,
            allow_kids=allow_kids,
            strict_clothing_footwear=strict_junk and not acc_wanted,
            blocked_sellers=blocked_sellers,
            price_floor=junk_floor,
            price_ceiling=junk_ceiling,
        )
        if junk:
            junk_cnt += 1
            count_junk_reason(item.get("source") or "", _reason)
            # v4.0: старые «мусорные» правила про реплики тоже показываем как ступень 1 конвейера
            r = (_reason or "").lower()
            if "размерный ряд" in r:
                _stage1_count("size_run", item.get("title") or "", _reason)
            elif "под заказ" in r or "китай" in r or "китая" in r:
                _stage1_count("china", item.get("title") or "", _reason)
            elif "реплик" in r or "копи" in r or "люкс" in r:
                _stage1_count("replica_words", item.get("title") or "", _reason)
            continue
        # v5.0 🎯 Smart Hunter, этап 2 — фильтр на лету: «только деталь», размерная сетка, эмодзи-спам,
        # цена магазина у «Новое» (…99/…49/…90)
        hk, hwhy = hunter.prefilter(item)
        if hk:
            junk_cnt += 1
            hunter.count(hk)
            count_junk_reason(item.get("source") or "", "Smart Hunter: " + hwhy)
            continue
        if blacklist.is_blocked(item):
            junk_cnt += 1
            count_junk_reason(item.get("source") or "", "продавец в ЧС")
            continue
        if hide_resellers:
            rr = reseller_reason(item, reps)
            if rr:
                junk_cnt += 1
                count_junk_reason(item.get("source") or "", "перекуп/магазин: " + rr)
                continue
        if cred_cfg.get("cred_enabled", True):
            # v5.2 🧾 достоверность по выдаче: приманка ценой, «продано», «фото не мои», предоплата на карту,
            # точно известное число фото < минимума (одна обложка в выдаче не считается — проверим после догрузки)
            cr = credibility.check(item, cred_cfg)
            if cr["reject"]:
                junk_cnt += 1
                count_junk_reason(item.get("source") or "", credibility.short(cr))
                count_unreliable(cr)
                continue
        if antifake:
            s1 = stage1_check(item)
            if s1["hit"]:
                _stage1_count(s1["rule"], item.get("title") or "", s1["text"])
                count_junk_reason(item.get("source") or "", "антифейк: " + _STAGE1_RULE_LABELS.get(s1["rule"], s1["rule"]))
                junk_cnt += 1
                continue
        cat = item.get("category")
        if (
            (item_type == "clothing" and cat != "clothing")
            or (item_type == "footwear" and cat != "footwear")
            or (item_type == "both" and cat not in ("clothing", "footwear"))
            or (item_type == "all" and cat not in ("clothing", "footwear") and not acc_wanted)
        ):
            soft_rejects.append(item)
            continue
        clean_out.append(item)
    if clean_out:
        for it in soft_rejects:
            count_junk_reason(it.get("source") or "", "не тот тип вещи / не одежда")
    if not clean_out and soft_rejects:
        # v3.6: по запросу не нашлось вещей нужного типа — раньше скан возвращал пустоту.
        # Теперь отдаём ближайшие совпадения (без мусора и реплик) с пометкой relaxed_match.
        # v4.4: только одежда/обувь — аксессуары, бельё и товары для дома в «ближайшие» больше не попадают
        # (аксессуар — только если его и искали: «stone island сумка»)
        want_acc = kw_in(query or "", OTHER_ACCESSORY_KEYWORDS)
        relaxed = [it for it in soft_rejects if it.get("category") in ("clothing", "footwear") or want_acc]
        for it in soft_rejects:
            if it not in relaxed:
                count_junk_reason(it.get("source") or "", "не тот тип вещи / не одежда")
        for it in relaxed:
            it["relaxed_match"] = True
        return relaxed, junk_cnt + len(soft_rejects) - len(relaxed)
    return clean_out, junk_cnt + len(soft_rejects)


def dedup_by_id(cards: list[dict]) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for c in cards:
        key = f"{c.get('source', '')}:{c.get('external_id') or c.get('url') or ''}"
        if key.endswith(":") or key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out


def collapse_clones(items: list[dict]) -> tuple[list[dict], int]:
    """
    Схлопывает клоны: один продавец выложил несколько одинаковых лотов (типичный магазин/реплики).
    Оставляет самый дешёвый, помечает clone_count. Возвращает (список, сколько схлопнуто).
    """
    groups: dict[tuple, list[dict]] = {}
    order: list[tuple] = []
    for it in items:
        seller = (it.get("seller") or "").strip().lower()
        norm_t = normalize_title_for_clone(it.get("title") or "")
        if not seller or not norm_t:
            key = ("__uniq__", it.get("source"), it.get("external_id") or it.get("url"))
        else:
            key = (it.get("source"), seller, norm_t)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(it)

    out: list[dict] = []
    collapsed = 0
    # Сколько разных лотов одного бренда у продавца в этом скане (признак магазина)
    seller_brand_counts: dict[tuple, int] = {}
    for it in items:
        s = (it.get("seller") or "").strip().lower()
        if s and it.get("brand"):
            k = (it.get("source"), s, it.get("brand"))
            seller_brand_counts[k] = seller_brand_counts.get(k, 0) + 1

    for key in order:
        grp = groups[key]
        best = min(grp, key=lambda x: (x.get("price") or 10**9))
        best["clone_count"] = len(grp)
        collapsed += len(grp) - 1
        s = (best.get("seller") or "").strip().lower()
        if s and best.get("brand"):
            best["seller_brand_lots"] = seller_brand_counts.get((best.get("source"), s, best.get("brand")), 1)
        out.append(best)
    return out, collapsed
