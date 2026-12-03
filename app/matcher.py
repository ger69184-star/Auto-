"""
Интеллектуальный фильтр мусора, авто-оценка состояния (4..10/10),
классификатор (👕 Одежда / 👟 Обувь), точный расчёт чистой маржи
и прогноз срока продажи лотов на Avito.
"""
import re

from app.config import (
    BRAND_ALIASES,
    BRAND_EST_RESALE,
    FAST_LIQUIDITY_BRANDS,
    NICHE_ARCHIVE_BRANDS,
    TIER1_BRANDS,
)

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
    "без следов носки",
    "следов носки нет",
    "не выцвел",
    "не растянут",
)

NUANCE_PATTERNS = (
    ("нюанс", "нюанс"),
    ("дефект", "дефект"),
    ("пятн", "пятно"),
    ("дырк", "дырка"),
    ("дырочк", "микро-дырочка"),
    ("прожег", "прожёг"),
    ("прожог", "прожёг"),
    ("порыв", "надрыв"),
    ("надрыв", "надрыв"),
    ("потертост", "потёртости"),
    ("зацепк", "зацепка"),
    ("катышк", "катышки"),
    ("выцвел", "выцвел цвет"),
    ("стерта подошв", "стёрта подошва"),
    ("треснула подошв", "трещина подошвы"),
    ("задники протерт", "протёрты задники"),
    ("без патча", "без патча"),
    ("патч утерян", "без патча"),
    ("молния заедает", "проблема с молнией"),
    ("сломана молния", "сломана молния"),
    ("требует стирки", "требует стирки"),
    ("требует химчистки", "нужна химчистка"),
    ("нужна химчистка", "нужна химчистка"),
)

SEVERE_NUANCES = {
    "дырка", "микро-дырочка", "прожёг", "надрыв", "пятно",
    "без патча", "сломана молния", "стёрта подошва",
    "трещина подошвы", "протёрты задники", "нужна химчистка",
}

REPLICA_AND_SPAM_PHRASES = (
    "реплика",
    "копия",
    "люкс копия",
    "люкс качество",
    "качество люкс",
    "топ качество",
    "фабричное качество",
    "премиум качество",
    "качество 1:1",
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
    "босоножк", "клоги", "сабо", "sneaker", "shoes", "boots", "loafers", "runners",
    "wallabee", "валлаби", "air max", "air force", "dunk low", "dunk high",
    "sb dunk", "vomero", "vapormax", "shox", "jordan 1", "jordan 3", "jordan 4",
    "jordan 5", "jordan 11", "yeezy 350", "yeezy 500", "yeezy 700", "foam runner",
    "new balance 530", "new balance 550", "new balance 574", "new balance 990",
    "new balance 991", "new balance 992", "new balance 993", "new balance 1906",
    "new balance 2002", "2002r", "1906r", "salomon xt", "xt-6", "xt-4", "speedcross",
    "acs pro", "gel-kayano", "gel-nyc", "gel-1130", "martens 1460", "martens 1461",
    "adidas samba", "adidas gazelle", "adidas spezial", "adidas campus",
    "old skool", "chuck 70", "ozweego", "detroit runner", "response trail",
    "cylone", "anteei", "cylon", "geobasket", "ramones", "turbodrk", "drkstar",
    "tabi", "replica gat", "triple s", "track", "3xl", "10xl", "speed trainer",
    "defender", "bouncer", "mostro", "speedcat", "cloudmonster",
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
    "blazer", "anorak", "windbreaker", "bomber", "nuptse", "detroit jacket",
    "ghost piece", "archive",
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
    "артикул", "родной патч", "куплен в цум", "куплен за границей", "аутентик",
)

BARGAIN_WORDS = (
    "срочно", "разгружаю гардероб", "разбор гардероба", "не подошел размер",
    "не подошёл размер", "подарили", "лежит без дела", "цена снижена",
    "отдаю дешево", "отдаю дёшево", "разумный торг", "быстрым торг", "переезд",
)

_NEGATED_COND_RE = re.compile(
    r"\bбез\s+(?:каких[-\s]*либо\s+|видимых\s+)?"
    r"(?:нюансов|дефектов|пятен|дыр|дырок|потертостей|зацепок|катышек|катышков|следов\s+носки)"
    r"(?:\s*(?:,|и|или|/)\s*(?:нюансов|дефектов|пятен|дыр|дырок|потертостей|зацепок|катышек|катышков|следов\s+носки))*",
    re.IGNORECASE,
)

# Справочник грейдов состояния
CONDITION_GRADES = {
    "new_tag": {
        "score_10": 10.0,
        "label": "Новое с биркой (10/10)",
        "short": "🏷️ Новое 10/10",
        "mult": 1.28,
        "prep_cost": 0,
    },
    "like_new": {
        "score_10": 9.0,
        "label": "Как новое (9/10)",
        "short": "✨ Идеал 9/10",
        "mult": 1.12,
        "prep_cost": 0,
    },
    "excellent": {
        "score_10": 8.0,
        "label": "Отличное (8/10)",
        "short": "🟢 Отл. 8/10",
        "mult": 1.00,
        "prep_cost": 0,
    },
    "good": {
        "score_10": 6.5,
        "label": "Хорошее б/у (6.5/10)",
        "short": "🟡 Хор. 6.5/10",
        "mult": 0.82,
        "prep_cost": 250,
    },
    "fair": {
        "score_10": 4.0,
        "label": "С нюансами / под уход (4/10)",
        "short": "🟠 Нюанс 4/10",
        "mult": 0.58,
        "prep_cost": 900,
    },
}

# Предкомпилированный список алиасов брендов по убыванию длины (для скорости и точности)
_SORTED_BRAND_PATTERNS = [
    (
        re.compile(r"(?<![a-zа-я0-9])" + re.escape(alias.strip().lower().replace("ё", "е")) + r"(?![a-zа-я0-9])"),
        canonical,
    )
    for alias, canonical in sorted(BRAND_ALIASES.items(), key=lambda kv: -len(kv[0]))
    if alias.strip()
]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower().replace("ё", "е")).strip()


def _strip_safe_negations(text: str) -> str:
    cleaned = text
    for phrase in SAFE_NEGATIONS:
        cleaned = cleaned.replace(phrase.replace("ё", "е"), " ")
    return cleaned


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


def assess_condition(
    title: str,
    description: str = "",
    params: str = "",
    nuances: list[str] | None = None,
) -> dict:
    """
    Автоматически определяет состояние вещи по параметрам Avito, тексту объявления и найденным нюансам.
    Возвращает словарь с грейдом, оценкой из 10, коэффициентом рыночной цены и резервом на уход/ремонт.
    """
    if nuances is None:
        nuances = detect_nuances(title, description)

    t_all = _norm(f"{title} {params} {description}")
    p_norm = _norm(params)

    has_severe = any(n in SEVERE_NUANCES for n in nuances)
    nuance_cnt = len(nuances)

    # Расчёт примерного резерва на подготовку вещи к перепродаже (стирка / химчистка / ателье)
    extra_prep = 0
    if any(n in ("сломана молния", "проблема с молнией", "дырка", "без патча", "надрыв", "прожёг") for n in nuances):
        extra_prep = 1200
    elif any(n in ("нужна химчистка", "пятно") for n in nuances):
        extra_prep = 900
    elif nuance_cnt > 0:
        extra_prep = 300

    # 1) Если есть серьёзные дефекты или >= 2 нюансов — всегда 'fair'
    if has_severe or nuance_cnt >= 2 or "удовлетворительн" in p_norm or any(
        w in t_all for w in ("состояние 5/10", "5/10", "6/10", "под химчистку", "требует ремонта")
    ):
        info = dict(CONDITION_GRADES["fair"])
        info["grade"] = "fair"
        info["prep_cost"] = max(info["prep_cost"], extra_prep)
        return info

    # 2) Если есть 1 мелкий косметический нюанс (катышки, потёртости, зацепка) — максимум 'good'
    if nuance_cnt == 1:
        info = dict(CONDITION_GRADES["good"])
        info["grade"] = "good"
        info["prep_cost"] = max(info["prep_cost"], extra_prep)
        return info

    # 3) Без нюансов: проверяем «Новое с биркой» (10/10)
    new_markers = (
        "новое с биркой", "новый с биркой", "новая с биркой", "новые с биркой",
        "новые с бирками", "новая с бирками", "с магазинными бирками",
        "nwt", "deadstock", "ds ", "абсолютно нов", "не носил", "не надевал",
        "ни разу не надевал", "новые в коробке",
    )
    if "новое с биркой" in p_norm or any(m in t_all for m in new_markers):
        info = dict(CONDITION_GRADES["new_tag"])
        info["grade"] = "new_tag"
        return info

    # 4) «Как новое / Идеал» (9/10)
    like_new_markers = (
        "состояние нового", "состояние новой", "как новая", "как новый", "как новые",
        "в идеале", "в идеальном состоянии", "идеальное состояние", "состояние идеал",
        "10/10", "9.5/10", "9,5/10", "9/10", "1 выход", "один выход",
        "пару выходов", "пару раз надел", "надевал пару раз", "без следов носки",
    )
    if any(m in t_all for m in like_new_markers):
        info = dict(CONDITION_GRADES["like_new"])
        info["grade"] = "like_new"
        return info

    # 5) «Отличное» (8/10)
    exc_markers = (
        "отличное", "в отличном состоянии", "отличном состоянии",
        "8.5/10", "8,5/10", "8/10", "бережная носка", "новое",
    )
    if "отличное" in p_norm or any(m in t_all for m in exc_markers):
        info = dict(CONDITION_GRADES["excellent"])
        info["grade"] = "excellent"
        return info

    # 6) По умолчанию для обычных б/у объявлений без дефектов — «Хорошее б/у» (6.5/10)
    info = dict(CONDITION_GRADES["good"])
    info["grade"] = "good"
    info["prep_cost"] = 0
    return info


def _item_subtype_multiplier(title: str, category: str) -> float:
    """Корректирует базовый чек бренда под конкретный вид вещи (пуховик != футболка!)."""
    t = " " + _norm(title) + " "
    if any(w in t for w in ("пуховик", "парка", "парку", "пальто", "дубленк", "шуба", "косух", "puffer", "parka", "gore-tex", "мембран")):
        return 1.35
    if any(w in t for w in ("куртк", "ветровк", "бомбер", "анорак", "плащ", "тренч", "пиджак", "блейзер", "овершот", "жилет", "jacket", "bomber", "overshirt", "coat", "vest")):
        return 1.15
    if category == "footwear" or any(w in t for w in ("ботинк", "кроссовк", "кеды", "туфл", "лофер", "сапог", "челси", "дерби", "ozweego", "ramones", "geobasket", "tabi", "triple s")):
        if any(w in t for w in ("сланц", "шлепанц", "тапочк", "сандал")):
            return 0.55
        return 1.00
    if any(w in t for w in ("худи", "зип-худи", "зипк", "толстовк", "свитшот", "свитер", "джемпер", "кардиган", "флиск", "джинс", "карго", "брюк", "спортивный костюм", "костюм", "hoodie", "sweater", "knit", "jeans", "cargo", "pants", "trousers")):
        return 0.88
    if any(w in t for w in ("рубашк", "сорочк", "лонгслив", "поло ", "водолазк", "олимпийк", "shirt", "polo ")):
        return 0.66
    if any(w in t for w in ("футболк", "тишк", "майк", "шорт", "t-shirt", "tee ", "shorts")):
        return 0.50
    return 0.90


def _is_golden_size(size_str: str, category: str) -> int:
    """Возвращает: +1 ходовой размер, -1 крайний неликвидный размер, 0 неизвестно/средний."""
    if not size_str:
        return 0
    s = size_str.upper().strip()
    if category == "footwear":
        m = re.search(r"(\d{2}(?:[.,]5)?)", s)
        if m:
            val = float(m.group(1).replace(",", "."))
            if 41.0 <= val <= 44.0 or 37.0 <= val <= 39.0:
                return 1
            if val <= 35.5 or val >= 46.0:
                return -1
        return 0

    if any(tok in s for tok in ("(M)", "(L)", "(XL)")) or s in ("M", "L", "XL", "48", "50", "52"):
        return 1
    if any(tok in s for tok in ("(XXS)", "(XS)", "(3XL)")) or s in ("XXS", "XS", "3XL", "40", "56", "58"):
        return -1
    return 0


def evaluate_resale_economics(
    brand: str,
    title: str,
    category: str,
    size: str,
    buy_price: int | None,
    condition: dict,
    has_delivery: bool = False,
    user_target_price: int | None = None,
    user_prep_cost: int | None = None,
    commission_pct: float = 7.0,
) -> dict:
    """
    Точный расчёт рыночной цены с учётом типа вещи и состояния,
    чистой маржи на руки (после комиссии и расходов на подготовку)
    и прогноза времени продажи на Avito (в днях).
    """
    base_brand_price = BRAND_EST_RESALE.get(brand or "")
    subtype_mult = _item_subtype_multiplier(title, category)
    cond_mult = float(condition.get("mult", 1.0))

    market_est: int | None = None
    if base_brand_price:
        raw_est = base_brand_price * subtype_mult * cond_mult
        market_est = max(1000, int(round(raw_est / 100.0) * 100))

    target = user_target_price if (user_target_price and user_target_price > 0) else market_est
    is_auto_target = not (user_target_price and user_target_price > 0) and (target is not None)

    prep_cost = int(user_prep_cost) if user_prep_cost is not None else int(condition.get("prep_cost", 0))

    commission_rub = 0
    net_payout = None
    est_profit = None
    est_roi = None

    if target and target > 0:
        commission_rub = round(target * (commission_pct / 100.0))
        net_payout = target - commission_rub
        if buy_price and buy_price > 0:
            total_invested = buy_price + prep_cost
            est_profit = net_payout - total_invested
            est_roi = round((est_profit / total_invested) * 100) if total_invested > 0 else 0

    # --- Прогноз времени продажи (в днях) ---
    if brand in FAST_LIQUIDITY_BRANDS:
        d_min, d_max = 3.0, 7.0
        liq_tier = "fast"
        liq_reason = "высокий спрос"
    elif brand in NICHE_ARCHIVE_BRANDS:
        d_min, d_max = 11.0, 24.0
        liq_tier = "niche"
        liq_reason = "архив / ценители"
    elif brand:
        d_min, d_max = 6.0, 14.0
        liq_tier = "medium"
        liq_reason = "стабильный спрос"
    else:
        d_min, d_max = 10.0, 22.0
        liq_tier = "low"
        liq_reason = "без топ-бренда"

    # Поправка на размер
    sz_rank = _is_golden_size(size, category)
    if sz_rank > 0:
        d_min *= 0.85
        d_max *= 0.85
    elif sz_rank < 0:
        d_min *= 1.35
        d_max *= 1.40

    # Поправка на состояние
    grade = condition.get("grade", "good")
    if grade in ("new_tag", "like_new"):
        d_min *= 0.88
        d_max *= 0.88
    elif grade == "fair":
        d_min *= 1.45
        d_max *= 1.50

    # Поправка на агрессивность цены продажи относительно рынка
    check_price = target or buy_price or 0
    if market_est and target:
        price_ratio = target / market_est
        if price_ratio <= 0.85:
            d_min *= 0.65
            d_max *= 0.70
            liq_reason = "ниже рынка · быстрый выкуп"
        elif price_ratio >= 1.20:
            d_min *= 1.55
            d_max *= 1.65
            liq_reason = "выше рынка · долгая продажа"

    # Высокий чек (> 25 000 ₽) продаётся дольше
    if check_price >= 28000:
        d_min *= 1.30
        d_max *= 1.35
    elif 0 < check_price <= 6500:
        d_min *= 0.90
        d_max *= 0.90

    # Доставка по РФ ускоряет продажу
    if has_delivery:
        d_min *= 0.92
        d_max *= 0.92

    sell_min = max(1, int(round(d_min)))
    sell_max = max(sell_min + 2, int(round(d_max)))
    prefix = "⚡ " if sell_max <= 7 else "⏱ "
    sell_label = f"{prefix}~{sell_min}–{sell_max} дн."

    return {
        "market_est": market_est,
        "calc_target": target,
        "estimated_target": is_auto_target,
        "prep_cost": prep_cost,
        "commission_rub": commission_rub,
        "net_payout": net_payout,
        "est_profit": est_profit,
        "est_roi": est_roi,
        "sell_days_min": sell_min,
        "sell_days_max": sell_max,
        "sell_time_label": sell_label,
        "liquidity_tier": liq_tier,
        "liquidity_note": liq_reason,
    }


def detect_brand(text: str) -> str:
    t = " " + _norm(text) + " "
    for pat, canonical in _SORTED_BRAND_PATTERNS:
        if pat.search(t):
            return canonical
    return ""


def infer_brand_from_query(text: str, raw_query: str = "") -> str:
    """
    Если бренд редкий и ещё не внесён в словарь, но пользователь явно искал его в поле запроса
    (например, редкий архивный дизайнер), аккуратно определяем его по совпадению в тексте лота.
    """
    if not raw_query:
        return ""
    t_norm = _norm(text)
    type_words = set(w.strip() for w in CLOTHING_KEYWORDS + FOOTWEAR_KEYWORDS if len(w.strip()) >= 3)
    for part in raw_query.split(","):
        cand = part.strip()
        if not cand or len(cand) < 2:
            continue
        known = detect_brand(cand)
        if known:
            if known.lower() in t_norm or cand.lower().replace("ё", "е") in t_norm:
                return known
            continue
        # Очищаем запрос от общих слов типа «куртка», «кроссовки», «оригинал»
        words = [
            w for w in cand.split()
            if w.lower().replace("ё", "е") not in ("оригинал", "мужская", "женская", "мужские", "женские", "новые", "бу")
            and not any(kw in w.lower().replace("ё", "е") for kw in type_words)
        ]
        clean_brand = " ".join(words).strip()
        if len(clean_brand) >= 3 and clean_brand.lower().replace("ё", "е") in t_norm:
            return clean_brand.title() if clean_brand.isupper() or clean_brand.islower() else clean_brand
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
    if re.search(r"\b(xxs|xs|s|m|l|xl|xxl|2xl|3xl|44\s*\(xs\)|46\s*\(s\)|48\s*\(m\)|50\s*\(l\)|52\s*\(xl\)|54\s*\(xxl\))\b", p_norm):
        return "clothing"
    if re.search(r"\b(3[6-9]|4[0-6])(?:[.,]5)?\s*(?:eur|eu|ru|размер)?\b", p_norm) and not re.search(r"\([smlxl]+\)", p_norm):
        if any(w in t_full for w in ("стельк", "подошв", "пару", "пара ", "us ", "uk ", "cm", "см", "коробк")):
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

    # Дополнительная эвристика по размеру в заголовке для архивных лотов вида «Raf Simons SS04 48» / «Raf Simons 42 EUR»
    if re.search(r"\b(3[6-9]|4[0-5])(?:[.,]5)?\s*(?:eu|eur|us\s*\d)\b", t_full):
        return "footwear"
    if re.search(r"\b(?:size|размер)\s*(?:xxs|xs|s|m|l|xl|xxl|44|46|48|50|52|54)\b", t_full):
        return "clothing"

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
            r"\b(XXS|XS|S|M|L|XL|XXL|2XL|3XL|(?:3[5-9]|4[0-8]|5[0-6])(?:[.,]5)?)\s*(?:размер[а]?|р-р|eur|eu)\b",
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
    if price > 600_000:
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
    score = 18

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

    detected_brand = (
        listing.get("brand")
        or detect_brand(f"{title} {desc}")
        or infer_brand_from_query(f"{title} {desc}", f.get("brands") or "")
    )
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
            score += 32
            reasons.append(f"Бренд: {detected_brand or matched_fb.title()}")
        else:
            score -= 10
    elif detected_brand:
        bonus = 32 if detected_brand in TIER1_BRANDS else 24
        score += bonus
        reasons.append(f"Бренд: {detected_brand}")

    inc = [k.strip().lower().replace("ё", "е") for k in (f.get("include_keywords") or "").split(",") if k.strip()]
    for k in inc:
        if k in text:
            score += 9
            reasons.append(f"Ключ: {k}")

    # Авто-оценка состояния и учёт реальной маржи с поправкой на состояние и вид вещи!
    nuances = listing.get("nuances") if listing.get("nuances") is not None else detect_nuances(title, desc)
    cond_info = assess_condition(title, desc, params, nuances=nuances)
    econ = evaluate_resale_economics(
        brand=detected_brand or "",
        title=title,
        category=cat,
        size=listing.get("size") or extract_size(title, desc, params),
        buy_price=price,
        condition=cond_info,
        has_delivery=bool(listing.get("has_delivery")),
    )

    if cond_info["grade"] in ("new_tag", "like_new"):
        score += 10
        reasons.append(f"Состояние: {cond_info['label']}")
    elif cond_info["grade"] == "excellent":
        score += 5
    elif cond_info["grade"] == "fair":
        score -= 8
        reasons.append("Есть нюансы состояния")

    est_profit = econ.get("est_profit")
    est_roi = econ.get("est_roi")
    if est_profit is not None and price > 0:
        if est_profit >= 5000 and (est_roi or 0) >= 55:
            score += 24
            reasons.append(f"Высокая маржа: +{est_profit} ₽ ({est_roi}% ROI)")
        elif est_profit >= 2200 and (est_roi or 0) >= 30:
            score += 15
            reasons.append(f"Плюсовая маржа: +{est_profit} ₽ ({est_roi}% ROI)")
        elif est_profit < 0:
            score -= 10
    elif maxp:
        score += 10
        if price <= maxp * 0.65:
            score += 12
            reasons.append(f"Хороший запас по цене (≤ {maxp} ₽)")

    auth_hits = [w.strip() for w in AUTH_POSITIVE_WORDS if w.replace("ё", "е") in text]
    if auth_hits:
        score += 10
        reasons.append(f"Маркер оригинала ({auth_hits[0]})")

    bargain_hits = [w.strip() for w in BARGAIN_WORDS if w.replace("ё", "е") in text]
    if bargain_hits:
        score += 8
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
            score += 9
            reasons.append(f"Размер: {item_size or (f.get('size') or '').upper()}")
        else:
            return 0, [f"Не тот размер (нужен {(f.get('size') or '').upper()})"], False

    cond_req = f.get("condition") or "any"
    if cond_req == "new":
        if cond_info["grade"] in ("new_tag", "like_new"):
            score += 6
        else:
            return 0, ["Нужно только новое / идеал"], False
    elif cond_req == "excellent_plus":
        if cond_info["grade"] not in ("new_tag", "like_new", "excellent"):
            return 0, ["Состояние ниже отличного"], False

    if listing.get("has_delivery"):
        score += 4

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
