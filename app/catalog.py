"""
v5.9 📚 Справочник вещей: разбор app/catalog_data.CATALOG и запросы к нему.

* entries()          — все бренды справочника (с каноническим именем программы) → Brand;
* find_models(text)  — какие модели/линейки упомянуты в тексте (у известного бренда — любые, без бренда —
                       только однозначные: «нупси», «геобаскеты», «таби»…);
* infer_brand(text)  — бренд по однозначной модели, когда бренд в тексте не написан;
* price_band()       — цена б/у (от, до) в ₽: модели, если узнали её, иначе бренда;
* knowledge_line()   — короткая справка для ИИ: сегмент, цена, ключевые модели, признаки оригинала;
* suggest()          — подсказки для поля поиска (бренды и модели, латиница и кириллица);
* model_queries()    — «горячие» модели бренда для дополнительных запросов поиска;
* prompt_digest()    — сжатая база для системной подсказки встроенного ИИ.

Модуль не импортирует тяжёлые части программы на уровне модуля: config.py вызывает parse_catalog() при импорте.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from app.catalog_data import CATALOG, SEGMENTS

# русские/латинские «написания», которые нельзя считать брендом сами по себе (обычные слова, другие бренды)
ALIAS_BLOCKLIST = {
    "альфа", "десант", "канцлер", "тотем", "капитал", "колор", "портер", "кортез", "стоне", "стон", "гмбх", "gmbh",
    "спецы", "самба", "газель", "кампус", "бостон", "майя", "келли", "спиди", "ахиллес", "круассан", "пазл", "вара",
    "танкер", "мохито", "мишель", "кайт", "личи", "кин", "лова", "вежа", "отри", "раб", "арк", "ами", "кит", "кис",
    "баш", "маже", "бали", "диор", "хока", "фила", "агг", "уги", "руд", "рюд", "хаф", "найка", "лорен", "ральф",
    "финн", "форд", "том", "джордан", "чемпион", "стартер", "марко", "поло", "бимс", "нидлс", "супер", "классик",
    "replica", "реплика", "original", "оригинал", "market", "hockey", "rains", "starter", "the row", "hope",
}


@dataclass
class Model:
    name: str
    aliases: list[str] = field(default_factory=list)
    lo: int = 0  # ₽, 0 — как у бренда
    hi: int = 0
    standalone: bool = False


@dataclass
class Brand:
    name: str  # как в справочнике
    ru: list[str]
    lo: int  # ₽
    hi: int
    segment: str
    models: list[Model]
    tells: str
    generic: bool = False  # «~»: само название — обычное слово
    canon: str = ""  # каноническое имя программы (BRAND_ALIASES/BRAND_EST_RESALE)


_MODEL_RX = re.compile(r"^(?P<name>[^\[\]{}!]+?)(?P<bang>!)?(?:\[(?P<ru>[^\]]*)\])?(?:\{(?P<band>[\d.]+-[\d.]+)\})?$")


def _band(raw: str) -> tuple[int, int]:
    try:
        a, b = raw.split("-", 1)
        lo, hi = int(float(a) * 1000), int(float(b) * 1000)
    except (ValueError, AttributeError):
        return 0, 0
    return (lo, hi) if 0 < lo <= hi else (0, 0)


def parse_catalog(text: str = CATALOG) -> list[Brand]:
    """Строки справочника → [Brand]. Битые строки пропускаются (справочник — данные, а не код)."""
    out: list[Brand] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 5:
            continue
        name, ru_raw, band_raw, segment, models_raw = parts[:5]
        tells = parts[5] if len(parts) > 5 else ""
        generic = name.startswith("~")
        name = name.lstrip("~").strip()
        lo, hi = _band(band_raw)
        models: list[Model] = []
        for chunk in models_raw.split(";"):
            m = _MODEL_RX.match(chunk.strip())
            if not m:
                continue
            mlo, mhi = _band(m.group("band") or "")
            aliases = [a.strip() for a in (m.group("ru") or "").split("/") if a.strip()]
            models.append(Model(m.group("name").strip(), aliases, mlo, mhi, bool(m.group("bang"))))
        out.append(Brand(name, [a.strip() for a in ru_raw.split(",") if a.strip()], lo, hi,
                         segment if segment in SEGMENTS else "contemporary", models, tells, generic))
    return out


def alias_ok(alias: str) -> bool:
    """Можно ли по этому написанию узнавать бренд/модель в произвольном тексте объявления."""
    a = (alias or "").strip().lower().replace("ё", "е")
    if not a or a in ALIAS_BLOCKLIST:
        return False
    if not re.search(r"[a-zа-я]", a):
        return False  # «501», «1460» — только вместе с брендом
    compact = re.sub(r"[\s\-.'’&]", "", a)
    if " " not in a and re.fullmatch(r"[a-zа-я]+", compact):
        return len(compact) >= 5
    return len(compact) >= 4


def band_mid(lo: int, hi: int) -> int:
    """Типичная цена внутри коридора: ближе к нижней границе (на Авито продаётся по нижней половине)."""
    if not lo or not hi:
        return 0
    return int(round((lo + (hi - lo) * 0.35) / 100.0) * 100)


# ---------------------------------------------------------------------------
# Справочник с каноническими именами программы
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def entries() -> dict[str, Brand]:
    """Каноническое имя бренда (как в программе) → Brand."""
    from app.config import CATALOG_CANON

    out: dict[str, Brand] = {}
    for b in parse_catalog():
        canon = CATALOG_CANON.get(b.name, b.name)
        b.canon = canon
        if canon in out:  # две строки на один бренд — модели объединяем
            out[canon].models.extend(b.models)
            continue
        out[canon] = b
    return out


def _norm(text: str) -> str:
    t = (text or "").lower().replace("ё", "е")
    t = re.sub(r"[’`´]", "'", t)
    return " " + re.sub(r"\s+", " ", t) + " "


def _alias_rx(alias: str) -> str:
    a = re.escape(alias.lower().replace("ё", "е"))
    a = a.replace(r"\ ", r"[\s\-]*").replace(r"\-", r"[\s\-]*")
    tail = r"[а-я]{0,3}" if re.search(r"[а-я]$", alias.lower()) else ""
    return rf"(?<![a-zа-я0-9]){a}{tail}(?![a-zа-я0-9])"


@lru_cache(maxsize=1)
def _compiled() -> tuple[dict[str, list[tuple[re.Pattern, Model]]], list[tuple[re.Pattern, str, Model]]]:
    by_brand: dict[str, list[tuple[re.Pattern, Model]]] = {}
    standalone: list[tuple[re.Pattern, str, Model]] = []
    for canon, b in entries().items():
        rows: list[tuple[re.Pattern, Model]] = []
        for m in b.models:
            names = [m.name] + m.aliases
            rx = re.compile("|".join(_alias_rx(n) for n in names if len(n.strip()) >= 2), re.I)
            rows.append((rx, m))
            if m.standalone:
                safe = [n for n in names if alias_ok(n)]
                if safe:
                    standalone.append((re.compile("|".join(_alias_rx(n) for n in safe), re.I), canon, m))
        # длинные названия раньше коротких: «Air Max 90» важнее «Air Max»
        rows.sort(key=lambda r: -len(r[1].name))
        by_brand[canon] = rows
    return by_brand, standalone


def resolve_brand(name: str) -> str:
    """Любое написание бренда → каноническое имя справочника ('' — нет в справочнике)."""
    if not name:
        return ""
    ents = entries()
    if name in ents:
        return name
    low = name.strip().lower()
    for canon, b in ents.items():
        if low in (canon.lower(), b.name.lower()) or low in [a.lower() for a in b.ru]:
            return canon
    try:
        from app.matcher import detect_brand

        det = detect_brand(name)
    except Exception:  # noqa: BLE001
        det = ""
    return det if det in ents else ""


def model_hits(text: str, brand: str = "", limit: int = 3) -> list[tuple[str, Model, str]]:
    """
    Модели в тексте → [(бренд, модель, найденное написание)]. С брендом — ищем все его модели
    (в том числе «501», «1460»); без бренда — только однозначные модели.
    """
    t = _norm(text)
    by_brand, standalone = _compiled()
    out: list[tuple[str, Model, str]] = []
    canon = resolve_brand(brand) if brand else ""
    if brand and not canon:
        return out
    rows = [(rx, canon, m) for rx, m in by_brand.get(canon, [])] if canon else standalone
    for rx, b, m in rows:
        hit = rx.search(t)
        if hit and all(m.name != x.name for _, x, _ in out):
            out.append((b, m, hit.group(0).strip()))
            if len(out) >= limit:
                break
    return out


def find_models(text: str, brand: str = "", limit: int = 3) -> list[tuple[str, Model]]:
    """Модели в тексте → [(бренд, модель)] (см. model_hits)."""
    return [(b, m) for b, m, _ in model_hits(text, brand, limit)]


@lru_cache(maxsize=2048)
def _model_rx(brand: str, model_name: str) -> re.Pattern | None:
    b = entries().get(brand)
    m = next((x for x in (b.models if b else []) if x.name == model_name), None)
    if not m:
        return None
    names = [n for n in [m.name] + m.aliases if len(n.strip()) >= 2]
    return re.compile("|".join(_alias_rx(n) for n in names), re.I) if names else None


def text_has_model(text: str, brand: str, model_name: str) -> bool:
    """Есть ли модель в тексте объявления под любым её написанием («Geobasket» / «геобаскеты»)."""
    rx = _model_rx(brand, model_name)
    return bool(rx and rx.search(_norm(text)))


def infer_brand(text: str) -> str:
    """Бренд по однозначной модели («кроссовки геобаскеты» → Rick Owens). '' — не узнали."""
    found = find_models(text, limit=1)
    return found[0][0] if found else ""


def price_band(brand: str, text: str = "") -> tuple[int, int, str]:
    """(от, до, откуда) цены б/у в ₽: по модели из текста, иначе по бренду. (0, 0, '') — нет в справочнике."""
    canon = resolve_brand(brand) if brand else infer_brand(text)
    b = entries().get(canon) if canon else None
    if not b:
        return 0, 0, ""
    for _, m in find_models(text, canon, limit=3):
        if m.lo and m.hi:
            return m.lo, m.hi, f"{canon} {m.name}"
    return b.lo, b.hi, canon


def knowledge_line(brand: str, text: str = "", models: int = 6) -> str:
    """Справка по бренду одной строкой для ИИ ('' — бренда нет в справочнике)."""
    canon = resolve_brand(brand) if brand else infer_brand(text)
    b = entries().get(canon) if canon else None
    if not b:
        return ""
    parts = [f"{canon} — {SEGMENTS.get(b.segment, b.segment)}, б/у обычно {_k(b.lo)}–{_k(b.hi)} ₽"]
    hit = find_models(text, canon, limit=2) if text else []
    for _, m in hit:
        if m.lo:
            parts.append(f"узнана модель «{m.name}»: б/у {_k(m.lo)}–{_k(m.hi)} ₽")
        else:
            parts.append(f"узнана модель «{m.name}»")
    top = sorted((m for m in b.models if m.lo), key=lambda m: -m.hi)[:models]
    if top:
        parts.append("ценные модели: " + ", ".join(f"{m.name} {_k(m.lo)}–{_k(m.hi)}" for m in top))
    if b.tells:
        parts.append("оригинал: " + b.tells)
    return "; ".join(parts)


def _k(v: int) -> str:
    if v >= 1000:
        x = v / 1000
        return f"{x:.0f} тыс." if x >= 10 or x == int(x) else f"{x:.1f} тыс.".replace(".", ",", 1)
    return str(v)


def _fold(text: str) -> str:
    return re.sub(r"[\s\-.'’&]+", " ", (text or "").lower().replace("ё", "е")).strip()


def suggest(prefix: str, limit: int = 12) -> list[dict]:
    """Подсказки поиска: бренды и модели, которые начинаются с введённого (латиницей или кириллицей)."""
    p = _fold(prefix)
    if len(p) < 2:
        return []
    brands: list[tuple[int, dict]] = []
    models: list[tuple[int, dict]] = []
    for canon, b in entries().items():
        names = [canon, b.name] + b.ru
        hit = next((n for n in names if _fold(n).startswith(p)), None) or \
            next((n for n in names if f" {p}" in f" {_fold(n)}"), None)
        if hit:
            rank = 0 if _fold(hit).startswith(p) else 1
            brands.append((rank, {"label": canon, "query": canon, "kind": "brand", "brand": canon,
                                  "band": [b.lo, b.hi], "hint": SEGMENTS.get(b.segment, "")}))
        bp = _fold(canon)
        for m in b.models:
            full = f"{canon} {m.name}"
            cand = [m.name, full] + m.aliases
            mh = next((c for c in cand if _fold(c).startswith(p)), None)
            if not mh and p.startswith(bp + " ") and _fold(m.name).startswith(p[len(bp) + 1:]):
                mh = full
            if mh:
                lo, hi = (m.lo, m.hi) if m.lo else (b.lo, b.hi)
                models.append((0 if m.standalone else 1, {"label": full, "query": full, "kind": "model",
                                                          "brand": canon, "band": [lo, hi], "hint": mh}))
    brands.sort(key=lambda x: (x[0], x[1]["label"].lower()))
    models.sort(key=lambda x: (x[0], -x[1]["band"][1]))
    out = [d for _, d in brands[: max(3, limit // 2)]] + [d for _, d in models]
    seen: set[str] = set()
    uniq = []
    for d in out:
        if d["query"].lower() not in seen:
            seen.add(d["query"].lower())
            uniq.append(d)
    return uniq[:limit]


def model_queries(brand: str, n: int = 2) -> list[str]:
    """«Горячие» модели бренда для дополнительных запросов поиска (однозначные и самые дорогие)."""
    canon = resolve_brand(brand)
    b = entries().get(canon) if canon else None
    if not b:
        return []
    cands = sorted((m for m in b.models if m.standalone), key=lambda m: -(m.hi or b.hi))
    out = []
    for m in cands:
        q = m.name if alias_ok(m.name) else f"{canon} {m.name}"
        out.append(q)
        if len(out) >= n:
            break
    return out


def expand_query(q: str) -> str:
    """Запрос из одной модели без бренда («геобаскеты») → «Rick Owens Geobasket». Иначе — как есть."""
    q = (q or "").strip()
    if not q:
        return q
    try:
        from app.matcher import detect_brand

        if detect_brand(q):
            return q
    except Exception:  # noqa: BLE001
        return q
    found = find_models(q, limit=1)
    if not found:
        return q
    canon, m = found[0]
    return f"{canon} {m.name}"


def stats() -> dict:
    ents = entries()
    n_models = sum(len(b.models) for b in ents.values())
    n_alias = sum(len(b.ru) for b in ents.values()) + sum(len(m.aliases) for b in ents.values() for m in b.models)
    by_seg: dict[str, int] = {}
    for b in ents.values():
        by_seg[b.segment] = by_seg.get(b.segment, 0) + 1
    try:
        from app.config import BRAND_EST_RESALE

        known = len(BRAND_EST_RESALE)
    except Exception:  # noqa: BLE001
        known = 0
    return {"brands": len(ents), "models": n_models, "aliases": n_alias,
            "standalone_models": sum(1 for b in ents.values() for m in b.models if m.standalone),
            "segments": {SEGMENTS.get(k, k): v for k, v in sorted(by_seg.items(), key=lambda kv: -kv[1])},
            "brands_total": known}


def brand_card(name: str) -> dict | None:
    """Карточка бренда для интерфейса/API."""
    canon = resolve_brand(name)
    b = entries().get(canon) if canon else None
    if not b:
        return None
    return {"brand": canon, "ru": b.ru, "band": [b.lo, b.hi], "segment": SEGMENTS.get(b.segment, b.segment),
            "tells": b.tells,
            "models": [{"name": m.name, "aliases": m.aliases, "band": [m.lo or b.lo, m.hi or b.hi],
                        "standalone": m.standalone} for m in b.models]}


def prompt_digest(max_chars: int = 2600) -> str:
    """Самые ценные модели справочника одной строкой — для системной подсказки ИИ (бюджет символов)."""
    rows: list[tuple[int, str]] = []
    for canon, b in entries().items():
        for m in b.models:
            if m.standalone and m.hi >= 15000:
                ru = f" («{m.aliases[0]}»)" if m.aliases else ""
                rows.append((m.hi, f"{canon} {m.name}{ru} {_k(m.lo)}–{_k(m.hi)}"))
    rows.sort(key=lambda r: -r[0])
    out: list[str] = []
    used = 0
    for _, s in rows:
        if used + len(s) + 2 > max_chars:
            break
        out.append(s)
        used += len(s) + 2
    return "; ".join(out)
