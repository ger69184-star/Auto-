"""
v5.4 · 🔎 Любой бренд, любая модель, любая вещь.

Разбор поискового запроса пользователя на части «бренд + модель + вид вещи» и проверка, что найденное
объявление действительно про это:

  * «rebook instant pump»   → Reebok · модель «instapump» (бренд исправлен по похожести, модель — по словарю);
  * «Bape shark x minion»   → BAPE · модель «shark» + «minion» (в объявлении «Бейп акула миньоны» тоже найдётся:
                              транслитерация и словарь синонимов);
  * «Diesel джинсы»         → Diesel · вид «джинсы» (куртки / кофты / шорты Diesel из выдачи отсеиваются);
  * «Kiko Kostadinov»       → любой бренд, даже не из словаря: все слова должны встретиться в объявлении.

Виды вещей (чипы «Что ищем»): куртки, кофты/худи, футболки, штаны, джинсы, очки, аксессуары, обувь.
Очки и аксессуары раньше отсеивались как «не одежда» — теперь проходят, если их ищут явно (носки, бельё,
бижутерия, часы, зонты и чемоданы по-прежнему мусор).
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from functools import lru_cache

from app.config import (
    ACCESSORY_KINDS,
    ITEM_KINDS,
    KIND_QUERIES,
    MODEL_ALIASES,
    QUERY_SOFT_WORDS,
    QUERY_STOPWORDS,
)
from app.matcher import (
    BRAND_ALIASES,
    brand_alias_matches,
    detect_brand,
)

KIND_ORDER = ("jackets", "sweaters", "tshirts", "pants", "jeans", "glasses", "accessories", "footwear")

_L = r"(?<![a-zа-я0-9])"
_R = r"(?![a-zа-я0-9])"

# Порядок важен: «джинсовая куртка» — куртка, «штаны карго» — штаны, «кофта с очками» — кофта.
# Модели обуви без слова «кроссовки» в заголовке («Reebok Instapump Fury», «Nike Dunk Low», «Margiela Tabi»):
# в объявлении это признак обуви, а в запросе — слово модели (обязательное), а не вид вещи
_FOOTWEAR_MODELS = (
    r"instapump|инстапамп\w*|pump\s*fury|air\s*force|air\s*max|форсы|dunk|jordan\s*\d+|yeezy\s*\d+|samba|gazelle|"
    r"spezial|tabi|geobasket|ramones|ozweego|triple\s*s|xt-?6|xt-?4|speedcross|gel-\w+|kayano|vomero|wallabee|"
    r"валлаби|cortez|vapormax|foam\s*runner|chuck\s*70|old\s*skool|1460|2002r|1906r|990v\d|993|992|991"
)
_FOOTWEAR_MODEL_RX = re.compile(r"^(?:" + _FOOTWEAR_MODELS + r")$")
_KIND_RX: tuple[tuple[str, re.Pattern], ...] = tuple((k, re.compile(rx)) for k, rx in (
    ("jackets", _L + r"(?:куртк\w*|курточк\w*|пуховик\w*|пухович\w*|ветровк\w*|парк[аиу]|пальто|полупальто|плащ\w*|"
     r"тренч\w*|бомбер\w*|анорак\w*|жилет\w*|безрукавк\w*|овершот\w*|штормовк\w*|дубленк\w*|косух\w*|джинсовк\w*|"
     r"мембран\w*|софтшел\w*|jacket\w*|puffer|parka|windbreaker|bomber|anorak|overcoat|raincoat|trench|"
     r"coat|gilet|vest|nuptse|shell|softshell|down)" + _R),
    ("sweaters", _L + r"(?:худи|зип-худи|зипк\w*|толстовк\w*|свитшот\w*|кофт\w*|кофточк\w*|свитер\w*|свитерок|джемпер\w*|"
     r"пуловер\w*|кардиган\w*|водолазк\w*|олимпийк\w*|мастерк\w*|флиск\w*|флисов\w*|пайт\w*|hoodie|hoody|"
     r"sweatshirt|sweater|crewneck|cardigan|knit|jumper|pullover|fleece|zip-up|track\s*top|track\s*jacket)" + _R),
    ("tshirts", _L + r"(?:футболк\w*|футболочк\w*|тишк\w*|майк\w*|маечк\w*|лонгслив\w*|поло|t-shirt|tshirt|tee|"
     r"longsleeve|long\s*sleeve|polo)" + _R),
    ("jeans", _L + r"(?:джинс(?:ы|ах|ов|ами)?|джинсики|jeans|denim\s+pants|selvedge)" + _R),
    ("pants", _L + r"(?:штан\w*|штанишк\w*|брюк\w*|брючк\w*|джоггер\w*|карго|чинос\w*|слакс\w*|треники|трико|"
     r"pants|trousers|joggers|sweatpants|cargos?|chinos|slacks)" + _R),
    ("glasses", _L + r"(?:очк(?:и|ов|ами)|оправ\w*|солнцезащитн\w*|sunglasses|glasses|eyewear|wayfarer|aviator|"
     r"авиатор\w*|вайфарер\w*)" + _R),
    ("accessories", _L + r"(?:сумк\w*|сумочк\w*|рюкзак\w*|барсетк\w*|клатч\w*|шоппер\w*|кроссбоди|поясн\w+\s+сумк\w*|"
     r"бананк\w*|кошел[её]к\w*|кошельк\w*|портмоне|картхолдер\w*|кардхолдер\w*|визитниц\w*|ремень|ремня|ремни|"
     r"шапк\w*|кепк\w*|бейсболк\w*|панам\w*|бини|балаклав\w*|шарф\w*|платок|платк\w*|перчатк\w*|варежк\w*|"
     r"галстук\w*|bag|backpack|tote|crossbody|wallet|cardholder|card\s*holder|belt|cap|beanie|bucket\s*hat|"
     r"scarf|gloves|balaclava|keychain)" + _R),
    ("footwear", _L + r"(?:кроссовк\w*|кросовк\w*|кроссы|кеды|кед|ботинк\w*|полуботинк\w*|туфл\w*|лофер\w*|мокасин\w*|"
     r"слипон\w*|сапог\w*|сандал\w*|шлепанц\w*|сланц\w*|угги|челси|дерби|бутс\w*|sneakers?|shoes|boots|loafers|"
     r"trainers|runners|slides|" + _FOOTWEAR_MODELS + r")" + _R),
))
# «Polo Ralph Lauren» / «поло Ральф» — бренд, а не вид вещи
_POLO_BRAND_RE = re.compile(_L + r"(?:polo\s+ralph|поло\s+ральф|polo\s+by\s+ralph|polo\s+rl|polo\s+sport|polo\s+jeans)")
# Аксессуары, которые не являются брендовой вещью для ресейла — остаются мусором даже в режиме «Аксессуары»
_ACC_JUNK_RE = re.compile(
    _L + r"(?:носк\w*|гольф(?:ы|ов)|трусы|трусики|боксер\w*|белье|бюстгальтер\w*|лифчик\w*|зонт\w*|чемодан\w*|брелок\w*|"
    r"кольц[оа]|серьг\w*|цепочк\w*|подвеск\w*|браслет\w*|часы|чехол\w*|для\s+плавания|плавательн\w*|vr|3d|"
    r"виртуальн\w*|ночного\s+видения|защитн\w+\s+очк\w*|строительн\w*|сварщ\w*|для\s+компьютера|детск\w*)" + _R)

_STOP = set(QUERY_STOPWORDS)
_SOFT = set(QUERY_SOFT_WORDS)
_TOKEN_RE = re.compile(r"[a-zа-я0-9]+(?:['’][a-z]+)?")

_LAT2CYR = (
    ("sch", "ш"), ("sh", "ш"), ("ch", "ч"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"), ("ya", "я"), ("yu", "ю"),
    ("yo", "е"), ("ee", "и"), ("oo", "у"), ("ph", "ф"), ("th", "т"), ("ck", "к"), ("qu", "кв"), ("x", "кс"),
    ("a", "а"), ("b", "б"), ("c", "к"), ("d", "д"), ("e", "е"), ("f", "ф"), ("g", "г"), ("h", "х"), ("i", "и"),
    ("j", "дж"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"), ("p", "п"), ("q", "к"), ("r", "р"),
    ("s", "с"), ("t", "т"), ("u", "у"), ("v", "в"), ("w", "в"), ("y", "и"), ("z", "з"),
)
_CYR2LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k",
    "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h",
    "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}
_MODEL_ALIAS_RX = tuple((re.compile(_L + rx + _R if not rx.startswith("(?<!") else rx), canon)
                        for rx, canon in MODEL_ALIASES)


def _n(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower().replace("ё", "е")).strip()


def _is_lat(t: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9'’]+", t))


def lat2cyr(t: str) -> str:
    out, i = [], 0
    while i < len(t):
        for a, b in _LAT2CYR:
            if t.startswith(a, i):
                out.append(b)
                i += len(a)
                break
        else:
            out.append(t[i])
            i += 1
    return "".join(out)


def cyr2lat(t: str) -> str:
    return "".join(_CYR2LAT.get(ch, ch) for ch in t)


def tokens(text: str) -> list[str]:
    return [t.replace("’", "'") for t in _TOKEN_RE.findall(_n(text))]


# ---------------------------------------------------------------------------
# Вид вещи
# ---------------------------------------------------------------------------
def _kind_of(text_norm: str) -> str:
    t = _POLO_BRAND_RE.sub(" ", text_norm)
    best: tuple[int, int, str] | None = None
    for prio, (kind, rx) in enumerate(_KIND_RX):
        m = rx.search(t)
        if m and (best is None or (m.start(), prio) < best[:2]):
            best = (m.start(), prio, kind)
    return best[2] if best else ""


def detect_kind(title: str, params: str = "", description: str = "") -> str:
    """Вид вещи по заголовку (первое «головное» слово), затем по параметрам и началу описания."""
    for src in (title, params, (description or "")[:160]):
        k = _kind_of(_n(src))
        if k:
            return k
    return ""


def accessory_ok(title: str) -> bool:
    """Аксессуар, который имеет смысл перепродавать (сумка, очки, кепка), а не носки / бельё / бижутерия."""
    t = _n(title)
    return not _ACC_JUNK_RE.search(t)


def normalize_kinds(kinds) -> list[str]:
    if isinstance(kinds, str):
        kinds = [k for k in re.split(r"[,\s;]+", kinds) if k]
    out: list[str] = []
    for k in kinds or []:
        k = str(k).strip().lower()
        if k in ITEM_KINDS and k not in out:
            out.append(k)
    return out


def kinds_item_type(kinds, item_type: str = "both") -> str:
    """Выбранные виды → тип для площадок: all (с аксессуарами) / clothing / footwear / both."""
    ks = normalize_kinds(kinds)
    if not ks:
        return (item_type or "both").lower()
    if any(k in ACCESSORY_KINDS for k in ks):
        return "all"
    has_fw = "footwear" in ks
    has_cl = any(k not in ("footwear",) for k in ks)
    if has_fw and has_cl:
        return "both"
    return "footwear" if has_fw else "clothing"


def kind_label(kind: str) -> str:
    v = ITEM_KINDS.get(kind)
    return f"{v[1]} {v[0]}" if v else ""


# ---------------------------------------------------------------------------
# Разбор запроса
# ---------------------------------------------------------------------------
# Слова, которые и вид вещи, и название модели: в запросе это модель («TNF Nuptse», «Ray-Ban Wayfarer»)
_MODEL_WORDS = {"nuptse", "wayfarer", "aviator", "авиатор", "вайфарер", "shell", "down", "polo", "поло", "knit"}
_GENERIC_TYPE = {"одежда", "одежду", "обувь", "вещь", "вещи", "шмот", "шмотки", "clothing", "wear", "apparel"}


def _is_type_word(tok: str) -> bool:
    if tok in _MODEL_WORDS or _FOOTWEAR_MODEL_RX.match(tok):
        return False
    return tok in _GENERIC_TYPE or bool(_kind_of(tok))


@lru_cache(maxsize=1)
def _alias_vocab() -> tuple[tuple[str, str], ...]:
    out = []
    for a, canon in BRAND_ALIASES.items():
        a = _n(a)
        if len(a.replace(" ", "")) >= 4:
            out.append((a, canon))
    return tuple(out)


@lru_cache(maxsize=1024)
def _is_model_word(f: str) -> bool:
    """Фрагмент запроса — известная модель (MODEL_ALIASES или однозначная модель большой базы)."""
    for rx, _canon in _MODEL_ALIAS_RX:
        m = rx.search(f)
        if m and m.group(0).strip() == f:
            return True
    try:
        from app import catalog

        hit = catalog.model_hits(f, limit=1)
    except Exception:  # noqa: BLE001
        return False
    return bool(hit) and len(hit[0][2]) >= len(f) - 2


def fuzzy_brand(fragment: str) -> tuple[str, str]:
    """Бренд с опечаткой: «rebook» → Reebok, «addidas» → Adidas, «balenciga» → Balenciaga. (бренд, алиас)."""
    f = _n(fragment)
    if len(f.replace(" ", "")) < 4 or f in _STOP:
        return "", ""
    if _is_model_word(f):
        return "", ""  # v5.9: «кортез» — модель Nike Cortez, а не опечатка в «кортейз» (Corteiz)
    best = (0.0, "", "")
    lat = _is_lat(f.replace(" ", "").replace("-", "").replace(".", ""))
    for a, canon in _alias_vocab():
        if a[0] != f[0] or _is_lat(a.replace(" ", "").replace("-", "").replace(".", "")) != lat:
            continue
        if abs(len(a) - len(f)) > 3:
            continue
        r = SequenceMatcher(None, f, a).ratio()
        need = 0.86 if len(f) <= 5 else 0.8
        if r >= need and r > best[0]:
            best = (r, canon, a)
    return best[1], best[2]


def _apply_model_aliases(text_norm: str) -> tuple[str, list[str]]:
    fixes = []
    for rx, canon in _MODEL_ALIAS_RX:
        m = rx.search(text_norm)
        if m and m.group(0).strip() != canon:
            fixes.append(f"{m.group(0).strip()} → {canon}")
            text_norm = rx.sub(canon, text_norm)
    return text_norm, fixes


_COLLAB_RX = re.compile(r"(?:^|\s)(?:x|х|×|collab|коллаб\w*)(?:\s|$)")


@lru_cache(maxsize=512)
def parse_part(part: str) -> dict:
    """
    Одна часть запроса (между запятыми) → {raw, brand, model, soft, kind, query, fixes}.
    model — обязательные слова модели (должны быть в объявлении), soft — желательные (цвет).
    """
    raw = (part or "").strip()
    t = _n(raw)
    fixes: list[str] = []
    brand = detect_brand(raw)
    spans = brand_alias_matches(" " + t + " ")
    rest = t
    brand_text = ""
    if brand and spans:
        # вырезаем написание бренда из запроса — остальное модель / вид
        s0 = " " + t + " "
        if _COLLAB_RX.search(t) and any(c == brand for _, _, c in spans):
            # v5.4.1: коллаб «Jordan 4 x Off-White» — второй бренд остаётся словом модели (раньше вырезались оба,
            # и под запрос подходил любой Off-White с цифрой 4)
            spans = [sp for sp in spans if sp[2] == brand]
        for st, en, _canon in sorted(spans, key=lambda x: -x[0]):
            brand_text = s0[st:en].strip() if not brand_text else brand_text
            s0 = s0[:st] + " " + s0[en:]
        rest = _n(s0)
        bt, bn = brand_text.replace("-", " "), _n(brand).replace("-", " ")
        if bt != bn and _is_lat(bt.replace(" ", "")) and SequenceMatcher(None, bt, bn).ratio() >= 0.8:
            fixes.append(f"{brand_text} → {brand}")  # алиас-опечатка из словаря («stone islend»)
    elif not brand:
        # опечатка в бренде: пробуем 3, 2 и 1 подряд идущих слова
        toks = t.split()
        done = False
        for size in (3, 2, 1):
            for i in range(0, max(0, len(toks) - size + 1)):
                frag = " ".join(toks[i:i + size])
                if any(_is_type_word(x) or x in _STOP for x in toks[i:i + size]):
                    continue
                cand, alias = fuzzy_brand(frag)
                if cand:
                    brand, brand_text = cand, frag
                    fixes.append(f"{frag} → {cand}")
                    rest = " ".join(toks[:i] + toks[i + size:])
                    done = True
                    break
            if done:
                break
    if brand and not spans and not brand_text:
        # бренд узнан по шаблону с опечаткой («Stone Islend») — исправляем и в строке запроса
        toks0 = rest.split()
        for size in (2, 3, 1):
            hit = False
            for i in range(0, max(0, len(toks0) - size + 1)):
                frag = " ".join(toks0[i:i + size])
                if detect_brand(frag) == brand and not any(_is_type_word(x) for x in toks0[i:i + size]):
                    brand_text = frag
                    if _n(frag) != _n(brand):
                        fixes.append(f"{frag} → {brand}")
                    rest = " ".join(toks0[:i] + toks0[i + size:])
                    hit = True
                    break
            if hit:
                break
    rest, mfix = _apply_model_aliases(rest)
    fixes += mfix
    kind = ""
    model: list[str] = []
    soft: list[str] = []
    prev_model = False
    for tok in tokens(rest):
        if len(tok) == 1 and tok.isalpha() and prev_model and tok not in _STOP:
            # v5.4.1: «Triple S», «Air Max 1 G» — буква модели приклеивается к предыдущему слову («triples»);
            # в объявлении «Triple S» / «Triple-S» / «TripleS» дают ту же склейку
            model[-1] += tok
            continue
        prev_model = False
        if tok in _STOP or (len(tok) < 2 and not tok.isdigit()):
            continue
        if _is_type_word(tok):
            if not kind:
                kind = _kind_of(tok)
            continue
        if tok in _SOFT:
            soft.append(tok)
            continue
        model.append(tok)
        prev_model = True
    # Канонические написания моделей из словаря («air force», «triple s») — одним токеном-фразой
    query_text = raw
    if fixes:
        q = rest
        if brand:
            q = f"{brand} {q}".strip()
        query_text = re.sub(r"\s+", " ", q).strip()
    cat_brand, cat_model, cat_band, alt = _catalog_model(raw, brand or "", model)
    return {
        "raw": raw, "brand": brand or "", "brand_text": brand_text, "model": model, "soft": soft, "kind": kind,
        "query": query_text, "fixes": fixes,
        # v5.9 📚 модель из большой базы: её другие написания тоже засчитываются («геобаскеты» ↔ «Geobasket»)
        "cat_brand": cat_brand, "cat_model": cat_model, "cat_band": cat_band, "alt": alt,
    }


def _catalog_model(raw: str, brand: str, model: list[str]) -> tuple[str, str, list[int], list[str]]:
    """(бренд, модель, [цена от, до], слова запроса, которые закрывает модель) по справочнику app/catalog."""
    if not model:
        return "", "", [], []
    try:
        from app import catalog

        hits = []
        for text in (raw, " ".join(model)):  # запрос как есть и после канонизации («геобаскеты» → «geobasket»)
            hits = catalog.model_hits(text, brand, limit=1) if brand else catalog.model_hits(text, limit=1)
            if hits:
                break
    except Exception:  # noqa: BLE001 — справочник не должен ломать разбор запроса
        return "", "", [], []
    if not hits:
        return "", "", [], []
    cb, m, found = hits[0]
    covered = [c for name in [found, m.name, *m.aliases] for c in tokens(name)]
    alt = [t for t in model if any(t == c or (len(c) >= 3 and (t.startswith(c) or c.startswith(t))) for c in covered)]
    if not alt:
        return "", "", [], []
    band = [m.lo, m.hi] if m.lo else []
    return cb, m.name, band, alt


def parse_query(query: str) -> list[dict]:
    return [parse_part(p) for p in (query or "").split(",") if p.strip()]


def fixed_query(query: str) -> str:
    """Запрос для площадки с исправленными опечатками («rebook instant pump» → «Reebok instapump»)."""
    parts = parse_query(query)
    return ", ".join(p["query"] for p in parts) if parts else (query or "")


def describe(query: str, kinds=None) -> dict:
    """Для подсказки под полем запроса: как программа поняла запрос."""
    parts = parse_query(query)
    ks = normalize_kinds(kinds)
    out = []
    for p in parts:
        bits = []
        if p["brand"]:
            bits.append(p["brand"])
        elif p.get("cat_brand"):
            bits.append(f"{p['cat_brand']} (по модели)")
        if p.get("cat_model"):
            band = p.get("cat_band") or []
            price = f", б/у ~{band[0] // 1000}–{band[1] // 1000} тыс. ₽" if len(band) == 2 else ""
            bits.append(f"модель «{p['cat_model']}»{price}")
        elif p["model"]:
            bits.append("модель «" + " ".join(p["model"]) + "»")
        if p["kind"]:
            bits.append(kind_label(p["kind"]))
        if p["soft"]:
            bits.append("желательно: " + ", ".join(p["soft"]))
        out.append({**p, "label": " · ".join(bits) or p["raw"], "strict": bool(p["model"] or p["kind"])})
    return {
        "parts": out,
        "kinds": [{"id": k, "label": kind_label(k)} for k in ks],
        "query": fixed_query(query),
        "item_type": kinds_item_type(ks),
        "strict": bool(ks) or any(x["strict"] for x in out),
    }


# ---------------------------------------------------------------------------
# Планирование запросов для площадок
# ---------------------------------------------------------------------------
def expand_query(query: str, kinds=None, step: int = 0, max_queries: int = 6) -> str:
    """
    Запрос пользователя + выбранные виды → строка запросов через запятую:
      * пусто + [jeans]               → «Diesel джинсы, Acne Studios джинсы, …» (ротация по кругу);
      * «Stone Island» + [jackets]    → «Stone Island куртка, Stone Island пуховик, Stone Island ветровка»;
      * «rebook instant pump»         → «Reebok instapump» (опечатки исправлены);
      * часть с моделью или своим видом («Bape shark», «Diesel джинсы») виды не дописывает.
    """
    ks = normalize_kinds(kinds)
    parts = parse_query(query)
    if not parts:
        if not ks:
            return ""
        per = max(1, max_queries // len(ks))
        out: list[str] = []
        for k in ks:
            pool = KIND_QUERIES.get(k) or []
            if not pool:
                continue
            for j in range(per):
                q = pool[(step * per + j) % len(pool)]
                if q not in out:
                    out.append(q)
        return ", ".join(out[:max_queries])
    plain = [p for p in parts if not p["model"] and not p["kind"]]
    if not ks or not plain:
        return ", ".join(p["query"] for p in parts)
    out = [p["query"] for p in parts if p not in plain]
    # Слова видов по кругу: сначала первое слово каждого вида у каждого бренда, затем вторые и т.д.
    words_by_kind = [list(ITEM_KINDS[k][2]) for k in ks]
    depth = max(len(w) for w in words_by_kind)
    combos: list[str] = []
    for d in range(depth):
        for p in plain:
            for words in words_by_kind:
                if d < len(words):
                    w = words[d]
                    combos.append(f"{w} {p['query']}" if w == "очки" else f"{p['query']} {w}")
    for c in combos:
        if len(out) >= max_queries:
            break
        if c not in out:
            out.append(c)
    return ", ".join(out[:max_queries])


# ---------------------------------------------------------------------------
# Проверка объявления
# ---------------------------------------------------------------------------
def _variants(tok: str) -> list[str]:
    v = [tok]
    if _is_lat(tok) and not tok.isdigit():
        c = lat2cyr(tok)
        v += [c, c.replace("у", "а")]
    elif not _is_lat(tok):
        v.append(cyr2lat(tok))
    return list(dict.fromkeys(x for x in v if x))


def _tok_match(q: str, lot_tokens: list[str]) -> bool:
    if any(ch.isdigit() for ch in q):
        # номера моделей — строго (990 ≠ 991, «v5» тоже важен): целиком или склейка соседних токенов
        return q in lot_tokens
    for v in _variants(q):
        for lt in lot_tokens:
            if lt == v:
                return True
            if len(v) >= 4 and len(lt) >= 4:
                if lt.startswith(v) or (v.startswith(lt) and len(lt) >= 5):
                    return True
                if len(v) >= 5 and v in lt:
                    return True  # «pump» в «instapump», «minion» в «minions»
                if lt[0] == v[0] and SequenceMatcher(None, v, lt).ratio() >= (0.75 if len(v) >= 4 else 0.9):
                    return True
            elif len(v) == 4 and len(lt) >= 4 and v in lt:
                return True
    return False


def _lot_tokens(text: str) -> list[str]:
    # те же исправления, что и в запросе: «форсы» → air force 1, «акула» → shark, «инстапамп» → instapump
    aliased, fx = _apply_model_aliases(_n(text))
    toks = tokens(text) + (tokens(aliased) if fx else [])
    joined = [toks[i] + toks[i + 1] for i in range(len(toks) - 1)]  # «insta pump» = «instapump», «xt 6» = «xt6»
    hyph = [t.replace("-", "") for t in re.findall(r"[a-zа-я0-9]+(?:-[a-zа-я0-9]+)+", _n(text))]
    return toks + joined + hyph


def match_part(item: dict, p: dict, lot_toks: list[str] | None = None, kind: str | None = None) -> dict:
    """Совпадение объявления с частью запроса: level full / partial / none, найденные и недостающие слова."""
    text = f"{item.get('title') or ''} {item.get('params') or ''} {item.get('description') or ''}"
    toks = lot_toks if lot_toks is not None else _lot_tokens(text)
    kind = kind if kind is not None else (item.get("kind") or detect_kind(item.get("title") or "", item.get("params") or ""))
    model = list(p["model"])
    flat = model  # «air force» / «insta pump» — соседние слова проверяем и склеенными
    hits, miss = [], []
    i = 0
    while i < len(flat):
        q = flat[i]
        if _tok_match(q, toks):
            hits.append(q)
        elif i + 1 < len(flat) and _tok_match(q + flat[i + 1], toks):
            hits += [q, flat[i + 1]]
            i += 1
        else:
            miss.append(q)
        i += 1
    if miss and p.get("cat_model") and any(q in p.get("alt", ()) for q in miss):
        try:
            from app import catalog

            if catalog.text_has_model(text, p["cat_brand"], p["cat_model"]):
                hits += [q for q in miss if q in p["alt"]]
                miss = [q for q in miss if q not in p["alt"]]
        except Exception:  # noqa: BLE001
            pass
    brand_ok = True
    if p["brand"]:
        ib = (item.get("brand") or "").lower()
        brand_ok = ib == p["brand"].lower() or (p["brand_text"] and _tok_match(p["brand_text"].replace(" ", ""), toks)) \
            or detect_brand(text).lower() == p["brand"].lower()
    kind_ok = (not p["kind"]) or kind == p["kind"] or (not kind and bool(_KIND_RX[KIND_ORDER.index(p["kind"])][1].search(_n(text))))
    soft_hits = [s for s in p["soft"] if _tok_match(s, toks)]
    if not kind_ok:
        level = "none"
    elif not model:
        level = "full" if brand_ok else "none"
    elif not miss:
        level = "full" if (brand_ok or len(model) >= 2) else "partial"
    elif hits and len(hits) * 2 >= len(model) and brand_ok and any(not any(c.isdigit() for c in h) for h in hits):
        level = "partial"  # v5.4.1: одной цифры («4», «90») мало — нужна хотя бы одна буквенная часть модели
    else:
        level = "none"
    return {"level": level, "hits": hits, "miss": miss, "brand_ok": bool(brand_ok), "kind_ok": kind_ok,
            "soft_hits": soft_hits, "part": p["raw"]}


_LEVEL_RANK = {"full": 2, "partial": 1, "none": 0}


def assess(item: dict, parts: list[dict], kinds=None) -> dict:
    """
    Итог по объявлению для всего запроса: ok (оставить), level, label (для причин/бейджа), kind.
    Если запрос «просто бренды» и виды не выбраны — ничего не ограничиваем (как раньше).
    """
    ks = normalize_kinds(kinds)
    kind = detect_kind(item.get("title") or "", item.get("params") or "", item.get("description") or "") \
        or ("footwear" if item.get("category") == "footwear" else "")
    item["kind"] = kind
    res = {"ok": True, "level": "", "label": "", "kind": kind, "reason": ""}
    if ks:
        if kind and kind not in ks:
            return {**res, "ok": False, "reason": f"не тот вид вещи ({kind_label(kind) or kind})"}
        if not kind:
            return {**res, "ok": False, "reason": "не тот вид вещи (не определён)"}
        if kind in ACCESSORY_KINDS and not accessory_ok(item.get("title") or ""):
            return {**res, "ok": False, "reason": "аксессуар не для ресейла"}
    strict = [p for p in parts if p["model"] or p["kind"]]
    if not parts or (not strict and not ks):
        return res
    text = f"{item.get('title') or ''} {item.get('params') or ''} {item.get('description') or ''}"
    toks = _lot_tokens(text)
    best = None
    for p in parts:
        m = match_part(item, p, toks, kind)
        if best is None or _LEVEL_RANK[m["level"]] > _LEVEL_RANK[best["level"]] \
                or (m["level"] == best["level"] and len(m["hits"]) > len(best["hits"])):
            best = m
    if not best or best["level"] == "none":
        why = "не та модель/вещь"
        if best and best["miss"]:
            why += " (нет: " + ", ".join(best["miss"][:3]) + ")"
        elif best and not best["kind_ok"]:
            why = "не тот вид вещи"
        elif best and not best["brand_ok"]:
            why = "другой бренд"
        return {**res, "ok": False, "level": "none", "reason": why}
    p = parse_part(best["part"])
    if not p["model"] and not p["kind"]:
        return {**res, "level": "", "label": ""}
    if best["level"] == "full":
        what = " ".join(p["model"]) or kind_label(p["kind"])
        lbl = f"🎯 Модель: {(p['brand'] + ' ') if p['brand'] else ''}{what}".strip() if p["model"] else \
            f"🎯 {kind_label(p['kind'])}{(' ' + p['brand']) if p['brand'] else ''}"
    else:
        lbl = ("≈ Похожая модель (нет: " + ", ".join(best["miss"][:3]) + ")") if best["miss"] else \
            "≈ Модель совпала, бренд в объявлении не указан"
    return {**res, "level": best["level"], "label": lbl}


def apply(items: list[dict], query: str, kinds=None) -> tuple[list[dict], list[tuple[dict, str]]]:
    """Оставляет только то, что ищут. Возвращает (оставленные, [(отсеянный, причина)])."""
    parts = parse_query(query)
    keep: list[dict] = []
    dropped: list[tuple[dict, str]] = []
    for it in items:
        a = assess(it, parts, kinds)
        if a["ok"]:
            if a["level"]:
                it["model_match"] = a["level"]
                it["model_label"] = a["label"]
            keep.append(it)
        else:
            dropped.append((it, a["reason"]))
    return keep, dropped


def reset_cache() -> None:
    parse_part.cache_clear()
    _alias_vocab.cache_clear()
    _is_model_word.cache_clear()
