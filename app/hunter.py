"""
v5.0 · Smart Hunter — 5-этапный алгоритм поиска и ранжирования лотов.

  Этап 1. Матрица запросов: 🎯 «Свежий улов» (сначала новые + коридор 0.15–0.65 медианы бренда),
          💎 «Опечатки и сленг» (стон айленд, арктерикс, кархарт…), ❄ «Несезонный арбитраж» (20 % бюджета).
  Этап 2. Фильтр на лету (до записи в БД): «только деталь / деталь без вещи», размерная сетка, эмодзи-спам,
          цены магазина (…99 / …49 / …90 у «Новое»); гео-арбитраж — приоритет лотам с доставкой из регионов.
  Этап 3. Умная очередь догрузки: Enrichment = Profit × Liquidity + Uninformed − Risk (+ гео).
  Этап 4. Антифрод продавца после догрузки (seller_trust.compute_trust): концентрация бренда/категории в профиле,
          «бытовой профиль», короткое описание = слив, замеры по пунктам = реселлер.
  Этап 5. Динамическая цена: средняя 5 самых дешёвых предложений бренд + вид вещи в базе → ⚡ Мгновенный выкуп,
          для ⚡ с доверием ≥ 65 — осмотр фото / ИИ-зрение и сразу Telegram с «Цена + Доставка = Итого» и шаблоном.

Модуль без сетевых вызовов и без импорта db на верхнем уровне (db импортирует его лениво).
Все веса — в config.HUNTER_DEFAULTS, меняются в Настройках («🎯 Smart Hunter v5»).
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable

from app.config import (
    BRAND_EST_RESALE,
    HIDDEN_GEM_TYPOS,
    HUNTER_DEFAULTS,
    HUNTER_HYPE_BRANDS,
    NICHE_ARCHIVE_BRANDS,
    OFFSEASON_KINDS,
)

log = logging.getLogger("hunter")

# ---------------------------------------------------------------------------
# Настройки (кэш 3 с — compute_trust / гидратация зовут часто)
# ---------------------------------------------------------------------------
_CFG_CACHE: list = [0.0, None]


def hcfg(cfg: dict | None = None) -> dict:
    """Веса Smart Hunter: значения из настроек поверх HUNTER_DEFAULTS."""
    if cfg is None:
        now = time.time()
        if _CFG_CACHE[1] is not None and now - _CFG_CACHE[0] < 3.0:
            cfg = _CFG_CACHE[1]
        else:
            try:
                from app import settings

                cfg = settings.load_settings()
            except Exception:  # noqa: BLE001
                cfg = {}
            _CFG_CACHE[0], _CFG_CACHE[1] = now, cfg
    out = dict(HUNTER_DEFAULTS)
    for k in HUNTER_DEFAULTS:
        if k in cfg and cfg[k] is not None:
            out[k] = cfg[k]
    return out


def reset_cfg_cache() -> None:
    _CFG_CACHE[0], _CFG_CACHE[1] = 0.0, None


# ---------------------------------------------------------------------------
# Статистика сработавших триггеров (для лога скана и отчёта в UI)
# ---------------------------------------------------------------------------
TRIGGER_LABELS = {
    "plan_fresh": "🎯 Свежий улов (страниц)",
    "plan_main": "🔎 Основной поиск (страниц)",
    "plan_gems": "💎 Опечатки/сленг (страниц)",
    "plan_offseason": "❄ Несезон (страниц)",
    "plan_bonus": "⛏ Дожим (страниц)",
    "gems": "💎 Hidden Gems",
    "household": "🏠 Бытовой профиль",
    "instant": "⚡ Мгновенный выкуп",
    "instant_tg": "📲 ⚡ в Telegram",
    "instant_vision": "👁️ ⚡ на ИИ-осмотр",
    "arbitrage": "❄ Арбитраж",
    "geo": "📍 Гео-арбитраж",
    "uninformed": "🙈 Незнающий продавец",
    "sliv": "🧾 Слив (короткое описание)",
    "reseller_desc": "📏 Замеры по пунктам (реселлер)",
    "reseller_profile": "🏪 Перекуп по профилю",
    "risk": "⚠️ «Новое» за копейки без чека",
    "pf_parts": "✂️ Только деталь / без вещи",
    "pf_size_grid": "📐 Размерная сетка",
    "pf_emoji": "💥 Эмодзи-спам",
    "pf_retail_price": "🏷 Цена магазина у «Новое»",
}
_STATS: dict[str, int] = {}
_STATS_LOCK = threading.Lock()


def count(key: str, n: int = 1) -> None:
    if n:
        with _STATS_LOCK:
            _STATS[key] = _STATS.get(key, 0) + int(n)


def stats_reset() -> None:
    with _STATS_LOCK:
        _STATS.clear()


def stats_snapshot() -> dict:
    with _STATS_LOCK:
        return dict(_STATS)


def stats_text(st: dict | None = None) -> str:
    st = stats_snapshot() if st is None else st
    parts = [f"{TRIGGER_LABELS.get(k, k)}: {v}" for k, v in st.items() if v and not k.startswith("plan_")]
    return " · ".join(parts)


# ---------------------------------------------------------------------------
# Общие помощники
# ---------------------------------------------------------------------------
def _n(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "").lower().replace("ё", "е")).strip()


def _detect_brand(text: str) -> str:
    from app.matcher import detect_brand

    return detect_brand(text)


def _subtype_mult(text: str, category: str = "") -> float:
    try:
        from app.matcher import _item_subtype_multiplier

        return float(_item_subtype_multiplier(text, category) or 1.0)
    except Exception:  # noqa: BLE001
        return 1.0


def _has_type_word(q: str) -> bool:
    from app.matcher import CLOTHING_KEYWORDS, FOOTWEAR_KEYWORDS, kw_in

    return kw_in(q, CLOTHING_KEYWORDS) or kw_in(q, FOOTWEAR_KEYWORDS)


def brand_median(query: str) -> tuple[str, int | None]:
    """Бренд запроса и «медиана» рынка (база бренда × вид вещи из запроса, если он указан)."""
    q = (query or "").strip()
    if not q or "," in q:
        return "", None
    b = _detect_brand(q)
    # v5.9 📚 модель из большой базы («Rick Owens Geobasket», «нупси», «Nike Dunk Low») — её цена б/у точнее
    # средней цены бренда: коридор «зоны сделок» строится от неё
    try:
        from app import catalog

        hit = catalog.model_hits(q, b, limit=1) if b else catalog.model_hits(q, limit=1)
        if hit and hit[0][1].lo and hit[0][1].hi:
            return b or hit[0][0], catalog.band_mid(hit[0][1].lo, hit[0][1].hi)
    except Exception:  # noqa: BLE001 — справочник не должен ломать планировщик
        pass
    base = BRAND_EST_RESALE.get(b) if b else None
    if not base:
        return b, None
    mult = _subtype_mult(q) if _has_type_word(q) else 1.0
    return b, int(round(base * mult / 100.0) * 100)


def season_key(month: int | None = None) -> str:
    if month is None:
        from app.season import current_month

        month = current_month()
    return {12: "winter", 1: "winter", 2: "winter", 3: "spring", 4: "spring", 5: "spring",
            6: "summer", 7: "summer", 8: "summer"}.get(int(month), "autumn")


def gem_queries(brand: str, n: int = 1) -> list[str]:
    return list(HIDDEN_GEM_TYPOS.get(brand, ()))[: max(0, int(n))]


def _r500(v: float) -> int:
    return int(round(v / 100.0) * 100)


# ---------------------------------------------------------------------------
# ЭТАП 1 · Матрица запросов
# ---------------------------------------------------------------------------
def _strip_page(label: str) -> str:
    return re.sub(r"\s*\(стр\.\s*\d+\)\s*$", "", label or "")


def stream_key(label: str) -> str:
    """Поток выдачи (один и тот же запрос + коридор цены) — по нему видно, что выдача кончилась."""
    return _strip_page(label)


def build_plan(
    queries: list[str],
    *,
    pages: int,
    build: Callable[..., str],
    cap: Callable[[str, int | None], int | None],
    min_price: int | None = None,
    max_price: int | None = None,
    item_type: str = "both",
    mode: str = "normal",
    cfg: dict | None = None,
    step: int = 0,
    month: int | None = None,
    bonus_out: list | None = None,
) -> list[tuple[str, str]]:
    """
    Возвращает [(url, подпись)] — обязательные страницы скана в порядке приоритета. В bonus_out (если передан)
    дописываются страницы «⛏ Дожима»: их площадка грузит, пока остаётся время скана (глубокие страницы, другие
    опечатки, «народные» описания без бренда, другие несезонные виды).
    build(q, page, pmin, pmax, fresh=False) строит URL поиска (fresh=True — строго «сначала новые»),
    cap(q, max_price) — умный потолок цены (v4.5). Режим "sniper" — только «Свежий улов» по 1 странице.

    v5.1: цена бренда делится на НЕпересекающиеся полосы — 🎯 зона сделок (15–65 % медианы), верх (65 % → потолок)
    и 💸 низ (до 15 %). Раньше основной поиск и «свежие» шли по одной сортировке и наполовину дублировали друг друга.
    """
    hc = hcfg(cfg)
    pages = max(1, int(pages or 1))
    queries = [q for q in queries if q.strip()]
    n = len(queries)
    if not n:
        return []
    per_main = pages if n == 1 else min(pages, 2)

    def _finish(base: list[tuple[str, str]], extra: list[tuple[str, str]]) -> list[tuple[str, str]]:
        seen_l = {lbl for _u, lbl in base}
        if bonus_out is not None:
            for u, lbl in extra:
                if lbl not in seen_l:
                    seen_l.add(lbl)
                    bonus_out.append((u, lbl))
        return base

    def full_range(q: str, pg: int) -> tuple[str, str]:
        return build(q, pg, min_price, cap(q, max_price)), f"{q} (стр. {pg})"

    if not hc.get("hunter_enabled", True):
        max_urls = max(6, pages) if n == 1 else 8
        rows = [full_range(q, pg) for q in queries for pg in range(1, per_main + 1)]
        deep = [full_range(q, pg) for pg in range(per_main + 1, 6) for q in queries]
        return _finish(rows[:max_urls], rows[max_urls:] + deep)

    lo, hi = float(hc["hunter_fresh_lo"]), float(hc["hunter_fresh_hi"])
    brands = [(q, *brand_median(q)) for q in queries]
    fresh_on = bool(hc.get("hunter_fresh", True))

    def corridor(med: int) -> tuple[int | None, int | None]:
        pmin = max(int(min_price or 0), _r500(med * lo)) or None
        pmax = _r500(med * hi)
        if max_price and int(max_price) > 0:
            pmax = min(pmax, int(max_price))
        if pmin and pmax and pmin >= pmax:
            pmin = None
        return pmin, pmax

    # потоки по каждому запросу: S — 🎯 зона сделок, H — верх, L — 💸 низ, M — весь диапазон (бренд без медианы)
    streams: dict[str, dict[str, list[tuple[str, str]]]] = {}
    for q, _b, med in brands:
        st: dict[str, list[tuple[str, str]]] = {"S": [], "H": [], "L": [], "M": []}
        if med and fresh_on:
            s_lo, s_hi = corridor(med)
            st["S"] = [(build(q, pg, s_lo, s_hi, fresh=True), f"🎯 {q} {s_lo or 0}–{s_hi} ₽ (стр. {pg})") for pg in range(1, 7)]
            top = cap(q, max_price)
            if s_hi and (top is None or top > s_hi * 1.15):
                rng = f"{s_hi}–{top} ₽" if top else f"от {s_hi} ₽"
                st["H"] = [(build(q, pg, s_hi, top), f"{q} {rng} (стр. {pg})") for pg in range(1, 6)]
            floor = int(min_price or 0)
            if s_lo and s_lo > floor + 300:
                st["L"] = [(build(q, pg, min_price, s_lo), f"💸 {q} до {s_lo} ₽ (стр. {pg})") for pg in range(1, 3)]
        else:
            st["M"] = [full_range(q, pg) for pg in range(1, 6)]
        streams[q] = st

    if mode == "sniper":
        out = []
        for q in queries:
            st = streams[q]
            out += st["S"][:1] or st["M"][:1] or [(build(q, 1, min_price, max_price), f"{q} (стр. 1)")]
        count("plan_fresh", len(out))
        return out

    gems: list[tuple[str, str]] = []
    gems_more: list[tuple[str, str]] = []
    if hc.get("hunter_gems", True) and int(hc["hunter_gems_per_brand"]) > 0:
        seen = {q.lower() for q in queries}
        for bi, (q, b, _med) in enumerate(brands[:3]):
            took = 0
            for t in gem_queries(b, 4):
                if item_type == "footwear" and not _has_type_word(t):
                    t = f"{t} кроссовки"  # опечатка бренда без вида вещи принесла бы одежду — её всё равно отсеет тип
                if t.lower() in seen:
                    continue
                seen.add(t.lower())
                row = (build(t, 1, min_price, cap(t, max_price) or cap(q, max_price)), f"💎 {t} (стр. 1)")
                if bi < 2 and took < int(hc["hunter_gems_per_brand"]) and len(gems) < 2:
                    gems.append(row)
                else:
                    gems_more.append(row)
                took += 1
            # «народные» описания без бренда (C.P. Company → «кофта с очками»): незнающие продавцы — только в дожим
            if item_type != "footwear":
                from app.config import folk_queries_for

                for fq in folk_queries_for(q)[:2]:
                    if fq.lower() in seen:
                        continue
                    seen.add(fq.lower())
                    gems_more.append((build(fq, 1, min_price, cap(q, max_price)), f"💎 {fq} (стр. 1)"))

    off: list[tuple[str, str]] = []
    off_more: list[tuple[str, str]] = []
    share = float(hc["hunter_offseason_share"])
    if hc.get("hunter_offseason", True) and share > 0 and item_type != "footwear":
        kinds = OFFSEASON_KINDS.get(season_key(month), ())
        base_est = sum(1 + min(per_main, 2) for _ in queries) + len(gems)
        k = max(1, int(round(base_est * share / max(0.01, 1 - share))))
        cand: list[tuple[str, str]] = []
        for q, b, _med in brands:
            if b and BRAND_EST_RESALE.get(b) and b not in [x[1] for x in cand]:
                cand.append((q if not _has_type_word(q) else b, b))
        for i, (q, b) in enumerate(cand):
            if not kinds:
                break
            for j in range(2):
                kind = kinds[(step + i + j) % len(kinds)]
                med_k = BRAND_EST_RESALE[b] * _subtype_mult(kind)
                pmax = _r500(med_k * (1.0 - float(hc["hunter_offseason_discount"])))
                if max_price and int(max_price) > 0:
                    pmax = min(pmax, int(max_price))
                pmin = max(int(min_price or 0), _r500(med_k * lo)) or None
                if pmin and pmin >= pmax:
                    pmin = None
                row = (build(f"{q} {kind}", 1, pmin, pmax, fresh=True), f"❄ {q} {kind} ≤{pmax} ₽ (стр. 1)")
                if j == 0 and i < k:
                    off.append(row)
                elif row[1] not in [x[1] for x in off + off_more]:
                    off_more.append(row)

    def layer(kind: str, pg: int) -> list[tuple[str, str]]:
        return [streams[q][kind][pg - 1] for q in queries if len(streams[q][kind]) >= pg]

    def first(pg: int) -> list[tuple[str, str]]:
        # одна «главная» страница на запрос: 🎯 зона сделок или весь диапазон
        return [(streams[q]["S"] or streams[q]["M"])[pg - 1] for q in queries
                if len(streams[q]["S"] or streams[q]["M"]) >= pg]

    if n == 1:
        # один запрос: зона сделок + низ + верх, опечатки, несезон, потом глубина зоны сделок и верха
        ordered = first(1) + layer("H", 1) + gems + off + layer("L", 1) + first(2)
        for pg in range(2, per_main + 1):
            ordered += first(pg + 1) + layer("H", pg)
        budget = len(ordered)
    else:
        ordered = first(1) + layer("H", 1) + gems + off + layer("L", 1)
        for pg in range(2, per_main + 1):
            ordered += first(pg) + layer("H", pg)
        budget = 14
    base = ordered[:budget]
    # ⛏ дожим: сначала глубже по зоне сделок, потом опечатки / народные, верх, низ, другие несезонные виды
    rest = ordered[budget:]
    for pg in range(2, 7):
        rest += first(pg)
        if pg == 2:
            rest += gems_more
        if pg <= 5:
            rest += layer("H", pg)
        if pg == 2:
            rest += layer("L", 2) + off_more
    count("plan_fresh", sum(1 for _u, lbl in base if lbl.startswith("🎯")))
    count("plan_gems", sum(1 for _u, lbl in base if lbl.startswith("💎")))
    count("plan_offseason", sum(1 for _u, lbl in base if lbl.startswith("❄")))
    count("plan_main", sum(1 for _u, lbl in base if lbl[:1] not in "🎯💎❄"))
    return _finish(base, rest)


# ---------------------------------------------------------------------------
# ЭТАП 2 · Фильтр на лету (до записи в БД)
# ---------------------------------------------------------------------------
_PART = r"(?:коробк\w*|бирк\w*|патч\w*|нашивк\w*|шеврон\w*|компас\w*|бегун\w*|пыльник\w*|шнурк\w*|стельк\w*|пакет\w*|чек)"
_WHOLE = r"(?:вещи|кофты|куртки|худи|свитшота|толстовки|пуховика|ветровки|кроссовок|кед|ботинок|обуви|пары|джинс\w*|штанов|футболки)"
_PARTS_ONLY_TITLE_RE = re.compile(r"(?<![а-я])только\s+" + _PART + r"(?![а-я])")
_PARTS_ONLY_DESC_RE = re.compile(
    r"(?<![а-я])(?:" + _PART + r"\s+без\s+(?:самой\s+)?" + _WHOLE + r"|без\s+самой\s+(?:вещи|пары|обуви)|"
    r"продаю\s+только\s+" + _PART + r"|(?:вещь|пара|кофта|куртка|кроссовки)\s+(?:не\s+продается|не\s+продаётся|продана))(?![а-я])"
)
_LETTER = r"(?:xxxs|xxs|xs|s|m|l|xl|xxl|xxxl|2xl|3xl|4xl)"
_LETTER_GRID_RE = re.compile(r"(?<![a-zа-я0-9])" + _LETTER + r"(?:\s*[,/;|]\s*|\s+)" + _LETTER
                             + r"(?:(?:\s*[,/;|]\s*|\s+)" + _LETTER + r")+(?![a-zа-я0-9])")
_NUM_RANGE_RE = re.compile(r"(?<![\d.,])(\d{2})\s*[-–—]\s*(\d{2})(?![\d.,])(?!\s*(?:см|cm|кг|лет|год|мм|%|₽|р\b|руб|тыс|000))")
_NUM_LIST_RE = re.compile(r"(?<![\d.,])(\d{2})(?:\s*[,/;]\s*(\d{2})){3,}(?![\d.,])")
_ALL_SIZES_RE = re.compile(r"все\s+размеры|любой\s+размер|размеры\s+в\s+наличии|в\s+наличии\s+размеры|размерн\w+\s+ряд|размерн\w+\s+сетк")
_EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF\U0001F000-\U0001F2FF]")
_NEW_RE = re.compile(r"(?<![а-я])(?:нов(?:ое|ый|ая|ые|ых)|с\s+бирк\w*|в\s+упаковке|nwt|bnwt|deadstock)(?![а-я])")
_NEW_PARAM_RE = re.compile(r"состояние\W{0,3}нов|(?<![а-я])новое(?![а-я])|новый\s+с\s+бирк|новое\s+с\s+бирк")


def size_grid_hit(title: str, snippet: str = "") -> str:
    """Размерная сетка магазина в заголовке/сниппете: «S, M, L», «46-54», «36-45», «все размеры»."""
    for raw in (title or "", snippet or ""):
        t = _n(raw)
        if not t:
            continue
        if _ALL_SIZES_RE.search(t):
            return "«все размеры»"
        m = _LETTER_GRID_RE.search(t)
        if m and len(set(re.findall(_LETTER, m.group(0)))) >= 3:
            return "буквенная сетка " + m.group(0).upper()
        for m in _NUM_RANGE_RE.finditer(t):
            a, b = int(m.group(1)), int(m.group(2))
            if 40 <= a < b <= 64 and a % 2 == 0 and b % 2 == 0 and b - a >= 6:
                return f"сетка одежды {a}-{b}"
            if 34 <= a < b <= 48 and b - a >= 4 and not (a % 2 == 0 and b % 2 == 0 and a >= 40):
                return f"сетка обуви {a}-{b}"
        m = _NUM_LIST_RE.search(t)
        if m:
            nums = [int(x) for x in re.findall(r"\d{2}", m.group(0))]
            if all(34 <= x <= 64 for x in nums) and len(set(nums)) >= 4:
                return "список размеров " + ", ".join(map(str, nums[:5]))
    return ""


def emoji_count(title: str) -> int:
    return len(_EMOJI_RE.findall(title or ""))


def is_new_item(item: dict) -> bool:
    if (item.get("condition_grade") or "") == "new_tag":
        return True
    t = _n(item.get("title"))
    p = _n(item.get("params"))
    return bool(_NEW_RE.search(t) or _NEW_PARAM_RE.search(p))


def retail_price_hit(price) -> str:
    try:
        p = int(price or 0)
    except (TypeError, ValueError):
        return ""
    if p < 1000:
        return ""
    tail = p % 100
    if tail in (99, 49, 90):
        return f"…{tail:02d}"
    return ""


def prefilter(item: dict, cfg: dict | None = None) -> tuple[str, str]:
    """('ключ_триггера', 'причина') — лот отсеивается до записи в БД; ('', '') — пропускаем."""
    hc = hcfg(cfg)
    if not hc.get("hunter_enabled", True):
        return "", ""
    title = item.get("title") or ""
    desc = item.get("description") or ""
    t, d = _n(title), _n(desc)
    if _PARTS_ONLY_TITLE_RE.search(t) or _PARTS_ONLY_DESC_RE.search(f"{t} {d}"):
        return "pf_parts", "только деталь / деталь без самой вещи"
    g = size_grid_hit(title, desc[:400])
    if g:
        return "pf_size_grid", f"размерная сетка магазина ({g})"
    if emoji_count(title) > int(hc["hunter_emoji_max"]):
        return "pf_emoji", f"эмодзи-спам в заголовке ({emoji_count(title)})"
    if hc.get("hunter_retail_price_filter", True) and is_new_item(item):
        tail = retail_price_hit(item.get("price"))
        if tail:
            return "pf_retail_price", f"«Новое» с ценой магазина ({item.get('price')} ₽, {tail})"
    return "", ""


_BIG_CITY_RE = re.compile(
    r"москв|санкт|петербург|спб|московск|ленинградск|химки|балаших|подольск|мытищ|королев|люберц|красногорск|"
    r"одинцов|пушкино|колпин|гатчин|всеволожск|кудрово|мурино|зеленоград|реутов|долгопрудн|видное|котельник|"
    r"лобня|домодедов|раменск|щелков|electrostal|электросталь|сестрорецк|петергоф|пушкин(?![а-я])"
)


def regional_delivery(item: dict) -> bool:
    """Гео-арбитраж: лот с доставкой не из Москвы/СПб и их областей."""
    loc = _n(item.get("location"))
    return bool(item.get("has_delivery")) and len(loc) >= 3 and not _BIG_CITY_RE.search(loc)


# ---------------------------------------------------------------------------
# ЭТАП 3 · Очередь догрузки
# ---------------------------------------------------------------------------
UNINFORMED_MARKERS = (
    "вещи мужа", "вещь мужа", "муж не носит", "мужу мала", "мужу мал", "вещи сына", "вещь сына", "сыну мала", "сыну мал",
    "сын вырос", "вещи брата", "вещи отца", "вещи папы", "разбираю гардероб", "разбор гардероба", "разбираю шкаф",
    "разбор шкафа", "освобождаю шкаф", "стала мала", "стал мал", "стали малы", "мала стала", "мал стал", "не подошла",
    "не подошел", "не подошли", "подарили", "не ношу", "не пригодил", "после переезда", "осталось от", "не разбираюсь",
    "не знаю оригинал", "оригинал или нет не знаю", "не знаю фирму", "фирму не знаю", "отдаю за символ", "за ненадобностью",
    "купили не тот размер", "покупала мужу", "покупала сыну", "брал себе", "лежит без дела",
)
_PRO_RE = re.compile(
    r"оригинал\s*100|100\s*%\s*оригинал|в\s+наличии|отправк\w*|доставк\w*\s+по|замер\w*|размерн\w+\s+сетк\w*|артикул|"
    r"коллекци\w*|(?<![a-z])(?:ss|fw|aw)\s?\d{2}(?![0-9])|legit|легит|poizon|пойзон|качеств\w*|premium|премиум|ресейл|"
    r"resell|подлинност\w*|lux|люкс|ассортимент|пишите|скидк\w*|бронь|предоплат\w*"
)
_PROOF_RE = re.compile(r"(?<![а-я])(?:чек\w*|certilogo|сертилого|qr[- ]?код\w*|сертификат\w*|nfc|сайт\w*\s+бренда|цум\w*|tsum)(?![а-я])")
# «новое с биркой» в описании (а не «как новое»): бирки/этикетки на месте
_WITH_TAG_RE = re.compile(r"(?<![а-я])(?:с\s+бирк\w*|с\s+этикетк\w*|бирк\w*\s+(?:на\s+месте|не\s+срезан\w*))")
_MEAS_RE = re.compile(
    r"(?:плеч\w*|груд\w*|пог|рукав\w*|длин\w*|талия|талии|пот|бедр\w*|шаг\w*|ширин\w*|подмыш\w*|стелька|по\s+стельке)"
    r"\s*[:\-–=]\s*\d{2,3}"
)


def uninformed_seller(item: dict) -> str:
    """Маркер частника / незнающего продавца ('' — нет)."""
    text = _n(f"{item.get('title') or ''} {item.get('description') or ''}")
    for w in UNINFORMED_MARKERS:
        if w in text:
            return f"«{w}»"
    try:
        from app.matcher import detect_slang

        sl = detect_slang(text)
        if sl:
            return f"сленг «{sl[0][1]}»"
    except Exception:  # noqa: BLE001
        pass
    imgs = item.get("images") if isinstance(item.get("images"), list) else []
    desc = _n(item.get("description"))
    if 1 <= len(imgs) <= 3 and desc and len(desc) < 220 and not _PRO_RE.search(text):
        return f"{len(imgs)} фото и ни одного «магазинного» слова"
    return ""


def reseller_description(desc: str) -> bool:
    """Длинное структурированное описание с замерами по пунктам — почерк реселлера."""
    d = str(desc or "")
    if len(d) < 100:
        return False
    hits = {m.group(0).split()[0][:4] for m in _MEAS_RE.finditer(_n(d))}
    lines = [ln for ln in d.splitlines() if ln.strip()]
    bullets = sum(1 for ln in lines if re.match(r"\s*(?:[-•▪✔✅➖—*]|\d+[.)]|[\U0001F300-\U0001FAFF])", ln))
    # замеры отдельными строками/пунктами — почерк реселлера; «плечи 50, грудь 60» в одну строку у частника не считаем
    return len(hits) >= 3 and (len(lines) >= 4 or bullets >= 3)


def liquidity_mult(item: dict, hc: dict | None = None) -> float:
    hc = hc or hcfg()
    brand = item.get("brand") or ""
    title = _n(item.get("title"))
    size_m = _size_class(item)
    if brand in NICHE_ARCHIVE_BRANDS or size_m == "extreme":
        return float(hc["hunter_liq_niche"])
    hype = brand in HUNTER_HYPE_BRANDS or (brand == "Nike" and "acg" in title)
    if hype and size_m != "extreme":
        return float(hc["hunter_liq_hype"])
    return 1.0


def _size_class(item: dict) -> str:
    """common (M/L/XL, 41–44 EU) / extreme (XS-, XXL+, ≤38, ≥46) / ''."""
    try:
        from app.sizes import normalize_size

        sz = item.get("size") or ""
        if not sz:
            return ""
        n = normalize_size(sz, item.get("category") or "", item.get("brand") or "", item.get("title") or "")
    except Exception:  # noqa: BLE001
        return ""
    letters = n.get("letters") or []
    if n.get("kind") == "footwear" and n.get("eu_num"):
        eu = float(n["eu_num"])
        return "common" if 41 <= eu <= 44 else ("extreme" if eu <= 38 or eu >= 46 else "")
    if letters:
        if any(x in ("M", "L", "XL") for x in letters):
            return "common"
        if any(x in ("XXS", "XS", "XXL", "XXXL", "2XL", "3XL", "4XL") for x in letters):
            return "extreme"
    return ""


def risk_penalty(item: dict, hc: dict | None = None) -> int:
    hc = hc or hcfg()
    market = item.get("market_est")
    price = item.get("price") or 0
    if not market or not price:
        return 0
    text = _n(f"{item.get('title') or ''} {item.get('params') or ''} {item.get('description') or ''}")
    new_tag = is_new_item(item) or bool(_WITH_TAG_RE.search(text))
    if new_tag and not _PROOF_RE.search(text) and price < float(hc["hunter_risk_price_share"]) * market:
        return int(hc["hunter_risk_penalty"])
    return 0


def enrichment_score(item: dict, cfg: dict | None = None) -> tuple[int, dict]:
    """Enrichment = Expected_Profit × Liquidity + Uninformed_Bonus − Risk_Penalty (+ гео-бонус)."""
    hc = hcfg(cfg)
    profit = item.get("est_profit")
    profit = float(profit) if profit is not None else 0.0
    parts: dict = {}
    if reseller_description(item.get("description") or ""):
        profit *= float(hc["hunter_reseller_margin_cut"])
        parts["reseller_desc"] = True
    liq = liquidity_mult(item, hc)
    unin = uninformed_seller(item)
    bonus = int(hc["hunter_uninformed_bonus"]) if unin else 0
    risk = risk_penalty(item, hc)
    geo = int(hc["hunter_geo_bonus"]) if regional_delivery(item) else 0
    score = int(round(profit * liq + bonus + geo - risk))
    parts.update({"profit": int(profit), "liquidity": liq, "uninformed": unin, "bonus": bonus, "risk": risk, "geo": geo})
    return score, parts


def enrichment_order(cands: list[dict], cfg: dict | None = None) -> list[dict]:
    """Порядок догрузки: ⚡-кандидаты и «спасение фото» первыми, дальше по Enrichment_Score."""
    for c in cands:
        if "hunter_enrich" not in c:
            c["hunter_enrich"], _ = enrichment_score(c, cfg)
    return sorted(cands, key=lambda x: (0 if x.get("vision_pending") else 1, 0 if x.get("hunter_instant") else 1,
                                        -int(x.get("hunter_enrich") or 0), -(x.get("score") or 0)))


# ---------------------------------------------------------------------------
# ЭТАП 4 · Антифрод продавца — данные профиля (используются в seller_trust.compute_trust)
# ---------------------------------------------------------------------------
def _kind(title: str) -> str:
    try:
        from app.photo_match import kind_of

        return kind_of(title or "")
    except Exception:  # noqa: BLE001
        return ""


def profile_stats(titles: list[str], brand: str, title: str) -> dict:
    """Концентрация в профиле продавца: сколько объявлений того же бренда / того же вида вещи / брендовых вообще."""
    titles = [t for t in (titles or []) if t and len(t) >= 3]
    if not titles:
        return {}
    kind = _kind(title)
    brands = [_detect_brand(t) for t in titles]
    return {
        "seller_brand_ads": sum(1 for b in brands if brand and b == brand),
        "seller_cat_ads": sum(1 for t in titles if kind and _kind(t) == kind),
        "seller_branded_ads": sum(1 for b in brands if b),
    }


def gem_hit(item: dict) -> str:
    """💎 Hidden Gem: бренд написан с ошибкой / транслитом / сленгом, правильного написания в тексте нет."""
    brand = item.get("brand") or ""
    if not brand:
        return ""
    text = _n(f"{item.get('title') or ''} {item.get('description') or ''}")
    canon = _n(brand).replace("'", "")
    plain = text.replace("'", "").replace("’", "")
    if canon and canon in plain:
        return ""
    try:
        from app.config import BRAND_CYRILLIC_EQUIV

        cyr = _n(BRAND_CYRILLIC_EQUIV.get(brand.lower()) or "")
        if cyr and cyr in text:
            return ""
    except Exception:  # noqa: BLE001
        pass
    if item.get("brand_typo"):
        return str(item["brand_typo"])  # v5.6 🔤 опечатка, найденная нечётким поиском бренда
    for typo in HIDDEN_GEM_TYPOS.get(brand, ()):
        w = typo.split()[0] if len(typo.split()) > 1 and _has_type_word(typo.split()[-1]) else typo
        if _n(w) in text:
            return typo
    try:
        from app.matcher import detect_slang

        sl = detect_slang(text)
        if sl and sl[0][0] == brand:
            return f"сленг «{sl[0][1]}»"
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.matcher import fuzzy_brand

        fb = fuzzy_brand(str(item.get("title") or ""))
        if fb and fb[0] == brand:
            return fb[1]  # v5.6: бренд узнан по частичному алиасу, а в заголовке он с опечаткой («Stone Islend»)
    except Exception:  # noqa: BLE001
        pass
    return ""


# ---------------------------------------------------------------------------
# Сводная разметка лота (скан и лента используют одну функцию)
# ---------------------------------------------------------------------------
def annotate(item: dict, cfg: dict | None = None, trust: dict | None = None) -> dict:
    """
    Теги Smart Hunter по данным лота (+ рынок est_profit/market_est, если уже посчитан):
    gem, geo, uninformed, sliv, reseller_desc, arbitrage, reseller_profile, risk, enrich.
    ⚡ instant / floor — из этапа 5 (сохраняются в hunter_json при скане).
    """
    hc = hcfg(cfg)
    if not hc.get("hunter_enabled", True):
        return {}
    h: dict = {}
    gem = gem_hit(item)
    if gem:
        h["gem"] = gem
    if regional_delivery(item):
        h["geo"] = True
    unin = uninformed_seller(item)
    if unin:
        h["uninformed"] = unin
    desc = item.get("description") or ""
    market = item.get("market_est")
    price = item.get("price") or 0
    imgs = item.get("images") if isinstance(item.get("images"), list) else []
    if reseller_description(desc):
        h["reseller_desc"] = True
    elif (item.get("deep_fetched") and 0 < len(desc.strip()) < 40 and len(imgs) <= 3 and market and price
          and price <= 0.6 * market):
        h["sliv"] = True
    # ❄ Арбитраж: несезонная вещь с дисконтом ≥ 55 % к рынку (не смешиваем с «Жиром»)
    season = item.get("season") if isinstance(item.get("season"), dict) else {}
    if hc.get("hunter_offseason", True) and market and price and season.get("status") == "off" \
            and price <= (1.0 - float(hc["hunter_offseason_discount"])) * market:
        h["arbitrage"] = True
    tr = trust if trust is not None else (item.get("trust") if isinstance(item.get("trust"), dict) else {})
    if tr.get("reseller_profile"):
        h["reseller_profile"] = True
    if tr.get("household_profile"):
        h["household"] = True
    risk = risk_penalty(item, hc)
    if risk:
        h["risk"] = risk
    h["enrich"], _ = enrichment_score(item, hc)
    return h


def score_adjust(h: dict) -> tuple[int, list[str]]:
    """Поправка к баллу ленты и причины по тегам Smart Hunter."""
    delta, reasons = 0, []
    if h.get("instant"):
        delta += 14
        reasons.append(f"⚡ Мгновенный выкуп: на {int(round((h.get('discount') or 0) * 100))}% ниже нижней границы рынка")
    if h.get("gem"):
        delta += 6
        reasons.append(f"💎 Hidden Gem: бренд написан как {h['gem']}")
    if h.get("sliv"):
        delta += 8
        reasons.append("🧾 Короткое описание + низкая цена — похоже на слив")
    if h.get("geo"):
        delta += 3
        reasons.append("📍 Регион с доставкой — меньше конкуренция, чаще торг")
    if h.get("household"):
        delta += 6
        reasons.append("🏠 Бытовой профиль — гарантированный частник")
    if h.get("arbitrage"):
        reasons.append("❄ Арбитраж: несезон с дисконтом ≥ 55%")
    if h.get("reseller_desc"):
        delta -= 6
        reasons.append("📏 Замеры по пунктам — продавец-реселлер, цена близка к рынку")
    if h.get("reseller_profile"):
        delta -= 10
        reasons.append("🏪 Перекуп/магазин по профилю — скрыт из «Жира»")
    if h.get("risk"):
        delta -= 6
        reasons.append("⚠️ «Новое с биркой» сильно ниже рынка без чека/Certilogo")
    return delta, reasons


def blocks_fat(h: dict) -> bool:
    """❄ Арбитраж и перекуп по профилю не смешиваются со срочным «Жиром»."""
    return bool(h.get("arbitrage") or h.get("reseller_profile"))


# ---------------------------------------------------------------------------
# ЭТАП 5 · Динамическая цена и ⚡ Мгновенный выкуп
# ---------------------------------------------------------------------------
def instant_check(item: dict, floor: dict | None, cfg: dict | None = None) -> dict:
    """
    floor = {"avg": средняя 5 самых дешёвых, "n": сколько предложений, "kind": вид}.
    ⚡, если (цена + доставка) ниже нетто нижней границы (после комиссии) минимум на 35 %.
    """
    hc = hcfg(cfg)
    out: dict = {}
    if not floor or not floor.get("avg"):
        return out
    try:
        price = int(item.get("price") or 0)
    except (TypeError, ValueError):
        return out
    if price <= 0:
        return out
    if cfg is None:
        hcfg()
        cfg = _CFG_CACHE[1] or {}
    try:
        comm = float(cfg.get("commission_pct", 7.0) or 7.0)
    except (TypeError, ValueError):
        comm = 7.0
    # «Цена + Доставка = Итого»: доставка до покупателя — ставка площадки (настройки) или ПВЗ Авито Доставки
    ship = item.get("inbound_cost")
    if not ship:
        try:
            from app.matcher import source_ship_cost

            ship = source_ship_cost(item.get("source") or "avito", cfg)
        except Exception:  # noqa: BLE001
            ship = 0
        if not ship and item.get("has_delivery"):
            try:
                from app.config import DEFAULT_PVZ_COST

                ship = int(cfg.get("pvz_cost", DEFAULT_PVZ_COST) or 0)
            except (TypeError, ValueError, ImportError):
                ship = 0
    total = price + int(ship or 0)
    net_floor = float(floor["avg"]) * (1.0 - comm / 100.0)
    disc = 1.0 - total / net_floor if net_floor > 0 else 0.0
    out.update({"floor": int(floor["avg"]), "floor_n": int(floor.get("n") or 0), "floor_kind": floor.get("kind") or "",
                "ship": int(ship or 0), "total": total, "discount": round(disc, 3)})
    if disc >= float(hc["hunter_instant_discount"]):
        out["instant"] = True
    return out


def floor_from_rows(rows: list[tuple[int, str, str]], item: dict, samples: int, brand_base: int | None) -> dict | None:
    """rows = [(price, title, key)] активных предложений бренда+категории; берём тот же вид вещи, 5 самых дешёвых."""
    kind = _kind(item.get("title") or "")
    own = f"{item.get('source') or 'avito'}:{item.get('external_id') or item.get('url') or ''}"
    sane_min = int(brand_base * 0.12) if brand_base else 500
    pool = [p for p, t, k in rows if k != own and p and p >= sane_min and (not kind or _kind(t) == kind)]
    pool.sort()
    if len(pool) < samples:
        return None
    top = pool[:samples]
    return {"avg": int(round(sum(top) / len(top))), "n": len(top), "kind": kind}


def message_template(cfg: dict | None = None) -> str:
    return str(hcfg(cfg).get("hunter_msg_template") or HUNTER_DEFAULTS["hunter_msg_template"])
