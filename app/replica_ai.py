"""
🤖 ИИ-антиреплика v3.6 — локальный многофакторный классификатор оригинальности.

Работает полностью офлайн (без внешних API): взвешенная логистическая модель поверх ~30 признаков,
которые реально отличают китайскую реплику от вещи из личного гардероба:

  * текст: стоп-фразы перекупов («люкс качество», «1:1», «под заказ», «пиши размер в лс»), шифрование бренда
    от модерации («бренд на фото», смешанные латиница/кириллица «Stоne», «N1ke», «S t o n e»), размерный и
    цветовой ряд, доставка из Китая, крик «100% ОРИГИНАЛ» на подозрительно дешёвом хайпе;
  * цена относительно рынка бренда (для часто подделываемых брендов — жёстче), «новое с биркой» за бесценок;
  * продавец: возраст аккаунта, отзывы, рейтинг, магазин/перекуп, клоны лотов, много лотов одного бренда;
  * фото: каталожное (белый студийный фон Poizon/1688) против живых домашних фото;
  * доказательства оригинала: чек, Certilogo/NFC/QR, «куплено в ЦУМ / Brandshop / за границей», легит-чек,
    артикул, личный гардероб, следы носки на хайп-бренде (реплики продают новыми).

Результат — вероятность реплики, уверенность (насколько полны данные), вердикт 🔴/🟡/🟢, набор тегов
и чек-лист «что запросить у продавца». Строгость «max» (по умолчанию) — максимальная осознанность:
хайп-бренд без единого доказательства оригинала никогда не получает 🟢, а при нехватке данных ИИ
честно ставит 🔍 «Мало данных» вместо уверенного вердикта.
"""
from __future__ import annotations

import math
import re
from functools import lru_cache

from app.config import AUTH_TAG_HINTS, HIGH_FAKE_RISK_BRANDS, SNEAKER_AUTH_HINT
from app.matcher import (
    PRIVATE_WARDROBE_MARKERS,
    SOFT_FAKE_MARKERS,
    STRONG_AUTH_WORDS,
    UNKNOWING_SELLER_WORDS,
    _B,
    _E,
    _norm,
    _parse_rating,
    _strip_safe_negations,
    _to_int_or_none,
    detect_slang,
    is_size_run,
    replica_hit,
    seller_account_months,
    strip_boilerplate,
    strip_comparison_mentions,
    word_hits,
)

AI_VERSION = "4.3"

# v4.1: Ralph Lauren — «городские»/хайповые ретро-серии (Chicago, London, Tokyo, Chief Keef, Big Pony) подделывают массово
RL_HYPE_SERIES_RE = re.compile(
    r"(?<![a-zа-я0-9])(?:chicago|london|new\s*york|nyc|tokyo|italia|usa|chief\s*keef|big\s*pony|чикаго|лондон|нью[\s-]*йорк|токио|"
    r"италия|биг\s*пони|большой\s+(?:лошад\w*|пони|всадник\w*))(?![a-zа-я0-9])"
)
RL_BRAND_RE = re.compile(r"(?<![a-zа-я0-9])(?:ralph\s+lauren|polo|ральф\s+лорен|поло\s+ральф|rrl)(?![a-zа-я0-9])")
RL_EVIDENCE_RE = re.compile(
    r"(?:rn\s*[:#№]?\s*41381|qr[\s-]*код|qr\s|(?<![a-zа-я])чек\w*|история\s+покуп\w*|куплен\w*\s+в\s+(?:магазин\w*|бутик\w*|сша|европ\w*|цум|ralph)|"
    r"оригинал\w*\s+(?:с|из)\s+(?:истори\w*|чек\w*|бирк\w*|магазин\w*)|бирки\s+на\s+месте|с\s+бирками|все\s+бирки)"
)
RL_CHECKLIST = ("Ralph Lauren: у ретро-серий 2010-х (Chicago / London / Tokyo …) бирка ворота тёмно-синяя «Polo by Ralph Lauren», "
                "у современных — сине-жёлтая; на боковом шве — бирка ухода с RN 41381. Нет бирок — проси фото вышивки всадника вблизи")

STRICTNESS_LEVELS = {
    # порог «🔴 явная реплика», порог «🟡 надо проверить» (вероятность реплики)
    "max": (0.70, 0.22),
    "high": (0.80, 0.30),
    "normal": (0.88, 0.40),
    # v5.3 ⚖️ «Охотник»: хайп-бренд у частника с бытовым профилем, аккаунтом > 1 года и живыми домашними фото
    # не понижается 🟢 → 🟡 только из-за отсутствия чека / Certilogo; живые фото в интерьере весят в 1.5 раза больше
    "hunter": (0.82, 0.34),
}
DEFAULT_STRICTNESS = "max"
HUNTER_HOME_PHOTO_MULT = 1.5
HUNTER_MIN_ACCOUNT_MONTHS = 12

# Стоп-фразы, после которых сомнений нет — вердикт 🔴 независимо от остальных признаков
HARD_REPLICA_LABELS = {
    "реплика", "копия", "люкс-качество", "«оригинальное качество»", "replica", "зеркальная копия",
    "«не отличить от оригинала»", "1:1", "1 в 1", "AAA", "паль", "дубликат", "не оригинал", "фейк",
    "фабричный Китай",
}

VERDICTS = {
    "replica": {"label": "🔴 Явная реплика", "emoji": "🔴", "tone": "red"},
    "check": {"label": "🟡 Надо проверить", "emoji": "🟡", "tone": "yellow"},
    "original": {"label": "🟢 Похоже на оригинал", "emoji": "🟢", "tone": "green"},
}

TAGS = {
    "catalog": ("📸", "Каталожное фото"),
    "cheap": ("💸", "Подозрительно дёшево"),
    "new_acc": ("🆕", "Новый аккаунт"),
    "size_run": ("📏", "Все размеры"),
    "colors": ("🎨", "Все цвета"),
    "ask_tag": ("🏷️", "Запроси бирку"),
    "obfuscated": ("🕵️", "Шифрует бренд"),
    "stop": ("⛔", "Стоп-фраза"),
    "lux": ("⚠️", "«Люкс / премиум»"),
    "china": ("🇨🇳", "Под заказ из Китая"),
    "shop": ("🏪", "Перекуп / магазин"),
    "clones": ("👯", "Клоны лота"),
    "many_lots": ("📦", "Много лотов бренда"),
    "shouting": ("📢", "Кричит «100% оригинал»"),
    "low_rating": ("👎", "Низкий рейтинг"),
    "proof": ("🧾", "Чек / Certilogo"),
    "store": ("🛍️", "Куплено в магазине"),
    "legit_check": ("✅", "Легит-чек"),
    "article": ("🔢", "Есть артикул"),
    "wardrobe": ("🏠", "Личный гардероб"),
    "home_photo": ("📷", "Живые фото"),
    "trusted": ("⭐", "Проверенный продавец"),
    "worn": ("👟", "Ношеная — реплики продают новыми"),
    "unknowing": ("👵", "Продаёт не знаток (вещи родных)"),
    "fair_price": ("💰", "Рыночная цена"),
    "low_data": ("🔍", "Мало данных — догрузи"),
    "hype": ("🔥", "Часто подделывают"),
    # v4.0: антифейк-конвейер
    "bait": ("🪤", "Цена-приманка"),
    "stuffing": ("🧲", "Спам брендами"),
    "new_cheap": ("🏷️", "«Новое» за копейки"),
    "photo_dup": ("🧬", "Фото в других объявлениях"),
    "nick": ("🏪", "Ник байера"),
    "new_ads": ("📦", "Магазин «новых» вещей"),
    "household": ("🛋️", "Обычный человек (бытовые лоты)"),
    "private_ok": ("⚖️", "Частник: чек не обязателен"),
    "low_trust": ("⛔", "Низкое доверие к продавцу"),
    # v4.3: 👁️ зрение
    "vision_ok": ("👁️", "ИИ-зрение: похоже на оригинал"),
    "vision_bad": ("👁️", "ИИ-зрение: признаки подделки"),
    "vision_unclear": ("👁️", "ИИ-зрение: деталей не видно"),
    "tag_photo": ("🏷️", "Бирка на фото"),
    "detail_photo": ("🔬", "Крупные планы деталей"),
    "collage": ("🧩", "Коллаж как у магазинов"),
    "few_photos": ("🖼️", "Мало/мелкие фото"),
}
_TAG_TONE = {
    "catalog": "red", "cheap": "red", "new_acc": "yellow", "size_run": "red", "colors": "red", "ask_tag": "info",
    "obfuscated": "red", "stop": "red", "lux": "yellow", "china": "red", "shop": "yellow", "clones": "yellow",
    "many_lots": "yellow", "shouting": "yellow", "low_rating": "yellow", "proof": "green", "store": "green",
    "legit_check": "green", "article": "green", "wardrobe": "green", "home_photo": "green", "trusted": "green",
    "worn": "green", "unknowing": "green", "fair_price": "green", "low_data": "info", "hype": "info",
    "bait": "red", "stuffing": "red", "new_cheap": "red", "photo_dup": "red", "nick": "red", "new_ads": "red",
    "household": "green", "private_ok": "green", "low_trust": "red",
    "vision_ok": "green", "vision_bad": "red", "vision_unclear": "info", "tag_photo": "green", "detail_photo": "green",
    "collage": "yellow", "few_photos": "yellow",
}

# ---------------------------------------------------------------------------
# v4.0 · Ступень 1: жёсткий текстовый и паттерн-фильтр (≈0.001 с на лот, до глубокого добора и записи в базу)
# ---------------------------------------------------------------------------
STAGE1_LUX_BRANDS = {
    "Stone Island", "BAPE", "Rick Owens", "Rick Owens DRKSHDW", "Raf Simons", "CP Company", "Arc'teryx", "Miu Miu",
}
NEW_CHEAP_RATIO = 0.15  # v4.2: было 0.25; «Новое» люкса/хайпа дешевле 25% медианы — оригинал с бирками так не сливают
_NEG = r"(?<!не\s)(?<!нет\s)(?<!без\s)"
_STAGE1_SIZE_RES = (
    (re.compile(r"(?<![\d.,])(3[5-9])\s*[-–]\s*(4[0-5])(?![\d.,])(?!\s*(?:см|cm|кг|лет|год|мм|%|₽|р\b|руб))"), "ряд размеров обуви"),
    (re.compile(r"размер\w*[^\d\n]{0,14}(?<![\d.,])(4[2-9]|5\d|6[0-4])\s*[-–]\s*(4[4-9]|5\d|6[0-8])(?![\d.,])"), "ряд размеров одежды"),
    (re.compile(r"(?<![a-z0-9])(?:xs|s)\s*[,/]\s*m\s*[,/]\s*l(?![a-z0-9])"), "буквенный ряд размеров"),
    (re.compile(_B + r"все\s+размеры(?!\s+(?:указан\w*|на\s+фото|в\s+описани\w*|смотрите|см\b|замер\w*|по\s+бирке|вещи))" + _E), "«все размеры»"),
    (re.compile(_B + r"любой\s+размер" + _E), "«любой размер»"),
    (re.compile(_B + _NEG + r"под\s+заказ" + _E), "«под заказ»"),
    (re.compile(_B + _NEG + r"из\s+китая" + _E), "«из Китая»"),
    (re.compile(_B + _NEG + r"с\s+фабрики" + _E), "«с фабрики»"),
)
_BAIT_RE = re.compile(
    _B + r"(?:цен\w*\s+для\s+привлечени\w*|настоящ\w*\s+цен\w*|реальн\w*\s+цен\w*|"
    r"услови\w*\s+и\s+стоимост\w*\s+уточн\w*|стоимост\w*\s+уточня\w*\s+в\s+(?:лс|личк\w*|сообщени\w*)|москва\s+охват|"
    r"цена\s+(?:указана\s+)?(?:не\s+)?(?:за\s+(?:предоплату|бронь)|условн\w*|символическ\w*))" + _E
)
_COLLAB_RE = re.compile(r"(?:\sx\s|\s×\s|\s\*\s|collab|коллаб\w*|совместн\w*|feat\.?|при\s+участии)", re.IGNORECASE)
_BUNDLE_RE = re.compile(_B + r"(?:лот(?:ом)?|пакет\w*|набор\w*|комплект\w*|вещи|вещей)" + _E)
_BRAND_FAMILY = {
    "jordan": "nike", "nike acg": "nike", "yeezy": "adidas", "y-3": "yohji", "yohji yamamoto": "yohji",
    "rick owens drkshdw": "rick owens", "mm6 maison margiela": "maison margiela", "carhartt wip": "carhartt",
    "fear of god essentials": "fear of god", "homme plisse issey miyake": "issey miyake", "rrl": "ralph lauren",
    "polo ralph lauren": "ralph lauren", "junya watanabe": "comme des garcons", "comme des garcons homme": "comme des garcons",
    "comme des garcons play": "comme des garcons", "stone island shadow project": "stone island",
}


# Бренды-«платформы» коллабораций: пара с ними без «x» — почти всегда коллаб (Converse CDG Play, Nike Sacai)
COLLAB_PLATFORMS = {
    "nike", "adidas", "converse", "new balance", "salomon", "asics", "vans", "puma", "reebok", "the north face",
    "supreme", "stussy", "moncler", "clarks", "dr. martens", "birkenstock", "crocs", "ugg", "timberland", "levi's",
    "uniqlo", "h&m", "palace", "kith", "fila", "oakley", "arc'teryx", "carhartt", "dickies", "champion", "fragment",
    "porter", "rimowa", "eastpak", "jordan", "air jordan", "undercover", "sacai", "hoka", "on", "mizuno", "saucony",
}


def title_brands(title: str) -> list[str]:
    """Все разные бренды в заголовке (без пересечений: длинный алиас важнее короткого), по семействам."""
    return list(_title_brands_cached(title or ""))


@lru_cache(maxsize=8192)
def _title_brands_cached(title: str) -> tuple[str, ...]:
    from app.matcher import _PRIORITY_BRAND_RULES, brand_alias_matches

    t = " " + _norm(title) + " "
    taken: list[tuple[int, int]] = []
    fams: list[str] = []
    hits: list[tuple[int, int, str]] = []
    for pat, canonical in _PRIORITY_BRAND_RULES:
        for m in pat.finditer(t):
            hits.append((m.start(), m.end(), canonical))
    hits.extend(brand_alias_matches(t))
    for a, b, canonical in hits:
        if any(not (b <= x or a >= y) for x, y in taken):
            continue
        taken.append((a, b))
        fam = _BRAND_FAMILY.get(canonical.lower(), canonical.lower())
        if fam not in fams:
            fams.append(fam)
    return tuple(fams)


def _new_claim(text: str, cond: dict | None) -> bool:
    if (cond or {}).get("grade") in ("new_tag", "like_new") or (cond or {}).get("downgraded"):
        return True
    return bool(re.search(_B + r"(?<!не\s)(?:нов(?:ое|ый|ая|ые)|с\s+бирк\w*|nwt|bnwt|deadstock)" + _E, text))


def stage1_check(listing: dict, market: int | None = None, cond: dict | None = None) -> dict:
    """
    Ступень 1 конвейера. Возвращает {"hit": bool, "rule": id, "text": объяснение}.
    Срабатывает только на однозначные паттерны перекупов реплик — без цены рынка работают все правила,
    кроме «Новое за копейки» (его добавляет analyze(), где цена рынка уже посчитана).
    """
    title = listing.get("title") or ""
    desc = strip_boilerplate(listing.get("description") or "")
    params = listing.get("params") or ""
    text = _norm(f"{title} {desc} {params}")
    for rx, label in _STAGE1_SIZE_RES:
        m = rx.search(text)
        if not m:
            continue
        if label == "ряд размеров обуви" and int(m.group(2)) - int(m.group(1)) < 3:
            continue  # «39-40» / «40-41» — один размер «между», а не ряд
        if label == "ряд размеров одежды" and int(m.group(2)) - int(m.group(1)) < 4:
            continue  # «размер 48-50» — вещь «на 48-50», а не ряд 46–52
        if label in ("«под заказ»", "«из Китая»", "«с фабрики»"):
            return {"hit": True, "rule": "china", "text": f"поставка партией: {label}"}
        return {"hit": True, "rule": "size_run", "text": f"размерный ряд: {label}"}
    m = _BAIT_RE.search(text)
    if m:
        return {"hit": True, "rule": "bait", "text": f"цена-приманка: «{m.group(0).strip()}»"}
    title_core = strip_comparison_mentions(title)  # «Поло, похоже на Armani / Versace» — не спам брендами
    brands = title_brands(title_core)
    tnorm = " " + _norm(title_core) + " "
    collab = bool(_COLLAB_RE.search(tnorm)) or "/" in title
    platform = [b for b in brands if b in COLLAB_PLATFORMS]
    stuffing = False
    if len(brands) >= 4 or (len(brands) == 3 and not (collab and platform)):
        stuffing = True
    elif len(brands) == 2 and not collab and not platform and not _BUNDLE_RE.search(tnorm):
        stuffing = True  # два «несвязанных» дизайнерских бренда без коллаб-маркера (Rick Owens Margiela…)
    if stuffing:
        return {"hit": True, "rule": "stuffing", "text": f"спам брендами в заголовке: {', '.join(b.title() for b in brands[:4])}"}
    brand = listing.get("brand") or ""
    price = listing.get("price") or 0
    if market and price and brand in STAGE1_LUX_BRANDS and price < market * NEW_CHEAP_RATIO and _new_claim(text, cond):
        return {"hit": True, "rule": "new_cheap",
                "text": f"«Новое» {brand} за {int(price / market * 100)}% медианы — оригинал с бирками так не сливают"}
    return {"hit": False, "rule": "", "text": ""}

_OBFUSCATION_PHRASES_RE = re.compile(
    _B + r"(?:бренд|фирм\w*|марк\w*|лого\w*|назван\w*(?:\s+бренда)?)\s+(?:на|в|по)\s+фото|"
    r"(?:бренд|фирму|марку|название)\s+(?:не\s+)?(?:указываю|пишу|могу\s+(?:указать|написать)|скрыт\w*|не\s+указан\w*)|"
    r"(?:не\s+могу|нельзя)\s+(?:указать|написать|назвать)\s+(?:бренд|фирму|марку|название)|"
    r"из-за\s+(?:модерации|блокировки|авито)|(?:авито|модерация)\s+(?:блокирует|удаляет|банит|не\s+пропускает)|"
    r"без\s+(?:указания|названия)\s+бренда|бренд\s+угадайте|кто\s+знает\s+(?:тот|—|-)\s+поймет"
)
_SPACED_WORD_RE = re.compile(r"(?<![a-zа-я0-9])(?:[a-zа-я][\s.\-*·]){4,}[a-zа-я](?![a-zа-я0-9])")
_LEET_BRAND_RE = re.compile(
    r"(?<![a-z])(?:n[1!|]ke|nik3|ad[1!|]das|adidaz|g[u*]cc[1!|]|bal[3]nc[i1!]aga|balenc[1!|]aga|pr[4@]da|"
    r"d[1!|]or|ch[4@]nel|st[0]ne\s*[i1l!|]sland|stone\s*[1!|]sland|m[0]ncler|monc[1!|]er|supr[3]me|y[3]ezy|"
    r"j[0]rdan|l[0]uis\s*v[u]itton|ve[r]sac[3]|of+-?wh[1!|]te|ess[3]ntials|tr[4@]pstar|cort[3]iz)(?![a-z])"
)
_COLORS_RE = re.compile(
    _B + r"(?:(?:есть|в\s+наличии|доступны|имеются)\s+(?:и\s+)?(?:другие|все|разные|любые)\s+цвет\w*|"
    r"(?:другие|все|разные|любые)\s+цвет\w*\s+(?:в\s+наличии|уточняйте|есть|под\s+заказ)|расцветк\w*\s+в\s+ассортименте)"
)
_CHINA_RE = re.compile(
    _B + r"(?:(?:доставка|привоз|отправка|везу|привезу|заказ)\w*\s+(?:из|с)\s+(?:китая|кнр|гуанчжоу|путяна|china)|"
    r"под\s+заказ|срок\s+(?:доставки|поставки)\s+\d|(?:\d{1,2}\s*[-–]\s*\d{1,2})\s+(?:дней|недел\w*)\s+(?:доставк\w*|ожидани\w*)|"
    r"(?:poizon|пойзон|dewu|деву|taobao|таобао|1688|алиэкспресс|aliexpress)\b)"
)
_SHOUTING_RE = re.compile(r"(?:100\s*%\s*оригинал|оригинал\s*100\s*%|только\s+оригинал|строго\s+оригинал|гарантирую\s+оригинал|оригинал\s*!{2,})")
_STORE_RE = re.compile(
    _B + r"(?:куплен\w*|покупал\w*|брал\w*|заказывал\w*|приобретал\w*|приобретен\w*)\s+(?:в|на|из|с)\s+"
    r"(?:цум\w*|tsum|длт|dlt|брендшоп\w*|brandshop|lamoda|ламод\w*|farfetch|фарфетч\w*|ssense|ссенс\w*|end\.?\s*clothing|"
    r"mr\s*porter|mytheresa|yoox|асос\w*|asos|kixbox|киксбокс\w*|street\s*beat|стрит\s*бит\w*|sneakerhead|сникерхед\w*|"
    r"rendez-?vous|рандеву|km20|bosco|боско|lyst|matches|nike\.com|adidas\.ru|официальн\w*\s+(?:магазин\w*|сайт\w*|бутик\w*)|"
    r"фирменн\w*\s+(?:магазин\w*|бутик\w*)|бутик\w*|аутлет\w*\s+бренда|outlet\w*|за\s+границ\w*|европ\w*|итали\w*|сша|америк\w*|"
    r"дуба\w*|оаэ|финлянди\w*|германи\w*|франци\w*|англи\w*|лондон\w*|париж\w*|милан\w*|японии|токио)"
)
_LEGIT_CHECK_RE = re.compile(
    r"(?:legit\s*grails|legitgrails|check\s*check|checkcheck|legit\s*app|legitapp|проверен\w*\s+(?:на\s+)?легит|легит[-\s]?чек|"
    r"прошл\w*\s+(?:легит|проверку)|проверку\s+(?:на\s+)?оригинальность\s+прош\w*|можно\s+(?:проверить|сверить)\s+в\s+магазине|"
    r"любые\s+проверки|проверка\s+в\s+(?:магазине|бутике)|code\.moncler|certilogo\.com)"
)
_ARTICLE_RE = re.compile(
    r"(?:(?<![a-z0-9])[a-z]{2}\d{4}-\d{3}(?![0-9])|(?<![0-9])\d{6}-\d{3}(?![0-9])|(?<![a-z0-9])[a-z]\d{5}(?![0-9])|"
    r"артикул\s*[:#№]?\s*[a-z0-9-]{5,}|style\s*(?:code|#)\s*[:#]?\s*[a-z0-9-]{5,}|sku\s*[:#]?\s*[a-z0-9-]{5,})"
)


def _mixed_script_tokens(text: str) -> list[str]:
    """Слова, где латиница перемешана с кириллицей («Stоne» с русской «о») — приём обхода модерации."""
    out: list[str] = []
    for tok in re.findall(r"[A-Za-zА-Яа-яЁё]{4,}", text or ""):
        has_lat = bool(re.search(r"[A-Za-z]", tok))
        has_cyr = bool(re.search(r"[А-Яа-яЁё]", tok))
        if has_lat and has_cyr:
            out.append(tok)
    return out


def vision_of(listing: dict) -> tuple[dict, dict]:
    """(локальный осмотр фото, вердикт ИИ-зрения) из listing['vision'] (база) или listing['vision_local'] (скан)."""
    _v = listing.get("vision")
    vis: dict = _v if isinstance(_v, dict) else {}
    _l = vis.get("local")
    loc: dict | None = _l if isinstance(_l, dict) else None
    if not loc and isinstance(listing.get("vision_local"), dict):
        loc = listing["vision_local"]
    _a = vis.get("ai")
    vai: dict = _a if isinstance(_a, dict) else {}
    return loc or {}, vai


def local_vision_evidence(loc: dict, hype: bool) -> list[tuple[float, str, str]]:
    """v4.3: улики из локального осмотра всех фото лота."""
    out: list[tuple[float, str, str]] = []
    n = int(loc.get("photos") or 0)
    uniq = int(loc.get("unique") or n)
    studio = int(loc.get("studio") or 0)
    live = int(loc.get("live") or 0)
    if n >= 2 and studio >= n:
        out.append((1.5 if hype else 0.7, "catalog", f"все {n} фото студийные/каталожные — самой вещи у продавца не видно"))
    elif studio and live and studio >= live:
        out.append((0.6, "catalog", f"каталожные фото ({studio}) вперемешку с живыми ({live}) — часть фото может быть чужой"))
    if live >= 3 and loc.get("same_setting"):
        out.append((-1.1, "home_photo", f"{live} живых фото в одной обстановке — вещь снята самим продавцом"))
    elif live >= 2 and not studio:
        out.append((-0.7, "home_photo", f"{live} живых фото — не каталожные кадры"))
    elif live == 1 and not studio:
        out.append((-0.4, "home_photo", "живое фото"))
    if int(loc.get("tags") or 0):
        out.append((-0.8, "tag_photo", "крупный план бирки/этикетки — продавец показывает детали"))
    if int(loc.get("details") or 0) >= 2:
        out.append((-0.4, "detail_photo", f"крупные планы деталей ({loc['details']})"))
    if int(loc.get("collage") or 0):
        out.append((0.5, "collage", "коллаж из нескольких фото — стиль магазинов и байеров"))
    if int(loc.get("people_studio") or 0) >= 2:
        out.append((0.4, "catalog", "модель на студийных фото — как в каталоге магазина"))
    foreign = loc.get("foreign") or []
    if foreign:
        out.append((2.0, "photo_dup", f"фото взято из чужого объявления («{str(foreign[0].get('title') or '')[:40]}»)"))
    small = max(int(loc.get("lowres") or 0), int(loc.get("blurry") or 0))
    if uniq <= 2 and hype:
        out.append((0.3, "few_photos", f"всего {uniq} разных фото — деталей не разглядеть"))
    elif uniq and small >= max(2, uniq * 0.6):
        out.append((0.3, "few_photos", "фото мелкие/размытые — бирки и швы не разглядеть"))
    return out


def ai_vision_evidence(vai: dict, hype: bool) -> list[tuple[float, str, str]]:
    """v4.3: улики из вердикта vision-модели (смотрела на саму вещь)."""
    out: list[tuple[float, str, str]] = []
    verdict = vai.get("verdict")
    if verdict == "original" and vai.get("brand_match") == "no":
        # v5.8: «оригинал, но на фото другой бренд» — это оригинальный Zara, а не заявленный Stone Island:
        # раньше такой ответ сильно тянул лот в «оригинал»
        verdict = "mismatch"
    c = max(0, min(100, int(vai.get("confidence") or 0))) / 100
    reds = vai.get("red_flags") or []
    greens = vai.get("green_flags") or []
    bad_checks = [x for x in (vai.get("checks") or []) if x.get("status") == "bad"]
    tags_seen = vai.get("tags_seen") or []
    if verdict == "replica":
        why = reds[0] if reds else (bad_checks[0]["point"] + ": " + bad_checks[0]["note"] if bad_checks else "визуальные признаки подделки")
        # v5.2: несколько конкретных признаков (красные флаги + проваленные пункты) усиливают вердикт
        extra = min(0.6, 0.2 * max(0, len(reds) + len(bad_checks) - 1))
        out.append((1.2 + 2.8 * c + extra, "vision_bad", f"👁️ ИИ-зрение ({int(c * 100)}%): {why}"[:200]))
    elif verdict == "original":
        why = greens[0] if greens else "детали соответствуют оригиналу"
        # v5.2: «оригинал» без видимых бирок/логотипа весит меньше — модель могла судить по общему виду
        k = 1.0 if (tags_seen or vai.get("brand_visible") or vai.get("style_code")) else 0.6
        out.append((-(0.8 + 2.4 * c) * k, "vision_ok", f"👁️ ИИ-зрение ({int(c * 100)}%): {why}"[:200]))
    elif verdict != "mismatch":
        out.append((0.0, "vision_unclear", "👁️ ИИ-зрение: ключевые детали (бирки, логотип) на фото не видны"))
    if vai.get("brand_match") == "no":
        seen = str(vai.get("brand_seen") or "").strip()
        out.append((0.9 + (0.4 if seen else 0.0), "vision_bad",
                    "👁️ ИИ-зрение: " + (f"на фото логотип {seen[:30]}" if seen else "логотип/бирки не похожи на заявленный бренд")))
    elif hype and verdict != "original" and not vai.get("brand_visible"):
        out.append((0.3, "few_photos", "👁️ логотип и бирки бренда на фото не видно"))
    # v5.2: достоверность фото по мнению модели
    if vai.get("stock_photos") is True:
        out.append((0.9 if hype else 0.4, "catalog", "👁️ ИИ-зрение: фото из интернета/каталога, а не снимки продавца"))
    if vai.get("same_item") == "no":
        out.append((0.6, "vision_bad", "👁️ ИИ-зрение: на фото разные вещи"))
    if vai.get("item_match") == "no":
        out.append((0.6, "vision_bad", "👁️ ИИ-зрение: на фото не та вещь, что заявлена"))
    if verdict != "replica" and (vai.get("style_code") or len(tags_seen) >= 2):
        out.append((-0.3, "tag_photo", "👁️ ИИ-зрение прочитало бирки" + (f" (артикул {vai['style_code'][:20]})"
                                                                             if vai.get("style_code") else "")))
    return out


def hunter_private_seller(listing: dict, trust: dict | None, months: int | None, catalog: int | None,
                          loc: dict | None, contrib: list | None = None) -> bool:
    """
    v5.3 ⚖️ «Охотник»: обычный частник — бытовой профиль (бытовые вещи + 1–2 брендовые), аккаунт старше года и
    живые домашние фото (не каталог). Такому продавцу чек / Certilogo для хайп-бренда не нужен.
    """
    trust = trust or {}
    loc = loc or {}
    if trust.get("reseller_profile"):
        return False
    household = bool(trust.get("household_profile")) or (_to_int_or_none(listing.get("seller_household")) or 0) > 0
    if not household:
        return False
    if months is None or months < HUNTER_MIN_ACCOUNT_MONTHS:
        return False
    live, studio = int(loc.get("live") or 0), int(loc.get("studio") or 0)
    if loc.get("foreign") or catalog == 1 or (studio and studio >= live):
        return False
    return catalog == 0 or live >= 1 or any(t == "home_photo" and w < 0 for w, t, _ in (contrib or []))


def normalize_strictness(v) -> str:
    v = str(v or "").strip().lower()
    return v if v in STRICTNESS_LEVELS else DEFAULT_STRICTNESS


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def analyze(
    listing: dict,
    auth: dict | None = None,
    econ: dict | None = None,
    brand: str = "",
    category: str = "",
    cond: dict | None = None,
    cfg: dict | None = None,
) -> dict:
    """Главная функция ИИ-антиреплики. Детерминирована: одинаковые данные → одинаковый вердикт."""
    cfg = cfg or {}
    auth = auth or {}
    econ = econ or {}
    cond = cond or {}
    enabled = bool(cfg.get("replica_ai_enabled", True))
    strictness = normalize_strictness(cfg.get("replica_ai_strictness"))
    if not enabled:
        return {"enabled": False, "verdict": "", "label": "", "prob": 0, "confidence": 0, "tags": [], "reasons": [],
                "checklist": [], "summary": "", "strictness": strictness, "hard": False}

    title = listing.get("title") or ""
    desc_raw = listing.get("description") or ""
    desc = strip_comparison_mentions(strip_boilerplate(desc_raw))
    raw_text = f"{title} {desc}"
    text = _strip_safe_negations(_norm(raw_text))
    brand = brand or listing.get("brand") or ""
    category = category or listing.get("category") or ""
    hype = brand in HIGH_FAKE_RISK_BRANDS
    # v4.1: Ralph Lauren «городские» серии (Chicago / London / Tokyo / Big Pony / Chief Keef) — тоже хайп
    rl_series = None
    if brand in ("Ralph Lauren", "RRL") or RL_BRAND_RE.search(_norm(title)):
        rl_series = RL_HYPE_SERIES_RE.search(_norm(title))
        if rl_series and (brand in ("Ralph Lauren", "RRL") or not brand):
            hype = True
        else:
            rl_series = None
    price = listing.get("price") or 0
    market = econ.get("market_est")
    ratio = (price / market) if (market and price) else None
    grade = cond.get("grade") or ""

    contrib: list[tuple[float, str, str]] = []  # (вес, тег, объяснение)
    kinds: list[str] = []  # v4.3: «text» — улики из описания/цены (их вес снижается, если ИИ видел саму вещь)

    def add(w: float, tag: str, why: str) -> None:
        contrib.append((w, tag, why))
        kinds.append("other")

    def add_t(w: float, tag: str, why: str) -> None:
        contrib.append((w, tag, why))
        kinds.append("text")

    # ---------------- априорная вероятность по бренду ----------------
    prior = -1.1 if hype else (-2.3 if brand else -1.8)

    # ---------------- текст ----------------
    hard = False
    if rl_series:
        if RL_EVIDENCE_RE.search(text):
            add_t(-0.6, "proof", "Ralph Lauren: есть RN 41381 / QR / чек / история покупки")
        else:
            add_t(1.4, "hype", f"Ralph Lauren «{rl_series.group(0).strip().title()}» — серию массово подделывают, бирок/доказательств нет")
    stop = replica_hit(text)
    if stop:
        if stop in HARD_REPLICA_LABELS:
            hard = True
            add(4.5, "stop", f"стоп-фраза «{stop}» — продавец сам признаёт копию")
        else:
            add(2.4, "stop", f"стоп-фраза перекупа: {stop}")
    hard_text = hard  # продавец сам признал копию (до ступени 1)
    s1 = stage1_check(listing, market=econ.get("market_est"), cond=cond)
    loc, vai = vision_of(listing)
    _seen_item = (vai.get("verdict") == "original" and int(vai.get("confidence") or 0) >= 55
                  and vai.get("brand_match") != "no") or (
        int(loc.get("live") or 0) >= 2 and not int(loc.get("studio") or 0) and not loc.get("foreign"))
    if s1["hit"] and s1["rule"] == "new_cheap" and _seen_item:
        # v4.3: «новое за копейки» — это только цена; если вещь видно на живых фото / ИИ-зрение видит оригинал,
        # это не приговор, а повод проверить
        add_t(1.6, "new_cheap", s1["text"] + " — но на фото видна сама вещь")
    elif s1["hit"]:
        hard = True
        add(4.0, {"size_run": "size_run", "china": "china", "bait": "bait", "stuffing": "stuffing", "new_cheap": "new_cheap"}[s1["rule"]],
            s1["text"] + " (ступень 1 конвейера)")
    if _OBFUSCATION_PHRASES_RE.search(text):
        add(2.6 if hype or not brand else 1.8, "obfuscated", "прячет бренд от модерации («бренд на фото / не указываю»)")
    mixed = _mixed_script_tokens(raw_text)
    if mixed:
        add(2.2, "obfuscated", f"латиница вперемешку с кириллицей в слове «{mixed[0]}» — обход модерации")
    leet = _LEET_BRAND_RE.search(raw_text.lower())
    if leet:
        add(2.0, "obfuscated", f"бренд написан с подменой символов («{leet.group(0)}»)")
    elif _SPACED_WORD_RE.search(_norm(title)):
        add(1.2, "obfuscated", "бренд разбит пробелами/точками («S t o n e»)")
    if is_size_run(raw_text) and not (s1["hit"] and s1["rule"] == "size_run"):
        add(2.3, "size_run", "в наличии сразу несколько размеров — так торгуют партией")
    if _COLORS_RE.search(text):
        add(1.5, "colors", "предлагает другие цвета — ассортимент магазина")
    if _CHINA_RE.search(text) and stop not in ("под заказ", "выкуп с Poizon/Китая"):
        add(1.6, "china", "доставка/заказ из Китая")
    soft = word_hits(SOFT_FAKE_MARKERS, text)
    lux = [m for m in soft if m in ("lux", "люкс", "premium", "премиум", "vip", "турция", "турецк", "производство турция", "китай качество")]
    if lux:
        add_t(min(1.6, 0.8 * len(lux)), "lux", f"маркеры «{lux[0]}» в тексте")
    elif soft and hype:
        add_t(0.4, "shop", f"магазинная формулировка «{soft[0]}»")
    if _SHOUTING_RE.search(text) and hype and ratio is not None and ratio < 0.30:
        add_t(0.7, "shouting", "кричит «100% оригинал» при подозрительно низкой цене")

    # ---------------- цена ----------------
    # v4.2: цена — слабая улика (дёшево ≠ реплика: незнающие продавцы и разбор шкафа — это и есть жир).
    # Веса снижены в ~2 раза, а у ношеной вещи / частника / домашних фото / «вещи мужа» — ещё вдвое.
    _st = auth.get("seller_type") or listing.get("seller_type") or ""
    _cat = _to_int_or_none(listing.get("catalog_photo"))
    cheap_soft = (
        grade in ("good", "fair") or _st == "private" or _cat == 0
        or any(m in text for m in PRIVATE_WARDROBE_MARKERS) or any(w in text for w in UNKNOWING_SELLER_WORDS)
    )
    pm = 0.5 if cheap_soft else 1.0
    if ratio is not None:
        pct = int(ratio * 100)
        if hype:
            if ratio < 0.15:
                add_t(1.4 * pm, "cheap", f"цена {pct}% рынка {brand} — попросите фото бирок")
            elif ratio < 0.25:
                add_t(0.7 * pm, "cheap", f"цена {pct}% рынка {brand} — дешевле обычного")
            elif ratio < 0.35:
                add_t(0.25 * pm, "cheap", f"цена {pct}% рынка — ниже обычного для оригинала")
            elif ratio >= 0.55:
                add_t(-0.6, "fair_price", f"цена {pct}% рынка — адекватна оригиналу")
            if grade in ("new_tag", "like_new") and ratio < 0.25:
                add_t(0.6, "cheap", "«новое» хайп-бренда за бесценок")
        elif ratio < 0.10:
            add_t(0.3 * pm, "cheap", f"цена {pct}% рынка — очень дёшево")

    # ---------------- продавец ----------------
    seller_type = auth.get("seller_type") or listing.get("seller_type") or ""
    if seller_type == "shop":
        add(0.9, "shop", "магазин / перекуп с ассортиментом")
    clones = int(listing.get("clone_count") or 1)
    if clones >= 2:
        add(min(2.0, 0.7 * (clones - 1)), "clones", f"{clones} одинаковых лота у продавца")
    lots = int(listing.get("seller_brand_lots") or 1)
    if lots >= 4:
        add(1.2, "many_lots", f"{lots} лотов {brand or 'одного бренда'} у одного продавца")
    months = seller_account_months(listing.get("seller_since"))
    reviews = _to_int_or_none(listing.get("seller_reviews"))
    rating = _parse_rating(listing.get("seller_rating"))
    if months is not None:
        if months < 2:
            add(1.0, "new_acc", "аккаунту меньше 2 месяцев")
            if hype and (reviews or 0) == 0 and ratio is not None and ratio < 0.30:
                add(0.8, "new_acc", "новый аккаунт без отзывов + дешёвый хайп — классика реплик")
        elif months < 6:
            add(0.4, "new_acc", f"аккаунту {months} мес.")
        elif months >= 24:
            add(-0.9, "trusted", f"аккаунту {months // 12} г.+")
        elif months >= 12:
            add(-0.6, "trusted", "аккаунту больше года")
    if reviews is not None:
        if reviews == 0 and (months is None or months < 12):
            add(0.5, "new_acc", "нет отзывов")
        elif reviews >= 20:
            add(-0.8, "trusted", f"{reviews} отзывов")
        elif reviews >= 5:
            add(-0.4, "trusted", f"{reviews} отзывов")
    if rating is not None:
        if rating < 4.0:
            add(0.6, "low_rating", f"рейтинг продавца {rating}")
        elif rating >= 4.8 and (reviews is None or reviews >= 5):
            add(-0.3, "trusted", f"рейтинг {rating}")

    # ---------------- v4.0: Seller Trust Score (ступень 2) ----------------
    from app.seller_trust import compute_trust

    trust = compute_trust(listing, is_new_item=_new_claim(text, cond), branded=bool(brand))
    for fl in trust["flags"]:
        pts, why = fl["points"], fl["text"]
        if pts <= -50:
            tid = "nick" if "нике" in why else ("new_ads" if "«Новое»" in why else "new_acc")
            if tid == "new_acc" and months is not None and months < 2:
                add(0.8, "low_trust", why)  # возраст уже учтён выше — добавляем только связку «новый + новая вещь»
            else:
                add(1.6 if tid == "nick" else 1.8, tid, why)
        elif pts >= 40 and "бытов" in why:
            add(-1.5, "household", why)
    photo_dups = int(listing.get("photo_dupes") or 0)
    if photo_dups >= 2:
        add(min(2.2, 0.8 + 0.35 * photo_dups), "photo_dup", f"это же фото в {photo_dups + 1} объявлениях (дубли по pHash)")
    elif photo_dups == 1:
        add(0.7, "photo_dup", "это же фото найдено в другом объявлении")

    # ---------------- фото ----------------
    catalog = _to_int_or_none(listing.get("catalog_photo"))
    _imgs = listing.get("images")
    imgs: list = _imgs if isinstance(_imgs, list) else []
    n_loc = int(loc.get("photos") or 0)
    if n_loc >= 2:
        # v4.3: 👁️ осмотрены ВСЕ фото — смотрим на то, как показана вещь, а не на одно первое фото
        for w, tid, why in local_vision_evidence(loc, hype):
            add(w, tid, why)
    else:
        if catalog == 1:
            add(1.6 if hype else 0.6, "catalog", "фото из каталога (белый студийный фон Poizon/1688)")
        elif catalog == 0:
            add(-0.8, "home_photo", "живые домашние фото")
        if n_loc == 1 and loc.get("tags"):
            add(-0.6, "tag_photo", "на фото крупно видна бирка/этикетка")
        if len(imgs) == 1 and hype:
            # v5.2: одно фото у хайп-бренда — подлинность не проверить (сильнее, если число фото точно известно)
            add(0.6 if (listing.get("deep_fetched") or listing.get("photo_count")) else 0.3, "few_photos", "всего одно фото")
    # v4.3: 👁️ ИИ-зрение — вердикт vision-модели по самой вещи (логотип, бирки, швы, фурнитура)
    vai_ok = bool(vai.get("verdict")) and not vai.get("error")
    vconf = int(vai.get("confidence") or 0) if vai_ok else 0
    if vai_ok:
        for w, tid, why in ai_vision_evidence(vai, hype):
            add(w, tid, why)

    # ---------------- доказательства оригинала ----------------
    strong = [w for w in STRONG_AUTH_WORDS if w in text]
    if strong:
        add_t(-2.2, "proof", f"есть доказательство: {strong[0]}")
    if _STORE_RE.search(text):
        add_t(-1.4, "store", "указано, где куплено (магазин / за границей)")
    if _LEGIT_CHECK_RE.search(text):
        add_t(-1.6, "legit_check", "легит-чек / согласен на любые проверки")
    if _ARTICLE_RE.search(text):
        add_t(-0.5, "article", "указан артикул — можно сверить")
    if any(m in text for m in PRIVATE_WARDROBE_MARKERS) or seller_type == "private":
        add_t(-1.0, "wardrobe", "вещь из личного гардероба")
    unk = next((w for w in UNKNOWING_SELLER_WORDS if w in text), "")
    if unk and not stop:
        add_t(-1.3, "unknowing", f"«{unk}» — продаёт вещь родственника / разбирает шкаф")
    slang = [s for s in detect_slang(raw_text) if re.search(r"\sсо?\s", s[1])]  # описательные: «кофта с очками»
    if slang and not stop:
        add_t(-0.8, "unknowing", f"бренд не назван, описан как {slang[0][1]} — перекупы реплик всегда пишут бренд для поиска")
    if hype and grade in ("good", "fair"):
        add_t(-0.4, "worn", "ношеная вещь — реплики обычно продают новыми")
    if len(desc) >= 250 and seller_type != "shop" and not stop:
        add_t(-0.3, "wardrobe", "подробное «живое» описание")

    # ---------------- v4.3: «смотрим на вещь, а не на описание» ----------------
    # Если вещь осмотрена (ИИ-зрение уверено или локально разобраны 3+ фото), улики из текста и цены весят меньше.
    if vai_ok and vai.get("verdict") in ("original", "replica") and vconf >= 55:
        text_k = 0.35
    elif n_loc >= 3:
        text_k = 0.6
    elif n_loc >= 1 or vai_ok:
        text_k = 0.8
    else:
        text_k = 1.0
    if text_k < 1.0:
        contrib = [(round(w * text_k, 2) if k == "text" else w, t, why) for (w, t, why), k in zip(contrib, kinds, strict=True)]

    # ---------------- v5.3 ⚖️ «Охотник»: обычный частник ----------------
    private_ok = False
    if strictness == "hunter":
        contrib = [(round(w * HUNTER_HOME_PHOTO_MULT, 2) if (t == "home_photo" and w < 0) else w, t, why)
                   for w, t, why in contrib]
        private_ok = hunter_private_seller(listing, trust, months, catalog, loc, contrib)

    # ---------------- итог ----------------
    z = prior + sum(w for w, _, _ in contrib)
    prob = _sigmoid(z)
    if hard:
        prob = max(prob, 0.97)
    t_rep, t_chk = STRICTNESS_LEVELS[strictness]

    # Насколько полны данные (уверенность ИИ в собственном вердикте)
    coverage = 25
    if len(desc) >= 40:
        coverage += 15
    if months is not None or reviews is not None:
        coverage += 18
    if catalog is not None:
        coverage += 12
    if ratio is not None:
        coverage += 10
    if rating is not None:
        coverage += 5
    if len(imgs) >= 3:
        coverage += 5
    if n_loc >= 3:
        coverage += 10
    if vai_ok and vai.get("verdict") != "unclear":
        coverage += 10 + vconf // 6
    decisive = abs(z)
    confidence = min(97, coverage + int(min(20, decisive * 4)))
    if hard:
        confidence = max(confidence, 92)

    positive_evidence = any(w < 0 and tag in ("proof", "store", "legit_check", "wardrobe", "home_photo", "trusted",
                                              "vision_ok", "tag_photo")
                            for w, tag, _ in contrib)
    # Осознанность: «явная реплика» без стоп-фразы — только когда сходятся минимум 2 независимых группы улик
    red_groups = {tid for w, tid, _ in contrib if w >= 0.8}
    # (поведенческие улики продавца — шифрование бренда, размерный/цветовой ряд, Китай — достаточно и одной при p ≥ 90%)
    behavioral = red_groups & {"obfuscated", "size_run", "stop", "colors", "china", "nick", "new_ads", "photo_dup", "vision_bad"}
    vision_strong_bad = vai_ok and vai.get("verdict") == "replica" and vconf >= 75
    if hard or (prob >= t_rep and (len(red_groups) >= 2 or (behavioral and prob >= 0.9) or vision_strong_bad)):
        verdict = "replica"
    elif prob >= t_chk and not (private_ok and not red_groups and prob < t_rep):
        verdict = "check"
    else:
        verdict = "original"
        # Максимальная осознанность: хайп без единого доказательства оригинала → только «проверить»
        if hype and strictness == "max" and not positive_evidence:
            verdict = "check"
        elif strictness in ("max", "high") and confidence < 40 and hype:
            verdict = "check"
        elif strictness == "hunter" and hype and confidence < 40 and not private_ok:
            verdict = "check"

    # ---------------- теги ----------------
    tags: list[dict] = []
    seen: set[str] = set()

    def tag(tid: str, why: str = "") -> None:
        if tid in seen or tid not in TAGS:
            return
        seen.add(tid)
        emoji, text_ = TAGS[tid]
        tags.append({"id": tid, "emoji": emoji, "text": text_, "tone": _TAG_TONE.get(tid, "info"), "why": why})

    v = VERDICTS[verdict]
    tags.append({"id": verdict, "emoji": v["emoji"], "text": v["label"][2:].strip(), "tone": v["tone"],
                 "why": f"вероятность реплики {int(round(prob * 100))}%"})
    seen.add(verdict)
    for w, tid, why in sorted(contrib, key=lambda x: -abs(x[0])):
        if (verdict == "replica" and w > 0) or (verdict != "replica" and abs(w) >= 0.5):
            tag(tid, why)
    hint = ""
    if hype or category == "footwear":
        hint = AUTH_TAG_HINTS.get(brand) or (SNEAKER_AUTH_HINT if category == "footwear" else "")
        if rl_series and not hint:
            hint = AUTH_TAG_HINTS.get("Ralph Lauren", "")
    if verdict == "check" or (hype and verdict == "original" and not any(t in seen for t in ("proof", "legit_check"))):
        tag("ask_tag", hint or "фото внутренних бирок, изнанки и швов")
    if private_ok and verdict == "original":
        tag("private_ok", "бытовой профиль + аккаунт > 1 года + живые домашние фото — чек/Certilogo не обязателен")
    if hype and verdict != "replica":
        tag("hype", f"{brand} «{rl_series.group(0).strip().title()}» — серия, которую часто подделывают" if rl_series
            else f"{brand} входит в топ подделываемых брендов")
    if confidence < 50 and verdict != "replica":
        tag("low_data", "нет данных о продавце/фото — нажмите «Догрузить» и «Проверить фото»")

    # ---------------- объяснение ----------------
    reasons = [{"text": why, "weight": round(w, 1)} for w, _, why in sorted(contrib, key=lambda x: -abs(x[0]))][:8]
    checklist: list[str] = []
    if verdict != "original" or hype:
        if hint:
            checklist.append(f"Запроси фото: {hint}")
        else:
            checklist.append("Запроси фото внутренних бирок (состав, страна, код), изнанки и швов")
        if catalog == 1 or (months is not None and months < 6) or catalog is None:
            checklist.append("Попроси живое фото вещи рядом с листком: ник продавца + сегодняшняя дата")
        if rl_series:
            checklist[0] = RL_CHECKLIST
        if category == "footwear":
            checklist.append("Фото стелек, подошвы и бирки на языке; сверь артикул с цветом пары в Google/StockX")
        if catalog == 1:
            checklist.append("Прогони фото через Google Lens / Яндекс — каталожные кадры находятся за секунды")
        if _STORE_RE.search(text) and not strong:
            checklist.append("Попроси фото чека / письма с заказом из магазина")
        if months is None:
            checklist.append("Открой профиль: возраст аккаунта, отзывы, другие лоты (кнопка «Догрузить»)")
    if vai_ok:
        for a in (vai.get("ask_seller") or [])[:2]:
            item = f"👁️ ИИ-зрение просит: {a}"
            if item not in checklist:
                checklist.append(item)
    pos_cnt = sum(1 for w, _, _ in contrib if w < 0)
    neg_cnt = sum(1 for w, _, _ in contrib if w > 0)
    if verdict == "replica":
        summary = f"Реплика с вероятностью {int(round(prob * 100))}%: " + "; ".join(r["text"] for r in reasons if r["weight"] > 0)[:180]
    elif verdict == "check":
        summary = (f"Вероятность реплики {int(round(prob * 100))}% — {neg_cnt} тревожн. и {pos_cnt} подтвержд. признаков. "
                   "Перед покупкой проверь по чек-листу.")
    else:
        summary = f"Похоже на оригинал: вероятность реплики {int(round(prob * 100))}%" + (
            f", подтверждения — {', '.join(r['text'] for r in reasons if r['weight'] < 0)[:140]}" if pos_cnt else "")

    return {
        "enabled": True,
        "version": AI_VERSION,
        "verdict": verdict,
        "label": v["label"],
        "tone": v["tone"],
        "prob": int(round(prob * 100)),
        "confidence": int(confidence),
        "strictness": strictness,
        "private_ok": private_ok,
        "hard": hard,
        "tags": tags[:9],
        "reasons": reasons,
        "checklist": checklist[:5],
        "summary": summary,
        "tag_hint": hint,
        "stage1": s1,
        "trust": trust,
        # v4.3: реплика только из-за цены («новое за копейки») — такой лот ещё можно спасти осмотром фото
        "price_only": bool(verdict == "replica" and not hard_text and s1.get("hit") and s1.get("rule") == "new_cheap"
                           and not (red_groups & {"obfuscated", "size_run", "china", "photo_dup", "vision_bad"})),
        # v4.3: 👁️ зрение
        "vision": {
            "local_photos": n_loc,
            "local_notes": (loc.get("notes") or [])[:6],
            "ai_verdict": vai.get("verdict") if vai_ok else "",
            "ai_confidence": vconf,
            "ai_error": vai.get("error") or "",
            "text_weight": text_k,
        },
        # ИИ-зрение уверенно видит оригинал → «жёсткие» текстовые флаги (дёшево + каталог) не красят светофор в 🔴
        "vision_override": bool(vai_ok and vai.get("verdict") == "original" and vconf >= 70 and not hard),
    }
