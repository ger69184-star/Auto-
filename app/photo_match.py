"""
v4.0 «🔍 Подбор по фото».

По фото (файл / скриншот / ссылка / лот из базы):
  1) ступень 3 антифейка для самого снимка — каталожный фон (рамка 10 px белая / студийно-серая) и цвета вещи;
  2) ищем в локальной базе похожие лоты: силуэт/композиция (pHash) + цвета вещи (гистограмма) и
     «тот же снимок» (pHash ≤ 8) — украденные/повторные фото у разных продавцов;
  3) по похожим лотам угадываем бренд, тип вещи и цвет → готовые запросы для скана площадок
     (+ «народные» запросы для незнающих продавцов);
  4) ссылки на Google Lens / Яндекс Картинки для поиска по всему интернету.
"""
from __future__ import annotations

import re
from collections import Counter
from urllib.parse import quote

from app import db, vision
from app.config import folk_queries_for

KIND_WORDS = (
    ("пуховик", r"пухов\w*|down\s*jacket|puffer"),
    ("куртка", r"куртк\w*|jacket|парк[аи]\b|бомбер\w*|ветровк\w*|анорак\w*|овершот\w*"),
    ("худи", r"худи|hoodie|толстовк\w*"),
    ("свитшот", r"свитшот\w*|sweatshirt|crewneck"),
    ("кофта", r"кофт\w*|олимпийк\w*|зипк\w*|джемпер\w*|свитер\w*|лонгслив\w*"),
    ("футболка", r"футболк\w*|t-?shirt|tee\b|поло\b"),
    ("брюки", r"брюк\w*|штан\w*|джинс\w*|карго|pants|jeans|шорт\w*"),
    ("кроссовки", r"кроссовк\w*|sneaker\w*|кеды|кед\b"),
    ("ботинки", r"ботинк\w*|boots?\b|сапог\w*|челси"),
    ("шапка", r"шапк\w*|beanie|кепк\w*|панам\w*|бейсболк\w*"),
    ("сумка", r"сумк\w*|рюкзак\w*|bag\b|бананк\w*"),
)
_KIND_RES = tuple((k, re.compile(rx, re.IGNORECASE)) for k, rx in KIND_WORDS)

COLOR_QUERY = {
    "чёрный": "черная", "тёмно-серый": "серая", "светло-серый": "серая", "белый": "белая", "красный": "красная",
    "оранжевый": "оранжевая", "жёлтый": "желтая", "салатовый": "зеленая", "зелёный": "зеленая", "бирюзовый": "бирюзовая",
    "голубой": "голубая", "синий": "синяя", "фиолетовый": "фиолетовая", "розовый": "розовая", "малиновый": "малиновая",
    "бежевый/коричневый": "бежевая", "хаки/оливковый": "хаки",
}


def kind_of(title: str) -> str:
    for k, rx in _KIND_RES:
        if rx.search(title or ""):
            return k
    return ""


def lens_links(image_url: str = "") -> dict:
    u = (image_url or "").strip()
    if u.startswith("http"):
        return {
            "google_lens": f"https://lens.google.com/uploadbyurl?url={quote(u, safe='')}",
            "yandex": f"https://yandex.ru/images/search?rpt=imageview&url={quote(u, safe='')}",
            "by_url": True,
        }
    # файл/скриншот без публичной ссылки — открываем сервисы, фото перетаскивается в окно вручную
    return {"google_lens": "https://lens.google.com/", "yandex": "https://yandex.ru/images/", "by_url": False}


def analyze_bytes(data: bytes) -> dict | None:
    return vision.photo_check_bytes(data)


def _ensure_signatures(limit: int = 120) -> int:
    """Догружаем pHash/цвета у лотов, где их ещё нет (свежие сначала, не больше limit за раз)."""
    try:
        items = db.list_listings(limit=limit, sort="new", include_banned=True)
    except Exception:  # noqa: BLE001
        return 0
    rows = {r["id"]: r for r in db.visual_candidates(limit=limit * 4)}
    todo = [it for it in items if str(it.get("image_url") or "").startswith("http")
            and (not it.get("image_hash") or not (rows.get(it["id"]) or {}).get("image_sig"))]
    for it in todo:
        it["image_hash"] = ""  # заставим batch_photo_check посчитать и сигнатуру
    if not todo:
        return 0
    res = vision.batch_photo_check(todo[:limit], max_workers=8)
    for lid, r in res.items():
        db.update_listing(lid, {"image_hash": r["image_hash"], "catalog_photo": r["catalog_photo"],
                                "image_sig": r.get("image_sig") or ""})
    return len(res)


def find_similar(ref: dict, exclude_id: int | None = None, min_score: int = 45, limit: int = 40,
                 refresh: bool = True) -> tuple[int, list[dict]]:
    if refresh:
        _ensure_signatures()
    ref_hash = ref.get("image_hash") or ""
    ref_sig = vision.sig_from_hex(ref.get("image_sig") or "")
    scored: list[tuple[dict, dict]] = []
    rows = db.visual_candidates()
    for r in rows:
        if exclude_id is not None and int(r["id"]) == exclude_id:
            continue
        sim = vision.visual_similarity(ref_hash, ref_sig, r.get("image_hash") or "", r.get("image_sig") or "")
        if not sim or (sim["score"] < min_score and not sim["same_shot"]):
            continue
        scored.append((r, sim))
    scored.sort(key=lambda x: (not x[1]["same_shot"], -x[1]["score"]))
    out = []
    for r, sim in scored[:limit]:
        l = db.get_listing(int(r["id"]))
        if not l:
            continue
        out.append({**sim, "similarity": sim["score"], "listing": l})
    return len(rows), out


def guess_from_matches(matches: list[dict], ref_colors: list[dict], hint: str = "") -> dict:
    brands: Counter = Counter()
    kinds: Counter = Counter()
    cats: Counter = Counter()
    prices: list[int] = []
    for m in matches[:15]:
        l = m["listing"]
        w = 3.0 if m.get("same_shot") else max(0.3, (m.get("score") or 0) / 100)
        if l.get("brand"):
            brands[l["brand"]] += w
        k = kind_of(l.get("title") or "")
        if k:
            kinds[k] += w
        if l.get("category"):
            cats[l["category"]] += w
        if l.get("price") and (m.get("score") or 0) >= 60:
            prices.append(int(l["price"]))
    hint_kind = kind_of(hint)
    from app.matcher import detect_brand

    hint_brand = detect_brand(hint) if hint else ""
    brand = hint_brand or (brands.most_common(1)[0][0] if brands else "")
    kind = hint_kind or (kinds.most_common(1)[0][0] if kinds else "")
    color = ref_colors[0]["name"] if ref_colors else ""
    conf = 0
    if brands and not hint_brand:
        total = sum(brands.values())
        conf = int(round(brands.most_common(1)[0][1] / total * 100)) if total else 0
    prices.sort()
    return {
        "brand": brand,
        "brand_confidence": 100 if hint_brand else conf,
        "kind": kind,
        "category": cats.most_common(1)[0][0] if cats else ("footwear" if kind in ("кроссовки", "ботинки") else ""),
        "color": color,
        "price_median": prices[len(prices) // 2] if prices else None,
        "alt_brands": [b for b, _ in brands.most_common(4) if b != brand][:3],
    }


def build_queries(guess: dict, hint: str = "") -> list[str]:
    qs: list[str] = []
    brand, kind, color = guess.get("brand") or "", guess.get("kind") or "", guess.get("color") or ""
    col = COLOR_QUERY.get(color, "")
    if hint.strip():
        qs.append(hint.strip())
    if brand and kind:
        qs.append(f"{brand} {kind}")
        if col:
            qs.append(f"{brand} {kind} {col}")
    elif brand:
        qs.append(brand)
    elif kind:
        qs.append(f"{kind} {col}".strip())
    if brand:
        qs.extend(folk_queries_for(brand)[:3])
    for b in guess.get("alt_brands") or []:
        qs.append(f"{b} {kind}".strip())
    seen: list[str] = []
    for q in qs:
        if q and q.lower() not in [x.lower() for x in seen]:
            seen.append(q)
    return seen[:6]


def match(ref: dict, image_url: str = "", hint: str = "", exclude_id: int | None = None,
          min_score: int = 45, refresh: bool = True) -> dict:
    scanned, matches = find_similar(ref, exclude_id=exclude_id, min_score=min_score, refresh=refresh)
    colors = ref.get("colors") or vision.color_names(vision.sig_from_hex(ref.get("image_sig") or ""))
    guess = guess_from_matches(matches, colors, hint)
    same = [m for m in matches if m.get("same_shot")]
    sellers = {((m["listing"].get("source") or "") + ":" + (m["listing"].get("seller") or "").lower()) for m in same}
    warnings = []
    if ref.get("catalog_photo") == 1:
        warnings.append("Фото на студийном фоне (белый/серый) — так выглядят каталожные снимки Poizon/1688/Weidian. "
                        "У продавца обязательно запроси живые фото вещи и бирок.")
    if len(sellers) >= 2:
        warnings.append(f"Этот же снимок найден у {len(sellers)} разных продавцов — фото, скорее всего, украдено "
                        "или это партия реплик.")
    return {
        "ref": {k: ref.get(k) for k in ("image_hash", "catalog_photo", "white_border")} | {"colors": colors},
        "ref_hash": ref.get("image_hash"),
        "scanned": scanned,
        "count": len(matches),
        "same_shot": len(same),
        "matches": matches,
        "guess": guess,
        "queries": build_queries(guess, hint),
        "lens": lens_links(image_url),
        "warnings": warnings,
    }
