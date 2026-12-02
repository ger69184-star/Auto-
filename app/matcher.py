"""
Интеллектуальный фильтр мусора, детектор нюансов состояния, классификатор
(👕 Одежда / 👟 Обувь) и скоринг ресейл-потенциала лотов Avito.
"""
import re

from app.config import BRAND_ALIASES, BRAND_EST_RESALE, TIER1_BRANDS

SAFE_NEGATIONS = (
    "не реплика",
    "не копия",
    "не паль",
    "не подделка",
    "не фейк",
    "никаких копий",
    "никаких реплик",
    "копия не интересует",
    "копии не предлагать",
    "обмен не интересует",
    "обмен не предлагать",
    "обмена нет",
    "без обмена",
    "не на обмен",
)

SAFE_CONDITION_NEGATIONS = (
    "без нюансов",
    "нюансов нет",
    "без дефектов",
    "дефектов нет",
    "без пятен",
    "пятен нет",
    "без дыр",
    "дыр нет",
    "без потертостей",
    "без потёртостей",
    "без зацепок",
    "без катышек",
    "без катышков",
    "не выцвел",
    "не растянут",
)

NUANCE_PATTERNS = (
    ("нюанс", "нюанс"),
    ("дефект", "дефект"),
    ("пятн", "пятно"),
    ("дырк", "дырка"),
    ("дырочк", "микро-дырочка"),
    ("потертост", "потёртости"),
    ("зацепк", "зацепка"),
    ("катышк", "катышки"),
    ("выцвел", "выцвел цвет"),
    ("без патча", "без патча"),
    ("патч утерян", "без патча"),
    ("молния заедает", "проблема с молнией"),
    ("сломана молния", "сломана молния"),
    ("требует стирки", "требует стирки"),
    ("требует химчистки", "нужна химчистка"),
)

REPLICA_AND_SPAM_PHRASES = (
    "реплика",
    "копия",
    "люкс копия",
    "люкс качество",
    "качество люкс",
    "топ качество",
    "фабричное качество",
    "1:1",
    "1 в 1",
    "1к1",
    "ааа+",
    "aaa+",
    "паль",
    "палево",
    "дубликат",
    "не оригинал",
    "неоригинал",
    "фейк",
    "в стиле ",
    "под заказ",
    "на заказ из",
    "привезу под заказ",
    "выкуп с poizon",
    "выкуп пойзон",
    "заказ с пойзон",
    "доставка с poizon",
    "услуги байера",
    "оптом",
    "мелкий опт",
    "дропшиппинг",
    "прямой поставщик",
    "все размеры в наличии",
    "размерный ряд",
    "много размеров",
    "наличие размеров уточняйте",
    "уточняйте размеры",
)

SERVICE_AND_TRASH_PHRASES = (
    "продано",
    "услуга",
    "прокат",
    "в аренду",
    "сдам в аренду",
    "ремонт обуви",
    "ремонт одежды",
    "химчистка",
    "ателье",
    "индивидуальный пошив",
    "на запчасти",
    "на тряпки",
    "под восстановление",
    "отдам даром",
    "только обмен",
    "коробка от ",
    "пустая коробка",
    "пакет цум",
    "пакет длт",
    "бумажный пакет",
    "патч отдельно",
    "только патч",
    "пуговицы для",
    "навесная бирка",
    "парфюм",
    "туалетная вода",
    "духи ",
    "чехол для iphone",
    "чехол на айфон",
)

TITLE_JUNK_RE = re.compile(
    r"^\s*(коробк[аи]|пакет\b|пыльник|бирк[аи]|патч\b|пуговиц|шнурк|стельк|вешалк|плечик|чек\b|куплю\b|ищу\b|обменяю\b)",
    re.IGNORECASE,
)

SIZE_RUN_RE = re.compile(
    r"(размер[ыа]?\s*[:\-]?\s*\d{2}\s*[-–—/]\s*\d{2})|"
    r"(размер[ыа]?\s*[:\-]?\s*(?:s\s*,\s*m\s*,\s*l|\d{2}\s*,\s*\d{2}\s*,\s*\d{2}))",
    re.IGNORECASE,
)

KIDS_PHRASES = (
    "детские", "детская", "детский", "детское",
    "на мальчика", "на девочку", "для мальчика", "для девочки", "для малыша",
    "ясельный", "дошкольн", "школьная форма",
    "рост 92", "рост 98", "рост 104", "рост 110", "рост 116",
    "рост 122", "рост 128", "рост 134", "рост 140", "рост 146",
)

FOOTWEAR_KEYWORDS = (
    "кроссовк", "кеды", "кед ", "ботинк", "полуботинк", "туфл", "лофер",
    "мокасин", "слипон", "сапог", "полусапог", "сандал", "шлепанц", "шлёпанц",
    "сланц", "тапочк", "угги", "сникер", "бутс", "сороконожк", "футзалк",
    "берц", "челси", "дерби", "оксфорд", "топсайдер", "эспадриль", "мюли",
    "босоножк", "клоги", "сабо", "sneaker", "shoes", "boots", "loafers",
    "wallabee", "валлаби", "air max", "air force", "dunk low", "dunk high",
    "sb dunk", "jordan 1", "jordan 3", "jordan 4", "jordan 5", "jordan 11",
    "yeezy 350", "yeezy 500", "yeezy 700", "foam runner",
    "new balance 530", "new balance 550", "new balance 574", "new balance 990",
    "new balance 991", "new balance 992", "new balance 993", "new balance 1906",
    "new balance 2002", "2002r", "1906r", "salomon xt", "speedcross", "acs pro",
    "gel-kayano", "gel-nyc", "gel-1130", "martens 1460", "martens 1461",
    "adidas samba", "adidas gazelle", "adidas spezial", "adidas campus",
    "old skool", "chuck 70",
)

CLOTHING_KEYWORDS = (
    "куртк", "пуховик", "ветровк", "парка", "парку", "пальто", "полупальто",
    "плащ", "тренч", "бомбер", "анорак", "жилет", "безрукавк", "овершот",
    "штормовк", "мембран", "дубленк", "дублёнк", "шуба", "полушубок", "косух",
    "худи", "зип-худи", "зипк", "толстовк", "свитшот", "кофт", "пайта",
    "свитер", "джемпер", "пуловер", "кардиган", "водолазк", "лонгслив",
    "флиск", "флисов", "футболк", "тишк", "поло ", "майк", "рубашк", "сорочк",
    "джинс", "брюк", "штан", "джоггер", "карго", "чинос", "слакс", "шорт",
    "бридж", "олимпийк", "мастерк", "спортивный костюм", "костюм", "пиджак",
    "блейзер", "жакет", "плать", "сарафан", "юбк", "комбинезон",
    "hoodie", "sweatshirt", "jacket", "puffer", "parka", "overshirt", "smock",
    "fleece", "cardigan", "sweater", "knit", "jeans", "trousers", "pants",
    "cargo", "shorts", "t-shirt", "tee ", "polo ", "shirt", "coat", "vest",
)

OTHER_ACCESSORY_KEYWORDS = (
    "сумка", "сумочка", "рюкзак", "барсетка", "клатч", "шоппер", "кроссбоди",
    "кошелек", "кошелёк", "портмоне", "картхолдер", "ремень", "пояс ",
    "очки", "оправа", "часы ", "браслет", "кольцо ", "цепочка", "подвеска",
    "серьги", "шапка", "кепка", "бейсболка", "панама", "шарф", "платок",
    "перчатки", "варежки", "галстук", "бабочка", "носки", "гольфы",
    "трусы", "боксеры", "нижнее белье", "нижнее бельё", "бюстгальтер",
    "зонт", "чемодан", "дорожная сумка", "брелок",
)

AUTH_POSITIVE_WORDS = (
    "оригинал", "ориг ", "100% оригинал", "строго оригинал", "любые проверки",
    "легит", "legit", "certilogo", "clg", "чек ", "с биркой", "новые с биркой",
    "артикул", "родной патч", "куплен в цум", "куплен за границей",
)

BARGAIN_WORDS = (
    "срочно", "разгружаю гардероб", "разбор гардероба", "не подошел размер",
    "не подошёл размер", "подарили", "лежит без дела", "цена снижена",
    "отдаю дешево", "отдаю дёшево", "разумный торг", "быстрым торг", "переезд",
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower().replace("ё", "е")).strip()


def _strip_safe_negations(text: str) -> str:
    cleaned = text
    for phrase in SAFE_NEGATIONS:
        cleaned = cleaned.replace(phrase.replace("ё", "е"), " ")
    return cleaned


_NEGATED_COND_RE = re.compile(
    r"\bбез\s+(?:каких[-\s]*либо\s+|видимых\s+)?"
    r"(?:нюансов|дефектов|пятен|дыр|дырок|потертостей|зацепок|катышек|катышков|следов\s+носки)"
    r"(?:\s*(?:,|и|или|/)\s*(?:нюансов|дефектов|пятен|дыр|дырок|потертостей|зацепок|катышек|катышков|следов\s+носки))*",
    re.IGNORECASE,
)


def detect_nuances(title: str, description: str = "") -> list[str]:
    """Находит упоминания дефектов/нюансов состояния, игнорируя фразы «без пятен и нюансов»."""
    txt = _norm(f"{title} {description}")
    txt = _NEGATED_COND_RE.sub(" ", txt)
    for safe in SAFE_CONDITION_NEGATIONS:
        txt = txt.replace(safe.replace("ё", "е"), " ")
    found: list[str] = []
    for needle, label in NUANCE_PATTERNS:
        if needle.replace("ё", "е") in txt and label not in found:
            found.append(label)
    return found


def detect_brand(text: str) -> str:
    t = " " + _norm(text) + " "
    items = sorted(BRAND_ALIASES.items(), key=lambda kv: -len(kv[0]))
    for alias, canonical in items:
        alias_norm = alias.strip().lower().replace("ё", "е")
        if not alias_norm:
            continue
        if re.search(r"(?<![a-zа-я0-9])" + re.escape(alias_norm) + r"(?![a-zа-я0-9])", t):
            return canonical
    return ""


def classify_item_type(title: str, description: str = "", params: str = "") -> str:
    t_title = " " + _norm(title) + " "
    t_full = " " + _norm(f"{title} {params} {description}") + " "

    for kw in FOOTWEAR_KEYWORDS:
        if kw.replace("ё", "е") in t_title:
            return "footwear"
    for kw in CLOTHING_KEYWORDS:
        if kw.replace("ё", "е") in t_title:
            return "clothing"
    for kw in OTHER_ACCESSORY_KEYWORDS:
        if kw.replace("ё", "е") in t_title:
            return "other"

    p_norm = _norm(params)
    if re.search(r"\b(xxs|xs|s|m|l|xl|xxl|2xl|3xl|44\s*\(xs\)|46\s*\(s\)|48\s*\(m\)|50\s*\(l\)|52\s*\(xl\))\b", p_norm):
        return "clothing"
    if re.search(r"\b(3[6-9]|4[0-6])(?:[.,]5)?\s*(?:eur|eu|ru|размер)?\b", p_norm) and not re.search(r"\([smlxl]+\)", p_norm):
        if any(w in t_full for w in ("стельк", "подошв", "пару", "пара ", "us ", "uk ", "cm", "см")):
            return "footwear"

    for kw in FOOTWEAR_KEYWORDS:
        if kw.replace("ё", "е") in t_full:
            return "footwear"
    for kw in CLOTHING_KEYWORDS:
        if kw.replace("ё", "е") in t_full:
            return "clothing"
    for kw in OTHER_ACCESSORY_KEYWORDS:
        if kw.replace("ё", "е") in t_full:
            return "other"

    return "other"


def extract_size(title: str, description: str = "", params: str = "") -> str:
    for src in (params, title, description):
        if not src:
            continue
        m = re.search(r"\b(\d{2}\s*\((?:XXS|XS|S|M|L|XL|XXL|2XL|3XL)\))", src, re.IGNORECASE)
        if m:
            return m.group(1).upper()
        m = re.search(
            r"(?:размер|size|р-р|р\.)\s*[:\-]?\s*(XXS|XS|S|M|L|XL|XXL|2XL|3XL|(?:3[5-9]|4[0-8]|5[0-6])(?:[.,]5)?)\b",
            src,
            re.IGNORECASE,
        )
        if m:
            return m.group(1).upper().replace(",", ".")
        m = re.search(
            r"\b(XXS|XS|S|M|L|XL|XXL|2XL|3XL|(?:3[5-9]|4[0-8]|5[0-6])(?:[.,]5)?)\s*(?:размер[а]?|р-р)\b",
            src,
            re.IGNORECASE,
        )
        if m:
            return m.group(1).upper().replace(",", ".")
        if src is params:
            first_part = src.split("·")[0].split(",")[0].strip()
            if re.fullmatch(r"(?:XXS|XS|S|M|L|XL|XXL|2XL|3XL|\d{2}(?:[.,]5)?)", first_part, re.IGNORECASE):
                return first_part.upper().replace(",", ".")
    m = re.search(r"[\s,/(-](XXS|XS|S|M|L|XL|XXL|2XL)\s*\)?$", (title or "").strip(), re.IGNORECASE)
    if m:
        return m.group(1).upper()
    return ""


def is_junk_listing(
    listing: dict,
    extra_exclude: str = "",
    allow_kids: bool = False,
    strict_clothing_footwear: bool = True,
    blocked_sellers: list[str] | None = None,
) -> tuple[bool, str]:
    title = (listing.get("title") or "").strip()
    desc = (listing.get("description") or "").strip()
    params = (listing.get("params") or "").strip()
    seller = (listing.get("seller") or "").strip().lower()
    price = listing.get("price")

    if not title or len(title) < 3:
        return True, "пустой заголовок"

    if blocked_sellers and seller:
        for bs in blocked_sellers:
            if bs.strip().lower() and bs.strip().lower() in seller:
                return True, f"продавец в ЧС ({bs})"

    if price is None or price < 300:
        return True, "фейковая/договорная цена (< 300 ₽)"
    if price > 500_000:
        return True, "аномальная цена"

    title_norm = _norm(title)
    if TITLE_JUNK_RE.search(title_norm):
        return True, "упаковка/фурнитура/скупка"

    cleaned_text = _strip_safe_negations(_norm(f"{title} {desc}"))

    for phrase in REPLICA_AND_SPAM_PHRASES:
        p = phrase.replace("ё", "е")
        if p in cleaned_text:
            return True, f"реплика/спам ({phrase.strip()})"

    if SIZE_RUN_RE.search(cleaned_text):
        return True, "магазинный размерный ряд"

    for phrase in SERVICE_AND_TRASH_PHRASES:
        p = phrase.replace("ё", "е")
        if p in cleaned_text:
            return True, f"мусор/услуга ({phrase.strip()})"

    if not allow_kids:
        for kp in KIDS_PHRASES:
            if kp.replace("ё", "е") in cleaned_text:
                return True, "детская вещь"

    if extra_exclude:
        for kw in (k.strip().lower().replace("ё", "е") for k in extra_exclude.split(",") if k.strip()):
            if kw and kw in cleaned_text:
                return True, f"стоп-слово ({kw})"

    cat = listing.get("category") or classify_item_type(title, desc, params)
    if strict_clothing_footwear and cat == "other":
        t_words = " " + title_norm + " "
        if any(ak.replace("ё", "е") in t_words for ak in OTHER_ACCESSORY_KEYWORDS):
            return True, "аксессуар (не одежда/обувь)"

    return False, ""


def score_against_filter(listing: dict, f: dict | None = None) -> tuple[int, list[str], bool]:
    f = f or {}
    reasons: list[str] = []
    score = 20

    title = listing.get("title") or ""
    desc = listing.get("description") or ""
    params = listing.get("params") or ""
    price = listing.get("price") or 0
    text = _norm(f"{title} {desc} {params}")
    cleaned_text = _strip_safe_negations(text)

    exc = [k.strip().lower().replace("ё", "е") for k in (f.get("exclude_keywords") or "").split(",") if k.strip()]
    for k in exc:
        if k in cleaned_text:
            return 0, [f"Стоп-слово: {k}"], False

    if f.get("only_delivery") and not listing.get("has_delivery"):
        return 0, ["Без Avito Доставки"], False

    cat = listing.get("category") or classify_item_type(title, desc, params)
    wanted_type = (f.get("item_type") or "both").lower()
    if wanted_type == "clothing" and cat == "footwear":
        return 0, ["Нужна одежда"], False
    if wanted_type == "footwear" and cat == "clothing":
        return 0, ["Нужна обувь"], False

    minp = f.get("min_price")
    maxp = f.get("max_price")
    if minp and price < minp:
        return 0, [f"Цена ниже {minp} ₽"], False
    if maxp and price > maxp:
        return 0, [f"Цена выше {maxp} ₽"], False

    detected_brand = listing.get("brand") or detect_brand(f"{title} {desc}")
    filter_brands = [b.strip().lower().replace("ё", "е") for b in (f.get("brands") or "").split(",") if b.strip()]

    if filter_brands:
        def _brand_matches(fb: str) -> bool:
            if fb in text:
                return True
            if detected_brand:
                if detected_brand.lower() == fb:
                    return True
                fb_canon = detect_brand(fb)
                if fb_canon and fb_canon.lower() == detected_brand.lower():
                    return True
            return False

        matched_fb = next((b for b in filter_brands if _brand_matches(b)), None)
        if matched_fb:
            score += 34
            reasons.append(f"Бренд: {detected_brand or matched_fb}")
        else:
            score -= 12
    elif detected_brand:
        bonus = 34 if detected_brand in TIER1_BRANDS else 24
        score += bonus
        reasons.append(f"Бренд: {detected_brand}")

    inc = [k.strip().lower().replace("ё", "е") for k in (f.get("include_keywords") or "").split(",") if k.strip()]
    for k in inc:
        if k in text:
            score += 10
            reasons.append(f"Ключ: {k}")

    # Оценка маржинальности от рыночного ориентира бренда или лимита фильтра
    est_market = BRAND_EST_RESALE.get(detected_brand or "")
    if est_market and price > 0:
        ratio = price / est_market
        if ratio <= 0.45:
            score += 24
            reasons.append(f"Сильно ниже рынка (~{est_market} ₽)")
        elif ratio <= 0.72:
            score += 15
            reasons.append(f"Выгоднее рынка (~{est_market} ₽)")
    elif maxp:
        score += 12
        if price <= maxp * 0.65:
            score += 14
            reasons.append(f"Хороший запас по цене (≤ {maxp} ₽)")
    else:
        ref_ceiling = 14000 if detected_brand in TIER1_BRANDS else 7500
        if 500 <= price <= ref_ceiling * 0.55:
            score += 20
            reasons.append("Низкая цена для бренда")
        elif price <= ref_ceiling:
            score += 10

    auth_hits = [w.strip() for w in AUTH_POSITIVE_WORDS if w.replace("ё", "е") in text]
    if auth_hits:
        score += 12
        reasons.append(f"Маркер оригинала ({auth_hits[0]})")

    bargain_hits = [w.strip() for w in BARGAIN_WORDS if w.replace("ё", "е") in text]
    if bargain_hits:
        score += 9
        reasons.append(f"Срочная продажа ({bargain_hits[0]})")

    item_size = listing.get("size") or extract_size(title, desc, params)
    wanted_size = (f.get("size") or "").strip().lower().replace(",", " ")
    if wanted_size:
        wanted_parts = [s.strip() for s in re.split(r"[\s,;]+", (f.get("size") or "").lower().replace("ё", "е")) if s.strip()]
        size_haystack = _norm(f"{item_size} {params}") if item_size else _norm(f"{title} {params}")

        def _has_exact_size(ws: str) -> bool:
            pat = r"(?<![a-zа-я0-9])" + re.escape(ws.replace(",", ".")) + r"(?![a-zа-я0-9])"
            return bool(re.search(pat, size_haystack.replace(",", ".")))

        if any(_has_exact_size(ws) for ws in wanted_parts):
            score += 10
            reasons.append(f"Размер: {item_size or (f.get('size') or '').upper()}")
        else:
            return 0, [f"Не тот размер (нужен {(f.get('size') or '').upper()})"], False

    cond = f.get("condition") or "any"
    if cond == "new":
        if any(w in text for w in ("новое", "новый", "новая", "новые", "с биркой", "nwt")):
            score += 6
            reasons.append("Новое с биркой")
        else:
            return 0, ["Нужно только новое"], False

    if listing.get("has_delivery"):
        score += 4
        reasons.append("Есть Avito Доставка")

    imgs = listing.get("images") or []
    if len(imgs) >= 3:
        score += 3
    elif listing.get("image_url"):
        score += 2

    nuances = listing.get("nuances")
    if nuances is None:
        nuances = detect_nuances(title, desc)
    if nuances:
        score -= 5

    return max(0, min(100, score)), reasons, True


def best_filter_for_listing(listing: dict, filters: list[dict]):
    best = None
    best_score = -1
    best_reasons: list[str] = []
    for f in filters:
        if not f.get("enabled", 1):
            continue
        s, reasons, passed = score_against_filter(listing, f)
        if passed and s > best_score:
            best_score = s
            best = f
            best_reasons = reasons
    if best is None:
        s, reasons, _ = score_against_filter(listing, None)
        return None, s, reasons
    return best, best_score, best_reasons
