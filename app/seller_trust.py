"""
v4.0 · Ступень 2 антифейк-конвейера — Seller Trust Score (0…100).

Считается по метаданным продавца, которые парсер собирает со страницы карточки и (при глубоком доборе)
со страницы профиля:
  🔴 −50  аккаунт < 2 мес. + 0–1 отзыв + продаёт «новую» брендовую вещь;
  🔴 −50  в профиле > 12 активных объявлений одежды/обуви с пометкой «Новое» (магазин реплик);
  🔴 −50  в нике маркеры байера: shop, store, boutique, poizon, lux, brand, china…;
  🟢 +40  в профиле есть объявления из бытовых категорий (мебель, детское, запчасти, техника) — обычный человек;
  🟢 +40  аккаунт от 2 лет с реальными отзывами (≥ 5).
Плюс мягкие поправки (рейтинг, возраст 1–2 года, 2–4 отзыва). База — 50, пока ничего не известно.
"""
from __future__ import annotations

import re

from app.matcher import _parse_rating, _to_int_or_none, seller_account_months

BASE_SCORE = 50
NICK_MARKERS = (
    "shop", "store", "boutique", "poizon", "lux", "brand", "china", "outlet", "market", "original", "orig",
    "replica", "fashion", "style", "wear", "official", "sneaker", "kicks", "dropship", "wholesale",
    "магазин", "шоп", "бутик", "пойзон", "люкс", "бренд", "китай", "аутлет", "оптом", "стиль", "оригинал",
)
_NICK_RE = re.compile(r"(?:" + "|".join(re.escape(m) for m in NICK_MARKERS) + r")", re.IGNORECASE)
# Бытовые категории — признак обычного человека, а не фейкодела
HOUSEHOLD_WORDS = (
    "мебел", "диван", "шкаф", "стол", "стул", "кроват", "комод", "детск", "игрушк", "коляск", "автокресл", "конструктор",
    "lego", "лего", "запчаст", "шин", "диск", "колес", "аккумулятор", "автомагнитол", "телефон", "iphone", "смартфон",
    "ноутбук", "планшет", "телевизор", "монитор", "приставк", "playstation", "xbox", "холодильник", "стиральн",
    "пылесос", "микроволнов", "велосипед", "самокат", "лыж", "палатк", "удочк", "посуд", "книг", "учебник", "аквариум",
    "инструмент", "дрель", "перфоратор", "кошк", "собак", "котят", "щенк", "растени", "цвет", "квартир", "гараж",
)
_HOUSEHOLD_RE = re.compile("|".join(HOUSEHOLD_WORDS), re.IGNORECASE)
_APPAREL_RE = re.compile(
    r"куртк|пуховик|худи|толстовк|свитшот|футболк|джинс|брюк|штан|кроссовк|кеды|ботинк|сапог|пальто|жилет|рубашк|"
    r"свитер|кофт|шорт|бомбер|ветровк|парк|sneaker|hoodie|jacket|кепк|шапк|сумк",
    re.IGNORECASE,
)
_NEW_RE = re.compile(r"(?<![а-я])(?:нов(?:ое|ый|ая|ые)|с\s+бирк\w*|nwt|bnwt|deadstock)(?![а-я])", re.IGNORECASE)
_ACTIVE_ADS_RE = re.compile(r"(\d{1,4})\s+(?:активн\w*\s+)?объявлени\w*", re.IGNORECASE)
_DONE_ADS_RE = re.compile(r"(?:завершен\w*|продан\w*|закрыт\w*)\s*[:\-]?\s*(\d{1,5})|(\d{1,5})\s+(?:завершен\w*|продан\w*)", re.IGNORECASE)


def classify_profile_titles(titles: list[str]) -> dict:
    """Заголовки объявлений профиля → сколько одежды/обуви «новое», есть ли бытовые категории."""
    titles = [t for t in (titles or []) if t and len(t) >= 3]
    apparel = [t for t in titles if _APPAREL_RE.search(t)]
    apparel_new = [t for t in apparel if _NEW_RE.search(t)]
    household = [t for t in titles if _HOUSEHOLD_RE.search(t) and not _APPAREL_RE.search(t)]
    return {
        "profile_ads": len(titles),
        "apparel_ads": len(apparel),
        "apparel_new_ads": len(apparel_new),
        "household_ads": len(household),
        "household_examples": household[:3],
    }


def parse_profile_counters(text: str) -> dict:
    """«27 объявлений», «Завершено 140» — счётчики из блока продавца на карточке/в профиле."""
    out: dict = {}
    if not text:
        return out
    t = re.sub(r"\s+", " ", str(text))
    m = _ACTIVE_ADS_RE.search(t)
    if m:
        out["seller_active_ads"] = int(m.group(1))
    m = _DONE_ADS_RE.search(t)
    if m:
        out["seller_done_ads"] = int(m.group(1) or m.group(2))
    return out


def nick_markers(nick: str) -> list[str]:
    if not nick:
        return []
    found = []
    for m in _NICK_RE.finditer(nick):
        w = m.group(0).lower()
        if w not in found:
            found.append(w)
    return found


def compute_trust(listing: dict, is_new_item: bool | None = None, branded: bool | None = None) -> dict:
    """
    Возвращает {"score": 0..100, "level": red|yellow|green|unknown, "label", "flags": [(±баллы, текст)], "known": bool}.
    """
    flags: list[tuple[int, str]] = []
    months = seller_account_months(listing.get("seller_since"))
    reviews = _to_int_or_none(listing.get("seller_reviews"))
    rating = _parse_rating(listing.get("seller_rating"))
    active = _to_int_or_none(listing.get("seller_active_ads"))
    new_ads = _to_int_or_none(listing.get("seller_new_ads"))
    household = _to_int_or_none(listing.get("seller_household"))
    nick = listing.get("seller") or ""
    branded = bool(listing.get("brand")) if branded is None else branded
    if is_new_item is None:
        is_new_item = bool(_NEW_RE.search(f"{listing.get('title') or ''} {listing.get('params') or ''} {listing.get('description') or ''}"))

    known = any(v is not None for v in (months, reviews, active, new_ads, household)) or bool(nick)

    # --- красные флаги ---
    if months is not None and months < 2 and (reviews is None or reviews <= 1) and is_new_item and branded:
        flags.append((-50, f"аккаунту {max(0, months)} мес., {reviews or 0} отзыв(ов) и продаёт «новую» брендовую вещь"))
    elif months is not None and months < 2:
        flags.append((-15, "аккаунту меньше 2 месяцев"))
    if new_ads is not None and new_ads > 12:
        flags.append((-50, f"{new_ads} активных объявлений одежды/обуви «Новое» — похоже на магазин реплик"))
    elif active is not None and active > 40 and (household is None or household == 0):
        flags.append((-20, f"{active} активных объявлений — перекуп/магазин"))
    marks = nick_markers(nick)
    if marks:
        flags.append((-50, f"в нике «{nick}» маркер байера: {', '.join(marks[:3])}"))

    # --- зелёные флаги ---
    if household is not None and household > 0:
        flags.append((40, "в профиле есть вещи из бытовых категорий (мебель/детское/техника) — обычный человек"))
    if months is not None and months >= 24 and reviews is not None and reviews >= 5:
        flags.append((40, f"аккаунту {months // 12} г.+ и {reviews} отзывов"))
    elif months is not None and months >= 12:
        flags.append((15, "аккаунту больше года"))
    elif reviews is not None and reviews >= 5:
        flags.append((10, f"{reviews} отзывов"))
    if rating is not None:
        if rating < 4.0:
            flags.append((-15, f"рейтинг {rating}"))
        elif rating >= 4.8 and (reviews is None or reviews >= 5):
            flags.append((5, f"рейтинг {rating}"))

    # --- v5.0 🎯 Smart Hunter, этап 4: поведенческий антифрод (профиль + описание) ---
    reseller_profile = household_profile = False
    gem = ""
    try:
        from app import hunter

        hc = hunter.hcfg()
    except Exception:  # noqa: BLE001
        hc = {}
    if hc.get("hunter_enabled", True) and hc:
        same_max = int(hc.get("hunter_profile_same_max", 5))
        brand_ads = _to_int_or_none(listing.get("seller_brand_ads"))
        cat_ads = _to_int_or_none(listing.get("seller_cat_ads"))
        branded_ads = _to_int_or_none(listing.get("seller_branded_ads"))
        if brand_ads is not None and brand_ads < 0:
            brand_ads = None
        if cat_ads is not None and cat_ads < 0:
            cat_ads = None
        if (brand_ads or 0) > same_max or (cat_ads or 0) > same_max:
            what = f"{brand_ads} объявл. {listing.get('brand')}" if (brand_ads or 0) > same_max else f"{cat_ads} вещей того же вида"
            flags.append((-20, f"Перекуп/Магазин: в профиле {what} (> {same_max}) — скрыт из «Жира»"))
            reseller_profile = True
        if household and household > 0 and branded_ads is not None and 1 <= branded_ads <= 2 and not reseller_profile:
            flags.append((int(hc.get("hunter_household_bonus", 30)),
                          f"Бытовой профиль: бытовые вещи + {branded_ads} брендов. — гарантированный частник"))
            household_profile = True
        if hunter.reseller_description(listing.get("description") or ""):
            flags.append((-15, "описание с замерами по пунктам и идеальным форматированием — почерк реселлера"))
        gem = hunter.gem_hit(listing)
        if gem:
            # Hidden Gem: незнающий продавец часто с пустым/новым профилем — порог доверия ниже
            flags = [f for f in flags if f[1] != "аккаунту меньше 2 месяцев"]
            flags.append((10, f"💎 бренд написан как {gem} — незнающий продавец, пустой профиль допустим"))

    score = max(0, min(100, BASE_SCORE + sum(p for p, _ in flags)))
    if not known:
        level, label = "unknown", "❔ Продавец не проверен"
    elif score < 30:
        level, label = "red", f"🔴 Доверие {score}/100"
    elif score < 60:
        level, label = "yellow", f"🟡 Доверие {score}/100"
    else:
        level, label = "green", f"🟢 Доверие {score}/100"
    return {
        "score": score,
        "level": level,
        "label": label,
        "flags": [{"points": p, "text": t} for p, t in sorted(flags, key=lambda x: x[0])],
        "known": known,
        "nick_markers": marks,
        "reseller_profile": reseller_profile,
        "household_profile": household_profile,
        "gem": gem,
    }
