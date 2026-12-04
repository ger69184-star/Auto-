"""
Seasonality Engine (v3.5): сезонность и ликвидность вещи по текущему месяцу.

  * 🔥 В сезон      — вещь актуальна прямо сейчас: скорость продажи ×1.25, бонус к рейтингу;
  * 📈 Предсезонье  — за 1–2 месяца до пика: скорость ×1.1, лучшее время для закупки по низу рынка;
  * ❄️ Несезон      — +45–60 дней к сроку продажи; если цена выше ~450 ₽ — «Заморозка денег до …».

Модуль без зависимостей: категория определяется по заголовку/параметрам, месяц — datetime.now().month
(функцию current_month() легко подменить в тестах).
"""
from __future__ import annotations

import re
from datetime import datetime

MONTH_NAMES_GEN = {
    1: "января", 2: "февраля", 3: "марта", 4: "апреля", 5: "мая", 6: "июня",
    7: "июля", 8: "августа", 9: "сентября", 10: "октября", 11: "ноября", 12: "декабря",
}
MONTH_NAMES = {
    1: "январь", 2: "февраль", 3: "март", 4: "апрель", 5: "май", 6: "июнь",
    7: "июль", 8: "август", 9: "сентябрь", 10: "октябрь", 11: "ноябрь", 12: "декабрь",
}
_SEASON_OF_MONTH = {12: "зимы", 1: "зимы", 2: "зимы", 3: "весны", 4: "весны", 5: "весны",
                    6: "лета", 7: "лета", 8: "лета", 9: "осени", 10: "осени", 11: "осени"}

# Профили сезонности: in — пик спроса, pre — предсезонье (закупка), off — несезон (заморозка денег)
PROFILES: dict[str, dict] = {
    "winter": {
        "label": "зимняя вещь",
        "in": {10, 11, 12, 1, 2}, "pre": {8, 9}, "off": {4, 5, 6, 7},
    },
    "cold": {
        "label": "тёплая вещь (худи / свитер / флис)",
        "in": {9, 10, 11, 12, 1, 2, 3}, "pre": {8}, "off": {6, 7},
    },
    "demi": {
        "label": "демисезонная верхняя одежда",
        "in": {4, 5, 9, 10}, "pre": {2, 3, 8}, "off": {12, 1},
    },
    "summer": {
        "label": "летняя вещь",
        "in": {5, 6, 7, 8}, "pre": {3, 4}, "off": {10, 11, 12, 1},
    },
    "boots": {
        "label": "демисезонная обувь (ботинки)",
        "in": {9, 10, 11, 3, 4}, "pre": {8, 2}, "off": {6, 7},
    },
    "sneakers": {
        "label": "кроссовки",
        "in": {4, 5, 6, 9}, "pre": {2, 3, 8}, "off": set(),
    },
}

_W = r"(?<![a-zа-я0-9])"

WINTER_RE = re.compile(_W + r"(?:пухов\w*|пухович\w*|парк[аиуе](?![а-я])|аляск\w*|дублен\w*|дублён\w*|шуб\w*|"
                       r"зимн\w*|утепл\w*|на\s+меху|с\s+мехом|меховая|угг[и]?|ugg|дутик\w*|термобел\w*|"
                       r"шапк\w*|шарф\w*|варежк\w*|перчатк\w*|балаклав\w*|пальто|полупальто|"
                       r"puffer|parka|down\s+jacket|nuptse|himalayan|maya|mountain\s+jacket\s+gtx)")
SUMMER_RE = re.compile(_W + r"(?:футболк\w*|тишк\w*|майк(?:а|и|у|ой)?(?![а-я])|шорт\w*|бермуд\w*|панам\w*|сандал\w*|босоножк\w*|"
                       r"шлепан\w*|шлёпан\w*|сланц\w*|слайд\w*|сабо|вьетнамк\w*|плавк\w*|купальн\w*|"
                       r"льнян\w*|летн\w*|сетчат\w*|гавайск\w*|t-shirt|tee|tees|shorts|slides|sandals?|mesh)(?![a-zа-я])")
COLD_RE = re.compile(_W + r"(?:худи|кофт\w*|зип-худи|зипк\w*|толстовк\w*|свитшот\w*|свитер\w*|джемпер\w*|кардиган\w*|"
                     r"флис\w*|водолазк\w*|шерстян\w*|кашемиров\w*|hoodie|sweater|sweatshirt|fleece|knit|cardigan)(?![a-zа-я])")
# «Куртка» без уточнений — всесезонная (в РФ это часто и зимняя куртка), поэтому в демисезон
# попадают только явно лёгкие вещи.
DEMI_RE = re.compile(_W + r"(?:ветровк\w*|олимпийк\w*|анорак\w*|бомбер\w*|тренч\w*|плащ\w*|косух\w*|джинсовк\w*|"
                     r"софтшел\w*|овершот\w*|демисезон\w*|легк\w*\s+куртк\w*|весенн\w*\s+куртк\w*|"
                     r"windbreaker|anorak|bomber|track\s+top|track\s+jacket|coach\s+jacket|softshell)(?![a-zа-я])")
BOOTS_RE = re.compile(_W + r"(?:ботинк\w*|ботильон\w*|челси|дерби|сапог\w*|boots?|chelsea)(?![a-zа-я])")
SNEAKERS_RE = re.compile(_W + r"(?:кроссовк\w*|кеды|кед|сникер\w*|sneakers?|trainers?|runners?)(?![a-zа-я])")

# v4.1: длинный рукав (лонгслив, поло/футболка с длинным рукавом) — тёплая вещь, продаётся осенью и зимой,
# даже если в параметрах площадки стоит «Футболка» / «Поло»
LONG_SLEEVE_RE = re.compile(r"(?:длинн\w*\s+рукав\w*|лонгслив\w*|long\s*sleeve|рукав\s+длинн\w*|longsleeve)")
# Поло без «футболки» в заголовке — всесезонная вещь (носят круглый год под джемпер / пиджак)
POLO_RE = re.compile(_W + r"(?:поло|polo\s+shirt|polo)(?![a-zа-я])")
_RL_PHRASE_RE = re.compile(r"polo\s+(?:by\s+)?ralph\s+lauren|polo\s+(?:sport|jeans|bear|country|golf|club)|ralph\s+lauren\s+polo")
_TEE_TITLE_RE = re.compile(_W + r"(?:футболк\w*|тишк\w*|t-shirt|tee)(?![a-zа-я])")
_SHORT_SLEEVE_RE = re.compile(r"(?:коротк\w*\s+рукав\w*|short\s*sleeve)")

FREEZE_PRICE_MIN = 450  # ниже — копеечная вещь, «заморозкой» не считаем


def current_month() -> int:
    return datetime.now().month


def classify_profile(title: str, category: str = "", params: str = "", description: str = "") -> str:
    """Возвращает ключ профиля сезонности или '' (всесезонная вещь: джинсы, рубашки, брюки, поло…)."""
    t = " " + f"{title} {params}".lower().replace("ё", "е") + " "
    title_l = " " + (title or "").lower().replace("ё", "е") + " "
    desc_l = (description or "").lower().replace("ё", "е")[:1500]
    is_footwear = category == "footwear" or bool(SNEAKERS_RE.search(t) or BOOTS_RE.search(t))
    if is_footwear:
        if WINTER_RE.search(t):
            return "winter"
        if SUMMER_RE.search(t):
            return "summer"
        if BOOTS_RE.search(t):
            return "boots"
        if SNEAKERS_RE.search(t) or category == "footwear":
            return "sneakers"
        return ""
    if WINTER_RE.search(t):
        return "winter"
    # v4.1: длинный рукав в заголовке или описании → тёплая вещь (в декабре — в сезон, а не «несезон»)
    if LONG_SLEEVE_RE.search(title_l) or LONG_SLEEVE_RE.search(desc_l):
        return "cold"
    if POLO_RE.search(_RL_PHRASE_RE.sub(" ", title_l)) and not _TEE_TITLE_RE.search(title_l) and not _SHORT_SLEEVE_RE.search(title_l):
        return ""
    if SUMMER_RE.search(t):
        return "summer"
    if COLD_RE.search(t):
        return "cold"
    if DEMI_RE.search(t):
        return "demi"
    return ""


def _next_peak_month(profile: dict, month: int) -> int | None:
    for step in range(1, 13):
        m = (month - 1 + step) % 12 + 1
        if m in profile["in"]:
            return m
    return None


def season_info(
    title: str,
    category: str = "",
    params: str = "",
    price: int | None = None,
    month: int | None = None,
    enabled: bool = True,
    description: str = "",
) -> dict:
    """
    Статус сезона для лота:
      status: in / pre / off / neutral / all
      speed_mult: делитель срока продажи (1.25 в сезон, 1.1 в предсезонье)
      extra_days: (min, max) добавка к сроку продажи в несезон
      freeze: True — «Заморозка денег до …» (несезон и цена выше FREEZE_PRICE_MIN)
    """
    month = month or current_month()
    key = classify_profile(title, category, params, description) if enabled else ""
    base = {
        "profile": key,
        "profile_label": PROFILES[key]["label"] if key else "всесезонная вещь",
        "month": month,
        "status": "all" if not key else "neutral",
        "speed_mult": 1.0,
        "extra_days": (0, 0),
        "freeze": False,
        "tag": "",
        "note": "",
        "until": "",
        "score_bonus": 0,
    }
    if not key:
        return base
    prof = PROFILES[key]
    if month in prof["in"]:
        base.update(status="in", speed_mult=1.25, score_bonus=6, tag="🔥 В сезон",
                    note=f"Пик сезона: {prof['label']} — {MONTH_NAMES[month]}")
    elif month in prof["pre"]:
        peak = _next_peak_month(prof, month)
        base.update(status="pre", speed_mult=1.1, score_bonus=3, tag="📈 Предсезонье",
                    note=f"Предсезонье: закупка по низу рынка, пик спроса с {MONTH_NAMES_GEN.get(peak, '')}")
    elif month in prof["off"]:
        peak = _next_peak_month(prof, month)
        until = _SEASON_OF_MONTH.get(peak or month, "сезона")
        freeze = bool(price and price > FREEZE_PRICE_MIN)
        base.update(
            status="off", extra_days=(45, 60), score_bonus=-12 if freeze else -6,
            freeze=freeze, until=until,
            tag=f"❄️ Заморозка денег до {until}" if freeze else "❄️ Несезон",
            note=f"Несезон: {prof['label']} — продажа может затянуться на 2–3 месяца (пик с {MONTH_NAMES_GEN.get(peak, '')})",
        )
    return base


def adjust_sell_days(d_min: float, d_max: float, info: dict) -> tuple[float, float]:
    """Применяет сезонный коэффициент скорости / штраф к диапазону срока продажи."""
    mult = float(info.get("speed_mult") or 1.0)
    if mult > 1.0:
        d_min /= mult
        d_max /= mult
    add_min, add_max = info.get("extra_days") or (0, 0)
    return d_min + add_min, d_max + add_max
