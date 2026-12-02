"""
Движок фильтрации мусора, классификации (Одежда / Обувь) и оценки выгоды лотов.
"""
import re

from app.config import BRAND_ALIASES, TIER1_BRANDS

# Безопасные отрицания, которые пишут реальные продавцы оригиналов — вырезаем перед проверкой стоп-слов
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

# Стоп-фразы реплик, байеров «под заказ», оптовиков и магазинов пали
REPLICA_AND_SPAM_PHRASES = (
    "реплика",
    "копия",
    "люкс копия",
    "люкс качество",
    "качество люкс",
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
    "уточняйте размеры",
)

# Услуги, скупка, аренда, убитые вещи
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

# Если заголовок НАЧИНАЕТСЯ с продажи упаковки/фурнитуры/поиска
TITLE_JUNK_RE = re.compile(
    r"^\s*(коробк[аи]|пакет\b|пыльник|бирк[аи]|патч\b|пуговиц|шнурк|стельк|вешалк|плечик|чек\b|куплю\b|ищу\b|обменяю\b)",
    re.IGNORECASE,
)

# Магазинный размерный ряд в тексте («размеры 41-45», «размеры: 40, 41, 42, 43»)
SIZE_RUN_RE = re.compile(
    r"(размер[ыа]?\s*[:\-]?\s*\d{2}\s*[-–—/]\s*\d{2})|"
    r"(размер[ыа]?\s*[:\-]?\s*(?:s\s*,\s*m\s*,\s*l|\d{2}\s*,\s*\d{2}\s*,\s*\d{2}))",
    re.IGNORECASE,
)

KIDS_PHRASES = (
    "детские", "детская", "детский", "детское",
    "на мальчика", "на девочку", "для мальчика", "для девочки", "для малыша",
    "ясельный", "дошкольн",
    "рост 92", "рост 98", "рост 104", "рост 110", "рост 116",
    "рост 122", "рост 128", "рост 134", "рост 140", "рост 146",
)

# Ключи обуви
FOOTWEAR_KEYWORDS = (
    "кроссовк", "кеды", "кед ", "ботинк", "полуботинк", "туфл", "лофер",
    "мокасин", "слипон", "сапог", "полусапог", "сандал", "шлепанц", "шлёпанц",
    "сланц", "тапочк", "угги", "сникер", "бутс", "сороконожк", "футзалк",
    "берц", "челси", "дерби", "оксфорд", "топсайдер", "эспадриль", "мюли",
    "босоножк", "клоги", "сабо", "sneaker", "shoes", "boots", "loafers",
    "air max", "air force", "dunk low", "dunk high", "sb dunk",
    "jordan 1", "jordan 3", "jordan 4", "jordan 5", "jordan 11",
    "yeezy 350", "yeezy 500", "yeezy 700", "foam runner",
    "new balance 530", "new balance 550", "new balance 574", "new balance 990",
    "new balance 991", "new balance 992", "new balance 993", "new balance 1906",
    "new balance 2002", "2002r", "1906r", "salomon xt", "speedcross", "acs pro",
    "gel-kayano", "gel-nyc", "gel-1130", "martens 1460", "martens 1461",
    "adidas samba", "adidas gazelle", "adidas spezial", "adidas campus",
    "old skool", "chuck 70",
)

# Ключи одежды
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

# Явные аксессуары / бельё — отсекаем, когда нужны именно одежда и обувь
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
    "артикул", "родной патч",
)

BARGAIN_WORDS = (
    "срочно", "разгружаю гардероб", "разбор гардероба", "не подошел размер",
    "не подошёл размер", "подарили", "лежит без дела", "цена снижена",
    "отдаю дешево", "отдаю дёшево", "разумный торг", "быстрым торг",
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower().replace("ё", "е")).strip()


def _strip_safe_negations(text: str) -> str:
    cleaned = text
    for phrase in SAFE_NEGATIONS:
        cleaned = cleaned.replace(phrase.replace("ё", "е"), " ")
    return cleaned


def detect_brand(text: str) -> str:
    """Определяет каноническое название бренда в тексте."""
    t = _norm(text)
    items = sorted(BRAND_ALIASES.items(), key=lambda kv: -len(kv[0]))
    for alias, canonical in items:
        alias_norm = alias.lower().replace("ё", "е")
        if re.search(r"(?<![a-zа-я0-9])" + re.escape(alias_norm) + r"(?![a-zа-я0-9])", t):
            return canonical
    return ""


def classify_item_type(title: str, description: str = "", params: str = "") -> str:
    """
    Классифицирует объявление:
      'footwear' — обувь,
      'clothing' — одежда,
      'other'    — аксессуары / прочее / не определено.
    Приоритет у заголовка (в описании продавец может упоминать «подойдёт под джинсы/кроссовки»).
    """
    t_title = " " + _norm(title) + " "
    t_full = " " + _norm(f"{title} {params} {description}") + " "

    # 1) Сначала смотрим заголовок
    for kw in FOOTWEAR_KEYWORDS:
        if kw.replace("ё", "е") in t_title:
            return "footwear"
    for kw in CLOTHING_KEYWORDS:
        if kw.replace("ё", "е") in t_title:
            return "clothing"
    for kw in OTHER_ACCESSORY_KEYWORDS:
        if kw.replace("ё", "е") in t_title:
            return "other"

    # 2) Смотрим параметры Avito (например, размер обуви 42 / 43,5 vs размер одежды 48 (M))
    p_norm = _norm(params)
    if re.search(r"\b(xxs|xs|s|m|l|xl|xxl|2xl|3xl|44\s*\(xs\)|46\s*\(s\)|48\s*\(m\)|50\s*\(l\)|52\s*\(xl\))\b", p_norm):
        return "clothing"
    if re.search(r"\b(3[6-9]|4[0-6])(?:[.,]5)?\s*(?:eur|eu|ru|размер)?\b", p_norm) and not re.search(r"\([smlxl]+\)", p_norm):
        # Если бренд обувной или в полном тексте есть слово про обувь/стельку
        if any(w in t_full for w in ("стельк", "подошв", "пару", "пара ", "us ", "uk ", "cm", "см")):
            return "footwear"

    # 3) Полный текст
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
    """Извлекает размер одежды или обуви из параметров карточки Avito, заголовка или описания."""
    for src in (params, title, description):
        if not src:
            continue
        # Формат Avito для одежды: "48 (M)", "50 (L)"
        m = re.search(r"\b(\d{2}\s*\((?:XXS|XS|S|M|L|XL|XXL|2XL|3XL)\))", src, re.IGNORECASE)
        if m:
            return m.group(1).upper()
        # "размер L", "р-р 43", "size M"
        m = re.search(
            r"(?:размер|size|р-р|р\.)\s*[:\-]?\s*(XXS|XS|S|M|L|XL|XXL|2XL|3XL|(?:3[5-9]|4[0-8]|5[0-6])(?:[.,]5)?)\b",
            src,
            re.IGNORECASE,
        )
        if m:
            return m.group(1).upper().replace(",", ".")
        # Обратный порядок: "43 размер", "42,5 р-р", "L размер"
        m = re.search(
            r"\b(XXS|XS|S|M|L|XL|XXL|2XL|3XL|(?:3[5-9]|4[0-8]|5[0-6])(?:[.,]5)?)\s*(?:размер[а]?|р-р)\b",
            src,
            re.IGNORECASE,
        )
        if m:
            return m.group(1).upper().replace(",", ".")
        # В параметрах Avito часто просто стоит "42" или "43,5" или "L"
        if src is params:
            first_part = src.split("·")[0].split(",")[0].strip()
            if re.fullmatch(r"(?:XXS|XS|S|M|L|XL|XXL|2XL|3XL|\d{2}(?:[.,]5)?)", first_part, re.IGNORECASE):
                return first_part.upper().replace(",", ".")
    # Короткий буквенный размер в конце заголовка: ", M" / " L"
    m = re.search(r"[\s,/(-](XXS|XS|S|M|L|XL|XXL|2XL)\s*\)?$", (title or "").strip(), re.IGNORECASE)
    if m:
        return m.group(1).upper()
    return ""


def is_junk_listing(
    listing: dict,
    extra_exclude: str = "",
    allow_kids: bool = False,
    strict_clothing_footwear: bool = True,
) -> tuple[bool, str]:
    """
    Отсеивает мусор: фейки/реплики, байеров под заказ, размерные ряды магазинов,
    пустые коробки/пакеты/патчи, услуги, детские вещи и нецелевые аксессуары.
    Возвращает (True, причина) если лот — мусор.
    """
    title = (listing.get("title") or "").strip()
    desc = (listing.get("description") or "").strip()
    params = (listing.get("params") or "").strip()
    price = listing.get("price")

    if not title or len(title) < 3:
        return True, "пустой заголовок"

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
        # Если заголовок явно содержит аксессуар — точно отсекаем;
        # если просто редкое название модели (например «Stone Island Ghost Piece»), пропускаем как одежду при наличии бренда
        t_words = " " + title_norm + " "
        if any(ak.replace("ё", "е") in t_words for ak in OTHER_ACCESSORY_KEYWORDS):
            return True, "аксессуар (не одежда/обувь)"

    return False, ""


def score_against_filter(listing: dict, f: dict | None = None) -> tuple[int, list[str], bool]:
    """
    Оценивает объявление для ресейлера по шкале 0..100.
    Работает как по конкретному фильтру `f`, так и универсально (при ручном скане, когда `f=None` или виртуальный).
    Возвращает (score, reasons, passed).
    """
    f = f or {}
    reasons: list[str] = []
    score = 20  # базовая оценка прошедшего анти-мусор реального объявления

    title = listing.get("title") or ""
    desc = listing.get("description") or ""
    params = listing.get("params") or ""
    price = listing.get("price") or 0
    text = _norm(f"{title} {desc} {params}")
    cleaned_text = _strip_safe_negations(text)

    # 1) Проверка стоп-слов фильтра
    exc = [k.strip().lower().replace("ё", "е") for k in (f.get("exclude_keywords") or "").split(",") if k.strip()]
    for k in exc:
        if k in cleaned_text:
            return 0, [f"Стоп-слово: {k}"], False

    # 2) Проверка типа вещи (Одежда / Обувь)
    cat = listing.get("category") or classify_item_type(title, desc, params)
    wanted_type = (f.get("item_type") or "both").lower()
    if wanted_type == "clothing" and cat == "footwear":
        return 0, ["Не подходит тип (нужна одежда)"], False
    if wanted_type == "footwear" and cat == "clothing":
        return 0, ["Не подходит тип (нужна обувь)"], False

    if cat == "clothing":
        reasons.append("Категория: одежда")
    elif cat == "footwear":
        reasons.append("Категория: обувь")

    # 3) Проверка границ цены (жёсткий фильтр, если заданы в ручном скане/фильтре)
    minp = f.get("min_price")
    maxp = f.get("max_price")
    if minp and price < minp:
        return 0, [f"Цена ниже {minp} ₽"], False
    if maxp and price > maxp:
        return 0, [f"Цена выше {maxp} ₽"], False

    # 4) Определение бренда
    detected_brand = listing.get("brand") or detect_brand(f"{title} {desc}")
    filter_brands = [b.strip().lower().replace("ё", "е") for b in (f.get("brands") or "").split(",") if b.strip()]

    if filter_brands:
        matched_fb = next((b for b in filter_brands if b in text or (detected_brand and detected_brand.lower() == b)), None)
        if matched_fb:
            score += 35
            reasons.append(f"Бренд: {detected_brand or matched_fb}")
        else:
            score -= 15
    elif detected_brand:
        bonus = 35 if detected_brand in TIER1_BRANDS else 25
        score += bonus
        reasons.append(f"Бренд: {detected_brand}")

    # 5) Ключевые слова фильтра
    inc = [k.strip().lower().replace("ё", "е") for k in (f.get("include_keywords") or "").split(",") if k.strip()]
    for k in inc:
        if k in text:
            score += 10
            reasons.append(f"Ключ: {k}")

    # 6) Оценка привлекательности цены
    if maxp:
        score += 15
        if price <= maxp * 0.65:
            score += 15
            reasons.append(f"Выгодная цена ({price} ₽ при лимите {maxp} ₽)")
    else:
        # Авто-оценка цены для перекупа без заданного потолка
        ref_ceiling = 14000 if detected_brand in TIER1_BRANDS else 7500
        if 500 <= price <= ref_ceiling * 0.55:
            score += 22
            reasons.append("Низкая цена для бренда")
        elif price <= ref_ceiling:
            score += 12
            reasons.append("Адекватная цена под ресейл")

    # 7) Позитивные маркеры оригинала и срочной продажи
    auth_hits = [w.strip() for w in AUTH_POSITIVE_WORDS if w.replace("ё", "е") in text]
    if auth_hits:
        score += 12
        reasons.append(f"Маркер оригинала ({auth_hits[0]})")

    bargain_hits = [w.strip() for w in BARGAIN_WORDS if w.replace("ё", "е") in text]
    if bargain_hits:
        score += 10
        reasons.append(f"Мотивированный продавец ({bargain_hits[0]})")

    # 8) Размер и состояние
    item_size = listing.get("size") or extract_size(title, desc, params)
    wanted_size = (f.get("size") or "").strip().lower()
    if wanted_size:
        wanted_parts = [s.strip() for s in wanted_size.split(",") if s.strip()]
        if any(ws in _norm(f"{item_size} {title} {params}") for ws in wanted_parts):
            score += 10
            reasons.append(f"Размер совпадает ({item_size or wanted_size.upper()})")
        else:
            return 0, [f"Не тот размер (нужен {wanted_size.upper()})"], False

    cond = f.get("condition") or "any"
    if cond == "new":
        if any(w in text for w in ("новое", "новый", "новая", "новые", "с биркой", "nwt")):
            score += 6
            reasons.append("Состояние: новое")
        else:
            return 0, ["Нужно только новое"], False

    if listing.get("image_url"):
        score += 4

    return max(0, min(100, score)), reasons, True


def best_filter_for_listing(listing: dict, filters: list[dict]):
    """Находит лучший подходящий фильтр для импортированного лота."""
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
