"""
Интеллектуальный фильтр мусора и подделок, авто-оценка состояния (4..10/10),
классификатор (👕 Одежда / 👟 Обувь), точный расчёт чистой маржи с учётом линейки,
материала и площадки покупки (Avito / Юла / Мешок), прогноз срока продажи
и рейтинг «🔥 Весь жир» — самые жирные сделки со всех площадок.

v3.0 — исправления:
  * все стоп-слова и спам-фразы ищутся по ГРАНИЦАМ СЛОВ: «паль» больше не убивает «пальто»,
    «полупальто», «купальник», «спальник»; «очки» не ловит «курточки»; «услуга» не ловит «услугами»;
  * «8.5/10» и «9.5/10» больше не распознаются как «5/10» (с нюансами);
  * «пятнистый» камуфляж не считается «пятном», «катышков нет» — не нюанс;
  * подвалы продавцов (шкала винила, правила магазина, условия доставки) вырезаются перед оценкой;
  * «размер 48-50» больше не считается магазинным размерным рядом;
  * «MM6 Maison Margiela» / «Rick Owens DRKSHDW» / «RRL Ralph Lauren» — диффузные линии определяются верно.

v3.5 «Smart Analyst Edition»:
  * Seasonality Engine (app/season.py): 🔥 в сезон ×1.25 к скорости, 📈 предсезонье ×1.1,
    ❄️ несезон +45–60 дней и «Заморозка денег» для вещей дороже ~450 ₽;
  * Decision Explainer: build_verdict() — списки «✅ ЗА» / «⚠️ ПРОТИВ» для каждого лота;
  * светофор легитности 🔴/🟡/🟢 (legit_light): стоп-фразы перекупов, новый аккаунт + хайп-бренд,
    «новое с биркой» дешевле 15% ритейла, каталожное фото (белый студийный фон) + подсказка,
    какую бирку запросить (Certilogo / Gold Tag / артикул на языке);
  * кросс-проверка «Новое»: «носил / б/у / следы носки» или цена < 600 ₽ без бирки → 7/10 (б/у);
  * потолок цены массовых линеек (NB 574/373/X-90, базовый Nike), словарь сленга незнающих продавцов
    («кофта с очками», «толстовка с акулой», «стоник»…);
  * полная экономика: доставка до ПВЗ + упаковка входят во вложения, маржу и ROI.
"""
from __future__ import annotations

import re
from datetime import datetime
from functools import lru_cache

from app import season as season_mod
from app.config import (
    AUTH_TAG_HINTS,
    BRAND_ALIASES,
    BRAND_EST_RESALE,
    DEFAULT_PACKAGING_COST,
    DEFAULT_PVZ_COST,
    FAST_LIQUIDITY_BRANDS,
    HIGH_FAKE_RISK_BRANDS,
    LINE_RULES,
    MASS_LINE_CEILINGS,
    MATERIAL_RULES,
    NICHE_ARCHIVE_BRANDS,
    SLANG_BRAND_HINTS,
    SNEAKER_AUTH_HINT,
    SOURCES,
    TIER1_BRANDS,
)

_B = r"(?<![a-zа-я0-9])"   # левая граница слова (латиница + кириллица + цифры)
_E = r"(?![a-zа-я0-9])"    # правая граница слова


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower().replace("ё", "е")).strip()


# ---------------------------------------------------------------------------
# Безопасные отрицания: «не реплика», «копия чека», «садится 1:1» и т.п.
# ---------------------------------------------------------------------------
SAFE_NEGATIONS = (
    "не реплика",
    "не реплики",
    "не копия",
    "не паль",
    "не подделка",
    "не фейк",
    "никаких копий",
    "никаких реплик",
    "копия не интересует",
    "копии не предлагать",
    "копий нет",
    "копия чека",
    "копию чека",
    "копии чека",
    "копия бирки",
    "копия документов",
    "обмен не интересует",
    "обмен не предлагать",
    "обмена нет",
    "без обмена",
    "не на обмен",
)

_SAFE_PHRASE_RES = (
    # «размер 1:1», «садится 1 в 1», «соответствует 1к1», «1:1 по размеру»
    re.compile(
        r"(?:размер\w*|маломер\w*|большемер\w*|соответств\w*|садит\w*|сидит|сел[аио]?|в\s+размер|по\s+размеру|идет|идут)"
        r"\s*[-:—]?\s*(?:1\s*[:к]\s*1|1\s+в\s+1|один\s+в\s+один)"
    ),
    re.compile(r"(?:1\s*[:к]\s*1|1\s+в\s+1)\s+(?:по\s+размеру|в\s+размер|размер\w*|по\s+сетке)"),
    # «коробка не оригинальная», «не оригинальные шнурки» — вещь при этом оригинал
    re.compile(r"(?:коробк\w*|упаковк\w*|шнурк\w*|стельк\w*|пыльник\w*|пакет\w*|бирк\w*)\s+(?:\S+\s+)?не\s*оригинал\w*"),
    re.compile(r"не\s*оригинал\w*\s+(?:коробк\w*|упаковк\w*|шнурк\w*|стельк\w*|пыльник\w*|пакет\w*)"),
    # «реплики не предлагать», «копии не интересуют», «никаких подделок», «без фейков»
    re.compile(
        r"(?:реплик\w*|копи[яиюей]\w*|подделк\w*|подделок|фейк\w*|паль|палев\w*)\s+"
        r"(?:не\s+предлага\w*|не\s+интересу\w*|не\s+прода\w*|не\s+торгу\w*|не\s+держ\w*|нет|исключены|не\s+бывает)"
    ),
    re.compile(r"(?:не|никаких|без|ни\s+каких)\s+(?:реплик\w*|копий|копии|подделок|подделк\w*|фейк\w*|паленых|паленок|паль)(?![a-zа-я])"),
    # Maison Margiela Replica — оригинальная модельная линия, а не подделка
    re.compile(r"(?:maison\s+margiela|margiela|маржела|марджела|mm6?)\s+replica|replica\s+(?:gat|german\s+army|sneakers?|low|high)|реплика\s+гат"),
)


def _strip_safe_negations(text: str) -> str:
    cleaned = text
    for phrase in SAFE_NEGATIONS:
        cleaned = cleaned.replace(phrase.replace("ё", "е"), " ")
    for rx in _SAFE_PHRASE_RES:
        cleaned = rx.sub(" ", cleaned)
    return cleaned


# ---------------------------------------------------------------------------
# Подвалы продавцов (шкала оценки винила, правила, доставка) — вырезаем до оценки состояния
# ---------------------------------------------------------------------------
BOILERPLATE_MARKERS = (
    "шкала оценки",
    "оценка состояния винила",
    "оценка состояния пластинок",
    "градация состояния",
    "система оценки",
    "правила продавца",
    "правила магазина",
    "прежде, чем нажать",
    "прежде чем нажать",
    "перед покупкой ознакомьтесь",
    "перед покупкой прочитайте",
    "условия продажи",
    "условия доставки",
    "условия оплаты",
    "об оплате и доставке",
    "оплата и доставка:",
    "доставка и оплата:",
    "уважаемые покупатели",
    "уважаемый покупатель",
    "внимание покупателям",
    "о продавце",
    "мои другие лоты",
    "другие мои лоты",
    "смотрите другие мои",
    "другие мои объявления",
    "посмотрите другие объявления",
    "возврат не принимается",
    "возврат не производится",
    "лоты отправляются",
    "объединяю лоты",
    "объединение лотов",
)


def strip_boilerplate(description: str) -> str:
    """Отрезает типовой «подвал» продавца, чтобы его слова «дефекты/потёртости» не портили оценку вещи."""
    if not description:
        return ""
    low = description.lower().replace("ё", "е")
    cut = len(description)
    for m in BOILERPLATE_MARKERS:
        idx = low.find(m)
        if idx != -1:
            cut = min(cut, idx)
    return description[:cut]


# ---------------------------------------------------------------------------
# Нюансы состояния
# ---------------------------------------------------------------------------
NUANCE_PATTERNS = (
    (r"нюанс", "нюанс"),
    (r"дефект", "дефект"),
    (r"пятн(?!ист)", "пятно"),
    (r"пятнышк", "пятно"),
    (r"дырк", "дырка"),
    (r"дырочк", "микро-дырочка"),
    (r"прожег", "прожёг"),
    (r"прожог", "прожёг"),
    (r"порыв", "надрыв"),
    (r"надрыв", "надрыв"),
    (r"потертост", "потёртости"),
    (r"зацепк", "зацепка"),
    (r"затяжк", "зацепка"),
    (r"катышк", "катышки"),
    (r"катышек", "катышки"),
    (r"выцвел", "выцвел цвет"),
    (r"выгорел", "выцвел цвет"),
    (r"стерта подошв", "стёрта подошва"),
    (r"стерлась подошв", "стёрта подошва"),
    (r"треснула подошв", "трещина подошвы"),
    (r"трещин\w* (?:на )?подошв", "трещина подошвы"),
    (r"отклеил", "отклеилась подошва"),
    (r"задники протерт", "протёрты задники"),
    (r"протерт\w* задник", "протёрты задники"),
    (r"без патча", "без патча"),
    (r"патч утерян", "без патча"),
    (r"молния заедает", "проблема с молнией"),
    (r"заедает молни", "проблема с молнией"),
    (r"сломана молния", "сломана молния"),
    (r"сломан\w* замок", "сломана молния"),
    (r"требует стирки", "требует стирки"),
    (r"требует химчистки", "нужна химчистка"),
    (r"нужна химчистка", "нужна химчистка"),
)
_NUANCE_RES = tuple((re.compile(_B + p), label) for p, label in NUANCE_PATTERNS)

SEVERE_NUANCES = {
    "дырка", "микро-дырочка", "прожёг", "надрыв", "пятно",
    "без патча", "сломана молния", "стёрта подошва", "отклеилась подошва",
    "трещина подошвы", "протёрты задники", "нужна химчистка",
}

_COND_TERMS = (
    r"нюанс\w*|дефект\w*|пятен|пятна|пятнышек|дыр|дырок|дырочек|потертост\w*|зацепок|затяжек|"
    r"катышек|катышков|следов\s+носки|изъян\w*|повреждени\w*|прожогов|заломов"
)
_NEGATED_COND_RE = re.compile(
    r"(?:без|нет|отсутству\w+|никаких|ни\s+одного|ни\s+единого)\s+(?:каких[-\s]*либо\s+|видимых\s+|явных\s+|единого\s+|существенных\s+)?"
    r"(?:" + _COND_TERMS + r")"
    r"(?:\s*(?:,|и|или|/)\s*(?:" + _COND_TERMS + r"))*"
)
_POST_NEGATED_COND_RE = re.compile(r"(?:" + _COND_TERMS + r")\s+(?:нет|отсутству\w+|не\s+имеется|не\s+обнаружено)")

SAFE_CONDITION_NEGATIONS = (
    "не выцвел",
    "не выцвела",
    "не выгорел",
    "не растянут",
    "без нюансов",
    "без дефектов",
)


def detect_nuances(title: str, description: str = "") -> list[str]:
    """Находит упоминания дефектов/нюансов, игнорируя «без пятен и нюансов», «катышков нет» и подвалы продавца."""
    txt = _norm(f"{title} {strip_boilerplate(description)}")
    txt = _NEGATED_COND_RE.sub(" ", txt)
    txt = _POST_NEGATED_COND_RE.sub(" ", txt)
    for safe in SAFE_CONDITION_NEGATIONS:
        txt = txt.replace(safe, " ")
    found: list[str] = []
    for rx, label in _NUANCE_RES:
        if label not in found and rx.search(txt):
            found.append(label)
    return found


# ---------------------------------------------------------------------------
# Реплики, спам, услуги, мусор — всё по границам слов
# ---------------------------------------------------------------------------
REPLICA_PATTERNS = (
    (r"реплик\w*", "реплика"),
    (r"копи[яию]" + _E, "копия"),
    (r"(?:люкс|lux|luxe|premium|премиум|vip|топ|топовое|фабричн\w*)\s+качеств\w*", "люкс-качество"),
    (r"качеств\w*\s+(?:люкс|lux|premium|премиум|vip|ааа|aaa|оригинала|как\s+у\s+оригинала)", "люкс-качество"),
    (r"оригинальн\w+\s+качеств\w*", "«оригинальное качество»"),
    (r"original\s+quality|mirror\s+quality|high\s+copy|best\s+copy|top\s+copy|(?<![a-z])replica(?![a-z])|(?<![a-z])fake(?![a-z])", "replica"),
    (r"зеркальн\w+\s+(?:копи\w*|качеств\w*|реплик\w*)", "зеркальная копия"),
    (r"не\s+отличить\s+от\s+оригинал\w*|не\s+отличишь\s+от\s+оригинал\w*|один\s+в\s+один\s+с\s+оригинал\w*", "«не отличить от оригинала»"),
    (r"1\s*[:к]\s*1" + _E, "1:1"),
    (r"1\s+в\s+1" + _E, "1 в 1"),
    (r"(?:ааа|aaa)\+*(?:\s+качеств\w*)?" + _E, "AAA"),
    (r"паль" + _E, "паль"),
    (r"палев\w*", "паль"),
    (r"пален(?:ые|ая|ый|ое|ку|ка|ки)" + _E, "паль"),
    (r"дубликат\w*", "дубликат"),
    (r"не\s*оригинал\w*", "не оригинал"),
    (r"неоригинал\w*", "не оригинал"),
    (r"фейк\w*", "фейк"),
    (r"под\s+заказ" + _E, "под заказ"),
    (r"на\s+заказ\s+из", "под заказ"),
    (r"(?:выкуп|заказ|доставка|привезу|везу)\w*\s+(?:с|из|со)\s+(?:poizon|пойзон|пойзона|китая|china|taobao|таобао|1688|aliexpress|алиэкспресс)", "выкуп с Poizon/Китая"),
    (r"(?:выкуп|заказ)\s+(?:poizon|пойзон)", "выкуп с Poizon/Китая"),
    (r"услуги\s+байера|байер\s+из", "услуги байера"),
    (r"оптом" + _E, "оптом"),
    (r"мелкий\s+опт|крупный\s+опт|оптовые\s+цены|оптовик\w*", "оптом"),
    (r"дропшип\w*", "дропшиппинг"),
    (r"прямой\s+поставщик|от\s+производителя", "поставщик"),
    (r"все\s+размеры\s+в\s+наличии|в\s+наличии\s+все\s+размеры|есть\s+все\s+размеры|все\s+размеры\s+есть", "размерный ряд"),
    (r"размерный\s+ряд|много\s+размеров|наличие\s+размеров\s+уточняйте|уточняйте\s+(?:наличие\s+)?размер\w*|размеры\s+в\s+ассортименте|в\s+наличии\s+размеры", "размерный ряд"),
    (r"другие\s+цвета\s+(?:в\s+наличии|уточняйте)|любые\s+цвета\s+и\s+размеры", "магазинный ассортимент"),
    # v3.5: стоп-фразы перекупов/китайских реплик
    (r"фабричн\w*\s+(?:китай|китая|пошив\w*|производств\w*|реплик\w*)", "фабричный Китай"),
    (r"(?:пиши|пишите|напиши|напишите)\s+(?:свой\s+|нужный\s+|ваш\s+)?размер\w*\s+(?:в\s+)?(?:лс|личк\w*|личные|сообщени\w*|чат|директ|директе)", "«пиши размер в лс»"),
    (r"привез\w*\s+любой\s+размер|любой\s+размер\s+(?:под\s+заказ|привез\w*|в\s+наличии|за\s+\d)|любые\s+размеры\s+(?:под\s+заказ|в\s+наличии)", "«привезу любой размер»"),
    (r"(?:poizon|пойзон)\s+(?:оригинал|качеств\w*)|с\s+(?:poizon|пойзона)\s+под\s+заказ", "выкуп с Poizon/Китая"),
)
_REPLICA_RES = tuple((re.compile(_B + p), label) for p, label in REPLICA_PATTERNS)
# Совместимость со старым API (UI/тесты читали список фраз)
REPLICA_AND_SPAM_PHRASES = tuple(label for _, label in REPLICA_PATTERNS)

_STYLE_OF_RE = re.compile(_B + r"в\s+стиле\s+([a-zа-я0-9'&.\-]+(?:\s+[a-zа-я0-9'&.\-]+){0,2})")

SERVICE_AND_TRASH_PATTERNS = (
    (r"прокат" + _E, "прокат"),
    (r"в\s+аренду|сдам\s+в\s+аренду|сдаю\s+в\s+аренду", "аренда"),
    (r"(?:оказываю|предлагаю|предоставляю)\s+услуг\w*|услуг[аи]\s+по\s+", "услуга"),
    (r"ремонт\s+(?:обуви|одежды|курток|молний)" + _E, "ремонт"),
    (r"услуги\s+химчистки|химчистка\s+(?:обуви|одежды|кроссовок)\s+(?:от|за|под\s+ключ)|принимаем\s+в\s+химчистку", "химчистка (услуга)"),
    (r"услуги\s+ателье|ателье\s+по\s+(?:ремонту|пошиву)|индивидуальный\s+пошив|пошив\s+на\s+заказ", "ателье (услуга)"),
    (r"на\s+запчасти|на\s+тряпки|под\s+восстановление|на\s+ветошь", "на запчасти"),
    (r"отдам\s+даром|отдам\s+бесплатно", "даром"),
    (r"только\s+обмен|обмен\s+на\s+", "обмен"),
    (r"коробка\s+от\s+|пустая\s+коробка|коробка\s+без\s+(?:обуви|кроссовок)", "коробка"),
    (r"пакет\s+(?:цум|длт|tsum|dlt)|бумажный\s+пакет|фирменный\s+пакет", "пакет"),
    (r"патч\s+отдельно|только\s+патч|патч\s+без\s+(?:вещи|куртки)", "патч"),
    (r"пуговицы\s+для|навесная\s+бирка|бирка\s+отдельно|набор\s+бирок", "фурнитура"),
    (r"парфюм\w*|туалетная\s+вода|духи" + _E + r"|eau\s+de\s+(?:parfum|toilette)", "парфюм"),
    (r"чехол\s+(?:для|на)\s+(?:iphone|айфон|телефон|airpods)", "чехол"),
)
_SERVICE_RES = tuple((re.compile(_B + p), label) for p, label in SERVICE_AND_TRASH_PATTERNS)

TITLE_JUNK_RE = re.compile(
    r"^\s*(коробк[аи]|пакет\b|пыльник|бирк[аи]|патч\b|пуговиц|шнурк|стельк|вешалк|плечик|чек\b|"
    r"куплю\b|ищу\b|обменяю\b|продано\b|продана\b|продан\b|скупка\b|выкуплю\b|приму\b)",
    re.IGNORECASE,
)

_SIZE_RANGE_RE = re.compile(r"(размер[ыа]?|размеры)\s*[:\-]?\s*(\d{2})(?:[.,]5)?\s*[-–—/]\s*(\d{2})(?:[.,]5)?")
_SIZE_LIST_RE = re.compile(
    r"размер(?:ы|ов)?\s*[:\-]?\s*(?:(?:xxs|xs|s|m|l|xl|xxl|2xl|3xl|\d{2}(?:[.,]5)?)\s*[,;/]\s*){3,}"
    r"(?:xxs|xs|s|m|l|xl|xxl|2xl|3xl|\d{2}(?:[.,]5)?)"
)
# Совместимость со старым кодом
SIZE_RUN_RE = _SIZE_LIST_RE


def is_size_run(text: str) -> bool:
    """Магазинный размерный ряд («размеры 40-45», «размеры: S, M, L, XL»), но НЕ «размер 48-50» одной вещи."""
    t = _norm(text)
    if _SIZE_LIST_RE.search(t):
        return True
    for m in _SIZE_RANGE_RE.finditer(t):
        plural = m.group(1).startswith("размеры")
        a, b = int(m.group(2)), int(m.group(3))
        diff = b - a
        if diff <= 0:
            continue
        if (plural and diff >= 3) or diff >= 5:
            return True
    return False


KIDS_PATTERNS = (
    r"детск(?:ие|ая|ий|ое|их|ую)" + _E,
    r"на\s+(?:мальчика|девочку|малыша)",
    r"для\s+(?:мальчика|девочки|малыша|ребенка|детей)",
    r"ясельн\w*",
    r"дошкольн\w*",
    r"школьн\w+\s+форм\w*",
    r"рост\s+(?:8[0-9]|9[0-9]|1[0-4][0-9]|15[0-2])" + _E,
    r"на\s+(?:[1-9]|1[0-2])\s*(?:-|–)?\s*(?:[1-9]|1[0-3])?\s*(?:лет|года|год)" + _E,
)
_KIDS_RES = tuple(re.compile(_B + p) for p in KIDS_PATTERNS)
KIDS_PHRASES = ("детские", "детская", "детский", "детское")

FOOTWEAR_KEYWORDS = (
    "кроссовк", "кросовк", "кроссы", "кросы", "кеды", "кед ", "ботинк", "полуботинк", "туфл", "лофер",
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
    "tabi", "replica gat", "triple s", "balenciaga track", "track sneaker", "track.2", "balenciaga 3xl", "10xl", "speed trainer", "ботиночк", "туфельк", "сникерс",
    "balenciaga defender", "bouncer", "mostro", "speedcat", "cloudmonster",
)

CLOTHING_KEYWORDS = (
    "куртк", "курточк", "пуховик", "пухович", "ветровк", "парка", "парку", "пальто", "полупальто",
    "плащ", "тренч", "бомбер", "анорак", "жилет", "безрукавк", "овершот",
    "штормовк", "мембран", "дубленк", "дублёнк", "шуба", "полушубок", "косух",
    "худи", "зип-худи", "кофточк", "маечк", "футболочк", "свитерок", "зипк", "толстовк", "свитшот", "кофт", "пайта",
    "свитер", "джемпер", "пуловер", "кардиган", "водолазк", "лонгслив",
    "флиск", "флисов", "футболк", "тишк", "поло ", "майк", "рубашк", "сорочк",
    "джинс", "брюк", "штан", "джоггер", "карго", "чинос", "слакс", "шорт",
    "бридж", "олимпийк", "мастерк", "спортивный костюм", "костюм", "пиджак",
    "блейзер", "жакет", "плать", "сарафан", "юбк", "комбинезон",
    "hoodie", "sweatshirt", "jacket", "puffer", "parka", "overshirt", "smock",
    "fleece", "cardigan", "sweater", "knit", "jeans", "trousers", "pants",
    "cargo", "shorts", "t-shirt", "tee ", "polo ", "shirt", "coat", "vest", "sweatpants", "overcoat", "raincoat", "trench", "tracksuit", "track jacket", "track top",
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
    "оригинал", "ориг", "100% оригинал", "строго оригинал", "любые проверки",
    "легит", "legit", "certilogo", "clg", "чек", "с биркой", "новые с биркой",
    "артикул", "родной патч", "куплен в цум", "куплен за границей", "аутентик",
)
STRONG_AUTH_WORDS = (
    "certilogo", "сертилого", "legit check", "legitcheck", "легит чек", "проверка на легит",
    "чек из магазина", "есть чек", "с чеком", "чек имеется", "куплен в цум", "куплена в цум",
    "куплен в длт", "куплен в бутике", "куплен в официальном", "официальный магазин бренда",
    "nfc", "qr-код на бирке", "qr код на бирке", "кассовый чек", "электронный чек",
)

BARGAIN_WORDS = (
    "срочно", "разгружаю гардероб", "разбор гардероба", "не подошел размер",
    "не подошёл размер", "подарили", "лежит без дела", "цена снижена",
    "отдаю дешево", "отдаю дёшево", "разумный торг", "быстрым торг", "переезд",
    "уступлю", "торг уместен",
)

# v3.5: признаки «незнающего» продавца / срочного слива (вещи родственников, разбор шкафа, сленг)
UNKNOWING_SELLER_WORDS = (
    "вещи сына", "вещи мужа", "вещи дочери", "вещи брата", "вещи папы", "вещи отца", "от сына", "от мужа",
    "сыну мала", "сыну мал", "сыну малы", "сын вырос", "сын не носит", "муж не носит", "мужу мала", "мужу мал",
    "дочке мала", "дочь не носит", "разбираю шкаф", "разбор шкафа", "чищу шкаф", "освобождаю шкаф",
    "разбираю гардероб", "освобождаю место", "фирму не знаю", "какая фирма не знаю", "бренд не знаю",
    "не знаю фирму", "не разбираюсь", "забирайте", "срочная продажа", "срочно продаю", "отдам за",
    "отдаю за копейки", "за символическую", "лежала в шкафу", "лежит в шкафу", "достала из шкафа",
    "после сына", "после мужа",
)

SOFT_FAKE_MARKERS = (
    "lux", "люкс", "premium", "премиум", "vip", "турция", "турецк", "производство турция",
    "китай качество", "хорошее качество", "отличное качество", "качество отличное",
    "новые без коробки", "без бирок новые", "в наличии", "доставка по всей россии",
)

PRIVATE_WARDROBE_MARKERS = (
    "личного гардероба", "личные вещи", "своего гардероба", "носил сам", "носила сама",
    "не подошел", "не подошла", "не подошли", "разбор гардероба", "разгружаю гардероб",
    "свой размер", "мне мал", "мне велик", "стал мал", "стала мала", "подарили",
    "покупал себе", "покупала себе", "брал себе", "носил аккуратно",
)
SHOP_TEXT_MARKERS = (
    "наш магазин", "нашем магазине", "интернет-магазин", "интернет магазин", "магазин одежды",
    "шоурум", "showroom", "бутик", "в наличии все", "оптов", "аутлет", "outlet",
    "поступление", "новая коллекция в наличии", "работаем с", "гарантия качества",
    "подписывайтесь", "наш профиль", "наш ассортимент", "заходите в профиль",
)
SHOP_NAME_MARKERS = (
    "shop", "store", "магазин", "бутик", "outlet", "аутлет", "showroom", "шоурум",
    "ооо", "ип ", "brand", "бренд", "stock", "сток", "оптом", "market", "маркет",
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


# ---------------------------------------------------------------------------
# Поиск ключевых слов по границам слов (кешированные регулярки)
# ---------------------------------------------------------------------------
def _kw_regex_src(kw: str) -> str:
    raw = kw.lower().replace("ё", "е")
    full_word = raw.endswith(" ")
    k = raw.strip()
    if not k:
        return ""
    # Короткие латинские слова (track, coat, vest, tee, polo, tabi) — только целым словом
    if re.fullmatch(r"[a-z0-9\-' ]+", k) and len(k) <= 5:
        full_word = True
    src = _B + re.escape(k).replace(r"\ ", r"\s+")
    if full_word:
        src += _E
    return src


@lru_cache(maxsize=64)
def _compile_kw_tuple(kws: tuple) -> re.Pattern | None:
    parts = [p for p in (_kw_regex_src(k) for k in kws) if p]
    if not parts:
        return None
    return re.compile("|".join(f"(?:{p})" for p in parts))


def kw_in(text: str, keywords) -> bool:
    """True, если хоть одно ключевое слово/основа встречается в тексте (с учётом границ слов)."""
    rx = _compile_kw_tuple(tuple(keywords))
    return bool(rx and rx.search(_norm(text)))


def kw_find(text: str, keywords) -> str:
    rx = _compile_kw_tuple(tuple(keywords))
    if not rx:
        return ""
    m = rx.search(_norm(text))
    return m.group(0).strip() if m else ""


def exclude_hit(text_norm: str, kw: str) -> bool:
    """
    Стоп-слово пользователя. Короткие (≤ 4 букв) — только целым словом («паль» ≠ «пальто»,
    «люкс» ≠ «люксембург»), длинные — как основа слова («реплик» ловит «реплика/реплики»).
    """
    k = kw.strip().lower().replace("ё", "е")
    if not k:
        return False
    src = _B + re.escape(k).replace(r"\ ", r"\s+")
    if len(k) <= 4:
        src += _E
    return bool(re.search(src, text_norm))


# Предкомпилированный список алиасов брендов по убыванию длины (для скорости и точности)
_SORTED_BRAND_PATTERNS = [
    (
        re.compile(_B + re.escape(alias.strip().lower().replace("ё", "е")) + _E),
        canonical,
    )
    for alias, canonical in sorted(BRAND_ALIASES.items(), key=lambda kv: -len(kv[0]))
    if alias.strip()
]

# Диффузные/отдельные линии имеют приоритет над «родительским» брендом в том же заголовке
_PRIORITY_BRAND_RULES = (
    (re.compile(_B + r"(?:mm6|мм6)" + _E), "MM6 Maison Margiela"),
    (re.compile(_B + r"(?:drkshdw|dark\s*shadow|дркшдв|дарк\s*шэдоу)" + _E), "Rick Owens DRKSHDW"),
    (re.compile(_B + r"(?:rrl|double\s+rl)" + _E), "RRL"),
    (re.compile(_B + r"junya\s+watanabe" + _E), "Junya Watanabe"),
    (re.compile(_B + r"homme\s+pliss[eé]" + _E), "Homme Plisse Issey Miyake"),
    (re.compile(_B + r"(?:y-3|y3\s+yohji|adidas\s+y-3)" + _E), "Y-3"),
    (re.compile(_B + r"nike\s+acg" + _E), "Nike ACG"),
    (re.compile(_B + r"carhartt\s+wip" + _E), "Carhartt WIP"),
    (re.compile(_B + r"fear\s+of\s+god\s+essentials" + _E), "Fear of God Essentials"),
)


_SLANG_RES = tuple((re.compile(rx), brand, label) for rx, brand, label in SLANG_BRAND_HINTS)


def detect_slang(text: str) -> list[tuple[str, str]]:
    """Сленг/ошибки незнающих продавцов → [(бренд, метка)], напр. «кофта с очками» → CP Company."""
    t = " " + _norm(text) + " "
    out: list[tuple[str, str]] = []
    for rx, brand, label in _SLANG_RES:
        if rx.search(t) and (brand, label) not in out:
            out.append((brand, label))
    return out


def detect_brand(text: str) -> str:
    t = " " + _norm(text) + " "
    for pat, canonical in _PRIORITY_BRAND_RULES:
        if canonical in BRAND_EST_RESALE or canonical in set(BRAND_ALIASES.values()):
            if pat.search(t):
                return canonical
    for pat, canonical in _SORTED_BRAND_PATTERNS:
        if pat.search(t):
            return canonical
    # v3.5: сленг незнающих продавцов («кофта с очками», «толстовка с акулой», «стоник»)
    slang = detect_slang(t)
    if slang:
        return slang[0][0]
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
    t_title = _norm(title)
    t_full = " " + _norm(f"{title} {params} {description}") + " "

    if kw_in(t_title, FOOTWEAR_KEYWORDS):
        return "footwear"
    if kw_in(t_title, CLOTHING_KEYWORDS):
        return "clothing"
    if kw_in(t_title, OTHER_ACCESSORY_KEYWORDS):
        return "other"

    p_norm = _norm(params)
    if re.search(r"\b(xxs|xs|s|m|l|xl|xxl|2xl|3xl|44\s*\(xs\)|46\s*\(s\)|48\s*\(m\)|50\s*\(l\)|52\s*\(xl\)|54\s*\(xxl\))\b", p_norm):
        return "clothing"
    if re.search(r"\b(3[6-9]|4[0-6])(?:[.,]5)?\s*(?:eur|eu|ru|размер)?\b", p_norm) and not re.search(r"\([smlxl]+\)", p_norm):
        if any(w in t_full for w in ("стельк", "подошв", "пару", "пара ", "us ", "uk ", "cm", "см", "коробк")):
            return "footwear"

    if kw_in(t_full, FOOTWEAR_KEYWORDS):
        return "footwear"
    if kw_in(t_full, CLOTHING_KEYWORDS):
        return "clothing"
    if kw_in(t_full, OTHER_ACCESSORY_KEYWORDS):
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


# ---------------------------------------------------------------------------
# Авто-оценка состояния
# ---------------------------------------------------------------------------
_SCORE10_RE = re.compile(r"(?<![\d.,])(10|[1-9](?:[.,]5)?)\s*/\s*10(?![\d])")
_NEW_MARKERS_RE = re.compile(
    _B + r"(?:нов(?:ое|ый|ая|ые)\s+с\s+(?:бирк\w*|этикетк\w*|ярлык\w*)|с\s+магазинными\s+бирками|бирки\s+на\s+месте|"
    r"nwt|bnwt|deadstock|ds|абсолютно\s+нов\w*|ни\s+разу\s+не\s+(?:надевал\w*|носил\w*)|"
    r"не\s+носил\w*|не\s+надевал\w*|новые\s+в\s+коробке|новая\s+в\s+упаковке|новый\s+в\s+упаковке|с\s+бирками)" + _E
)
_LIKE_NEW_MARKERS = (
    "состояние нового", "состояние новой", "как новая", "как новый", "как новые", "как новое",
    "в идеале", "в идеальном состоянии", "идеальное состояние", "состояние идеал",
    "1 выход", "один выход", "пару выходов", "пару раз надел", "надевал пару раз",
    "надела пару раз", "без следов носки", "следов носки нет", "одевал пару раз",
)
_EXC_MARKERS = (
    "отличное", "в отличном состоянии", "отличном состоянии", "бережная носка", "аккуратная носка",
    "новое", "новый", "новая", "новые",
)


_WORN_RE = re.compile(
    _B + r"(?:носил\w*|носила|носили|ношен\w*|поношен\w*|б\s*/\s*у|бу(?![а-я])|б\.у\.?|"
    r"состояние\s+хорошее|хорошее\s+состояние|следы\s+носки|следы\s+эксплуатац\w*|"
    r"в\s+носке|была\s+в\s+носке|был\s+в\s+носке|были\s+в\s+носке)" + _E
)
_NOT_WORN_RE = re.compile(
    r"(?:не|ни\s+разу\s+не|ни\s+разу|ниразу|ни\s+дня\s+не|почти\s+не|без|нет)\s+"
    r"(?:носил\w*|носила|носили|ношен\w*|надевал\w*|одевал\w*|следов\s+носки|следы\s+носки|в\s+носке)"
)
_TAG_OR_BOX_RE = re.compile(_B + r"(?:бирк\w*|этикетк\w*|ярлык\w*|коробк\w*|в\s+упаковке|упаковк\w*|nwt|bnwt|deadstock|чек\w*)")
USED_CLAIMED_NEW = {
    "score_10": 7.0,
    "label": "Б/у: заявлено «новое», но есть признаки носки (7/10)",
    "short": "🟡 Б/у 7/10",
    "mult": 0.9,
    "prep_cost": 250,
}


def _cross_check_new(info: dict, t_all: str, price: int | None) -> dict:
    """
    v3.5: продавцы часто ставят «Новое» в параметрах на поношенные вещи. Если в тексте есть «носил / б/у /
    следы носки / состояние хорошее» или цена < 600 ₽ без упоминания бирки/коробки — понижаем 10/10 → 7/10.
    """
    if info.get("grade") != "new_tag":
        return info
    cleaned = _NOT_WORN_RE.sub(" ", t_all)
    reason = ""
    m = _WORN_RE.search(cleaned)
    if m:
        reason = f"в тексте «{m.group(0).strip()}»"
    elif price and 0 < price < 600 and not _TAG_OR_BOX_RE.search(t_all):
        reason = f"цена {price} ₽ без бирки/коробки"
    if not reason:
        return info
    out = dict(USED_CLAIMED_NEW)
    out["grade"] = "good"
    out["downgraded"] = f"Заявлено «новое», но {reason} — считаем б/у 7/10"
    return out


def assess_condition(
    title: str,
    description: str = "",
    params: str = "",
    nuances: list[str] | None = None,
    price: int | None = None,
) -> dict:
    info = _assess_condition_raw(title, description, params, nuances)
    t_all = _norm(f"{title} {params} {strip_boilerplate(description)}")
    return _cross_check_new(info, t_all, price)


def _assess_condition_raw(
    title: str,
    description: str = "",
    params: str = "",
    nuances: list[str] | None = None,
) -> dict:
    """
    Автоматически определяет состояние вещи по параметрам площадки, тексту объявления и найденным нюансам.
    Возвращает словарь с грейдом, оценкой из 10, коэффициентом рыночной цены и резервом на уход/ремонт.
    """
    description = strip_boilerplate(description)
    if nuances is None:
        nuances = detect_nuances(title, description)

    t_all = _norm(f"{title} {params} {description}")
    t_all = re.sub(r"(?:не|далеко\s+не|уже\s+не)\s+нов\w*", " ", t_all)
    p_norm = _norm(params)

    has_severe = any(n in SEVERE_NUANCES for n in nuances)
    nuance_cnt = len(nuances)

    num_score: float | None = None
    m = _SCORE10_RE.search(t_all)
    if m:
        try:
            num_score = float(m.group(1).replace(",", "."))
        except ValueError:
            num_score = None

    # Расчёт примерного резерва на подготовку вещи к перепродаже (стирка / химчистка / ателье)
    extra_prep = 0
    if any(n in ("сломана молния", "проблема с молнией", "дырка", "без патча", "надрыв", "прожёг", "отклеилась подошва") for n in nuances):
        extra_prep = 1200
    elif any(n in ("нужна химчистка", "пятно") for n in nuances):
        extra_prep = 900
    elif nuance_cnt > 0:
        extra_prep = 300

    def _grade(g: str, prep: int | None = None) -> dict:
        info = dict(CONDITION_GRADES[g])
        info["grade"] = g
        if prep is not None:
            info["prep_cost"] = prep
        return info

    # 1) Серьёзные дефекты, >= 2 нюансов или явная оценка ≤ 6/10 — всегда 'fair'
    if (
        has_severe
        or nuance_cnt >= 2
        or "удовлетворительн" in p_norm
        or (num_score is not None and num_score <= 6.0)
        or any(w in t_all for w in ("под химчистку", "требует ремонта", "под ремонт"))
    ):
        return _grade("fair", max(CONDITION_GRADES["fair"]["prep_cost"], extra_prep))

    # 2) 1 мелкий косметический нюанс (катышки, потёртости, зацепка) — максимум 'good'
    if nuance_cnt == 1:
        return _grade("good", max(CONDITION_GRADES["good"]["prep_cost"], extra_prep))

    # 3) «Новое с биркой» (10/10)
    if "новое с биркой" in p_norm or _NEW_MARKERS_RE.search(t_all):
        return _grade("new_tag")

    # 4) «Как новое / Идеал» (9/10)
    if (num_score is not None and num_score >= 9.0) or any(mk in t_all for mk in _LIKE_NEW_MARKERS):
        return _grade("like_new")

    # 5) «Отличное» (8/10)
    if (num_score is not None and num_score >= 8.0) or "отличное" in p_norm or kw_in(t_all, _EXC_MARKERS):
        return _grade("excellent")

    # 6) По умолчанию для обычных б/у объявлений без дефектов — «Хорошее б/у» (6.5/10)
    return _grade("good", 0)


# ---------------------------------------------------------------------------
# Экономика: тип вещи, линейка, материал, площадка покупки, аукцион
# ---------------------------------------------------------------------------
def _item_subtype_multiplier(title: str, category: str) -> float:
    """Корректирует базовый чек бренда под конкретный вид вещи (пуховик != футболка!)."""
    t = " " + _norm(title) + " "
    if kw_in(t, ("пуховик", "пухович", "парка", "парку", "пальто", "полупальто", "дубленк", "шуба", "косух", "puffer", "parka", "gore-tex", "мембран", "overcoat")):
        return 1.35
    if kw_in(t, ("куртк", "курточк", "ветровк", "бомбер", "анорак", "плащ", "тренч", "пиджак", "блейзер", "овершот", "жилет", "jacket", "bomber", "overshirt", "coat ", "vest ")):
        return 1.15
    if category == "footwear" or kw_in(t, ("ботинк", "кроссовк", "кеды", "туфл", "лофер", "сапог", "челси", "дерби", "ozweego", "ramones", "geobasket", "tabi", "triple s")):
        if kw_in(t, ("сланц", "шлепанц", "тапочк", "сандал", "слайд", "slides")):
            return 0.55
        return 1.00
    if kw_in(t, ("худи", "зип-худи", "зипк", "толстовк", "свитшот", "свитер", "джемпер", "кардиган", "флиск", "джинс", "карго", "брюк", "спортивный костюм", "костюм", "hoodie", "sweater", "knit ", "jeans", "cargo", "pants", "trousers")):
        return 0.88
    if kw_in(t, ("рубашк", "сорочк", "лонгслив", "поло ", "водолазк", "олимпийк", "shirt ", "polo ")):
        return 0.66
    if kw_in(t, ("футболк", "тишк", "майк", "шорт", "t-shirt", "tee ", "shorts")):
        return 0.50
    return 0.90


@lru_cache(maxsize=1)
def _compiled_line_rules():
    return tuple((re.compile(rx), brands, mult, label) for rx, brands, mult, label in LINE_RULES)


@lru_cache(maxsize=1)
def _compiled_material_rules():
    return tuple((re.compile(rx), mult, label) for rx, mult, label in MATERIAL_RULES)


def value_adjustments(brand: str, title: str, description: str = "", category: str = "") -> tuple[float, list[str]]:
    """
    Множитель рыночной цены за линейку (Shadow Project, LVC, Made in USA, CDG Play, Armani Exchange…)
    и материал (кашемир, кожа, овчина, Gore-Tex…). Возвращает (множитель, метки).
    """
    t_title = " " + _norm(title) + " "
    t_full = " " + _norm(f"{title} {strip_boilerplate(description)}") + " "
    mult = 1.0
    tags: list[str] = []

    # Линейка: только по заголовку (в описании продавцы перечисляют что угодно), первое совпадение
    for rx, brands, m, label in _compiled_line_rules():
        if brands and brand not in brands:
            continue
        if rx.search(t_title):
            mult *= m
            tags.append(label)
            break

    # Материал: по заголовку + описанию (состав часто только в описании). Одна лучшая/худшая метка.
    best_up: tuple[float, str] | None = None
    worst_down: tuple[float, str] | None = None
    for rx, m, label in _compiled_material_rules():
        src = t_title if label.startswith("лён") else t_full
        if rx.search(src):
            if m >= 1.0 and (best_up is None or m > best_up[0]):
                best_up = (m, label)
            elif m < 1.0 and (worst_down is None or m < worst_down[0]):
                worst_down = (m, label)
    if worst_down:
        mult *= worst_down[0]
        tags.append(worst_down[1])
    elif best_up:
        m_up = best_up[0]
        # Кожа/замша для обуви — норма, не надбавка
        if category == "footwear" and best_up[1].startswith("натуральная кожа"):
            m_up = 1.0
        if m_up > 1.0:
            mult *= m_up
            tags.append(best_up[1])

    mult = max(0.35, min(3.2, mult))
    return round(mult, 3), tags


def _is_golden_size(size_str: str, category: str) -> int:
    """Возвращает: +1 ходовой размер, -1 крайний неликвидный размер, 0 неизвестно/средний."""
    if not size_str:
        return 0
    s = size_str.upper().strip()
    if category == "footwear":
        m = re.search(r"(\d{2}(?:[.,]5)?)", s)
        if m:
            val = float(m.group(1).replace(",", "."))
            # v3.5: ходовые 38–43 EU (+ мужской 44), узкие — до 35.5 и от 46
            if 38.0 <= val <= 44.0:
                return 1
            if val <= 35.5 or val >= 46.0:
                return -1
        return 0

    if any(tok in s for tok in ("(M)", "(L)", "(XL)")) or s in ("M", "L", "XL", "48", "50", "52"):
        return 1
    if any(tok in s for tok in ("(XXS)", "(XS)", "(3XL)", "(4XL)")) or s in ("XXS", "XS", "3XL", "4XL", "XXXL", "40", "56", "58", "60"):
        return -1
    return 0


def source_ship_cost(source: str, cfg: dict | None = None) -> int:
    src = (source or "avito").lower()
    if cfg:
        key = f"ship_cost_{src}"
        if key in cfg and cfg[key] is not None:
            try:
                return max(0, int(cfg[key]))
            except (TypeError, ValueError):
                pass
    return int((SOURCES.get(src) or {}).get("ship_cost", 0))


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
    description: str = "",
    source: str = "avito",
    deal_type: str = "fixed",
    bids: int = 0,
    ship_cost: int | None = None,
    season: dict | None = None,
    pvz_cost: int | None = None,
    packaging_cost: int | None = None,
) -> dict:
    """
    Точный расчёт рыночной цены с учётом типа вещи, линейки, материала и состояния,
    чистой маржи на руки (после комиссии, пересылки с площадки покупки и расходов на подготовку),
    ожидаемого выкупа на аукционе и прогноза времени продажи на Avito (в днях).
    """
    base_brand_price = BRAND_EST_RESALE.get(brand or "")
    subtype_mult = _item_subtype_multiplier(title, category)
    cond_mult = float(condition.get("mult", 1.0))
    value_mult, value_tags = value_adjustments(brand or "", title, description, category)

    market_est: int | None = None
    mass_ceiling_note = ""
    if base_brand_price:
        raw_est = base_brand_price * subtype_mult * cond_mult * value_mult
        market_est = max(1000, int(round(raw_est / 100.0) * 100))
        # v3.5: массовые бюджетные линейки упираются в «потолок», сколько бы ни стоил бренд
        for label, cap, note in MASS_LINE_CEILINGS:
            if label in value_tags:
                cap_eff = int(cap * (1.25 if condition.get("grade") == "new_tag" else 1.0))
                if market_est > cap_eff:
                    market_est = max(1000, int(round(cap_eff / 100.0) * 100))
                mass_ceiling_note = note
                break

    target = user_target_price if (user_target_price and user_target_price > 0) else market_est
    is_auto_target = not (user_target_price and user_target_price > 0) and (target is not None)

    prep_cost = int(user_prep_cost) if user_prep_cost is not None else int(condition.get("prep_cost", 0))
    ship = int(ship_cost) if ship_cost is not None else source_ship_cost(source)
    # v3.5: полная экономика — входящая доставка до ПВЗ (если у площадки нет своей пересылки) + упаковка
    pvz = max(0, int(pvz_cost if pvz_cost is not None else DEFAULT_PVZ_COST))
    packaging = max(0, int(packaging_cost if packaging_cost is not None else DEFAULT_PACKAGING_COST))
    inbound = ship if ship > 0 else pvz

    # Аукцион: текущая ставка — не финальная цена. Оцениваем реалистичный выкуп.
    is_auction = (deal_type or "fixed") == "auction"
    expected_buy = buy_price
    auction_note = ""
    if is_auction and buy_price and buy_price > 0:
        if market_est:
            floor = int(market_est * (0.62 if bids >= 5 else 0.5 if bids >= 1 else 0.42))
            expected_buy = max(buy_price, floor)
        else:
            expected_buy = int(buy_price * (1.6 if bids >= 3 else 1.3))
        expected_buy = int(round(expected_buy / 50.0) * 50) or buy_price
        auction_note = f"аукцион: ставка {buy_price} ₽ → ожидаемый выкуп ~{expected_buy} ₽"

    commission_rub = 0
    net_payout = None
    est_profit = None
    est_roi = None
    total_invested = None

    if target and target > 0:
        commission_rub = round(target * (commission_pct / 100.0))
        net_payout = target - commission_rub
        if expected_buy and expected_buy > 0:
            total_invested = expected_buy + prep_cost + inbound + packaging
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

    # Грайл-линейки продаются быстрее, диффузные — дольше
    if value_mult >= 1.4:
        d_min *= 0.85
        d_max *= 0.85
    elif value_mult <= 0.6:
        d_min *= 1.2
        d_max *= 1.25

    sz_rank = _is_golden_size(size, category)
    if sz_rank > 0:
        d_min *= 0.85
        d_max *= 0.85
    elif sz_rank < 0:
        d_min *= 1.35
        d_max *= 1.40

    grade = condition.get("grade", "good")
    if grade in ("new_tag", "like_new"):
        d_min *= 0.88
        d_max *= 0.88
    elif grade == "fair":
        d_min *= 1.45
        d_max *= 1.50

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

    if check_price >= 28000:
        d_min *= 1.30
        d_max *= 1.35
    elif 0 < check_price <= 6500:
        d_min *= 0.90
        d_max *= 0.90

    if has_delivery:
        d_min *= 0.92
        d_max *= 0.92

    # v3.5: сезонность — 🔥 ×1.25 к скорости, 📈 ×1.1, ❄️ +45–60 дней
    season = season or {}
    if season:
        d_min, d_max = season_mod.adjust_sell_days(d_min, d_max, season)
        if season.get("status") == "off":
            liq_reason = "несезон · долгая продажа"
        elif season.get("status") == "in" and liq_tier != "low":
            liq_reason = f"{liq_reason} · пик сезона"

    sell_min = max(1, int(round(d_min)))
    sell_max = max(sell_min + 2, int(round(d_max)))
    prefix = "⚡ " if sell_max <= 7 else ("❄️ " if season.get("status") == "off" else "⏱ ")
    sell_label = f"{prefix}~{sell_min}–{sell_max} дн."

    return {
        "market_est": market_est,
        "calc_target": target,
        "estimated_target": is_auto_target,
        "prep_cost": prep_cost,
        "ship_cost": ship,
        "pvz_cost": pvz if ship <= 0 else 0,
        "inbound_cost": inbound,
        "packaging_cost": packaging,
        "mass_ceiling_note": mass_ceiling_note,
        "season_status": season.get("status") or "all",
        "season_tag": season.get("tag") or "",
        "season_note": season.get("note") or "",
        "season_freeze": bool(season.get("freeze")),
        "commission_rub": commission_rub,
        "net_payout": net_payout,
        "expected_buy": expected_buy,
        "total_invested": total_invested,
        "is_auction": is_auction,
        "auction_note": auction_note,
        "value_mult": value_mult,
        "value_tags": value_tags,
        "est_profit": est_profit,
        "est_roi": est_roi,
        "sell_days_min": sell_min,
        "sell_days_max": sell_max,
        "sell_time_label": sell_label,
        "liquidity_tier": liq_tier,
        "liquidity_note": liq_reason,
    }


# ---------------------------------------------------------------------------
# Продавец, клоны, риск подделки
# ---------------------------------------------------------------------------
def detect_seller_type(text: str, seller: str = "") -> str:
    """'shop' — магазин/перекуп с ассортиментом, 'private' — личный гардероб, '' — неизвестно."""
    t = _norm(text)
    s = " " + _norm(seller) + " "
    if any(m in s for m in SHOP_NAME_MARKERS) or any(m in t for m in SHOP_TEXT_MARKERS):
        return "shop"
    if any(m in t for m in PRIVATE_WARDROBE_MARKERS):
        return "private"
    return ""


def normalize_title_for_clone(title: str) -> str:
    t = _norm(title)
    t = re.sub(r"(?:размер|size|р-р|eur|eu|us|uk)\s*[:\-]?\s*\S+", " ", t)
    t = re.sub(r"\b(?:xxs|xs|s|m|l|xl|xxl|2xl|3xl|4xl)\b", " ", t)
    t = re.sub(r"\d+(?:[.,]\d+)?", " ", t)
    t = re.sub(r"[^a-zа-я ]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:70]


def _parse_rating(raw) -> float | None:
    if raw is None:
        return None
    m = re.search(r"(\d(?:[.,]\d)?)", str(raw))
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", "."))
    except ValueError:
        return None
    return v if 0 < v <= 5 else None


def assess_authenticity(listing: dict, econ: dict | None = None, brand: str = "", cond_grade: str = "") -> dict:
    """
    Оценка риска подделки 0..100: цена «слишком хороша» для бренда, магазинные маркеры, клоны,
    размерные ряды vs доказательства оригинала (чек, Certilogo, личный гардероб, рейтинг продавца).
    """
    title = listing.get("title") or ""
    desc = strip_boilerplate(listing.get("description") or "")
    text = _strip_safe_negations(_norm(f"{title} {desc}"))
    price = listing.get("price") or 0
    risk = 0
    flags: list[str] = []
    econ = econ or {}
    market_est = econ.get("market_est")
    brand = brand or listing.get("brand") or ""
    high_fake = brand in HIGH_FAKE_RISK_BRANDS

    if high_fake:
        risk += 8
    if market_est and price:
        ratio = price / market_est
        if high_fake and ratio < 0.18:
            risk += 45
            flags.append(f"цена в {int(1 / max(ratio, 0.01))}× ниже рынка")
        elif high_fake and ratio < 0.28:
            risk += 25
            flags.append("подозрительно дёшево для оригинала")
        elif ratio < 0.15:
            risk += 18
            flags.append("цена сильно ниже рынка")
        if high_fake and cond_grade in ("new_tag", "like_new") and ratio < 0.33:
            risk += 12
            flags.append("«новая» вещь за бесценок")

    soft = [m for m in SOFT_FAKE_MARKERS if re.search(_B + re.escape(m), text)]
    if soft:
        risk += min(24, 8 * len(soft))
        flags.append(f"маркеры перекупа ({soft[0]})")

    if is_size_run(f"{title} {desc}"):
        risk += 30
        flags.append("размерный ряд в наличии (продавец пали)")
    if re.search(r"качеств\w*\s+(?:люкс|lux|премиум|premium|ааа|aaa|топ)", text):
        risk += 12
        flags.append("«качество люкс/премиум»")

    seller_type = listing.get("seller_type") or detect_seller_type(f"{title} {desc}", listing.get("seller") or "")
    if seller_type == "shop":
        risk += 15
        flags.append("магазин / перекуп")
    clones = int(listing.get("clone_count") or 1)
    if clones >= 2:
        risk += min(30, 12 * (clones - 1))
        flags.append(f"{clones} одинаковых лота у продавца")
    lots = int(listing.get("seller_brand_lots") or 1)
    if lots >= 4:
        risk += 18
        flags.append(f"{lots} лотов {brand} у одного продавца")

    strong = [w for w in STRONG_AUTH_WORDS if w in text]
    if strong:
        risk -= 18
    if seller_type == "private":
        risk -= 10
    rating = _parse_rating(listing.get("seller_rating"))
    if rating is not None and rating >= 4.8:
        risk -= 5
    elif rating is not None and rating < 4.0:
        risk += 8
        flags.append(f"низкий рейтинг продавца ({rating})")

    # --- v3.5: anti-fake 2.0 ---
    red: list[str] = []
    stop = replica_hit(text)
    if stop:
        red.append(f"стоп-фраза перекупа ({stop})")
        risk += 40
    months = seller_account_months(listing.get("seller_since"))
    reviews = _to_int_or_none(listing.get("seller_reviews"))
    ratio = (price / market_est) if (market_est and price) else None
    if high_fake and months is not None and months < 2 and (reviews or 0) == 0 and ratio is not None and ratio < 0.45:
        red.append("новый аккаунт без отзывов + дешёвый хайп-бренд")
        risk += 30
    retail_est = int(market_est * 1.25) if (market_est and cond_grade == "new_tag") else None
    if high_fake and retail_est and price and price < retail_est * 0.15:
        red.append(f"«новое с биркой» дешевле 15% ритейла (~{retail_est} ₽)")
        risk += 25
    catalog = _to_int_or_none(listing.get("catalog_photo"))
    if catalog == 1:
        flags.append("фото из каталога (белый студийный фон)")
        risk += 18 if high_fake else 8
        if high_fake:
            red.append("каталожное фото Poizon/1688 на хайп-бренде")

    risk = max(0, min(100, risk))
    level = "high" if risk >= 55 else ("medium" if risk >= 28 else "low")
    for r in red:
        if r not in flags:
            flags.insert(0, r)
    return {
        "risk": risk, "level": level, "flags": flags, "seller_type": seller_type, "strong_proof": bool(strong),
        "red_flags": red, "account_months": months, "reviews": reviews, "catalog_photo": catalog,
        "rating": rating,
    }


def _to_int_or_none(v) -> int | None:
    if v is None or v == "":
        return None
    try:
        iv = int(v)
    except (TypeError, ValueError):
        return None
    return None if iv < 0 else iv


def seller_account_months(since: str | None, now: datetime | None = None) -> int | None:
    """«2024-03» (или «2024-03-15») → сколько полных месяцев аккаунту. None — неизвестно."""
    if not since:
        return None
    m = re.match(r"(\d{4})-(\d{1,2})", str(since))
    if not m:
        return None
    now = now or datetime.now()
    y, mo = int(m.group(1)), int(m.group(2))
    return max(0, (now.year - y) * 12 + (now.month - mo))


def legit_light(listing: dict, auth: dict, brand: str, category: str) -> dict:
    """
    Светофор легитности:
      🔴 red    — стоп-фразы, новый аккаунт + дешёвый хайп, «новое» за <15% ритейла, каталожное фото, риск ≥ 55;
      🟡 yellow — хайп-бренд от обычного продавца / средний риск → подсказка, какую бирку запросить;
      🟢 green  — домашние фото / личный гардероб + один размер + «старый» аккаунт с отзывами, низкий риск.
    """
    high_fake = brand in HIGH_FAKE_RISK_BRANDS
    hint = ""
    if high_fake or category == "footwear":
        hint = AUTH_TAG_HINTS.get(brand) or (SNEAKER_AUTH_HINT if category == "footwear" else "")
    reasons: list[str] = []
    if auth.get("red_flags") or auth.get("level") == "high":
        reasons = list(auth.get("red_flags") or []) or list(auth.get("flags") or [])[:2]
        return {"light": "red", "label": "🔴 Высокий риск подделки", "reasons": reasons[:3], "tag_hint": hint}

    months = auth.get("account_months")
    reviews = auth.get("reviews")
    rating = auth.get("rating")
    home_photo = auth.get("catalog_photo") == 0
    private = auth.get("seller_type") == "private"
    old_account = (months is not None and months >= 12) or (reviews is not None and reviews >= 5) or (
        rating is not None and rating >= 4.8 and (reviews is None or reviews >= 3))
    green_evidence = (home_photo or private) and old_account
    if home_photo:
        reasons.append("домашние фото")
    if private:
        reasons.append("личный гардероб")
    if months is not None and months >= 12:
        reasons.append(f"аккаунту {months // 12} г.+" if months >= 24 else "аккаунту больше года")
    if reviews:
        reasons.append(f"{reviews} отзывов")

    if auth.get("level") == "low" and (auth.get("strong_proof") or green_evidence or (not high_fake and auth.get("seller_type") != "shop")):
        if auth.get("strong_proof"):
            reasons.insert(0, "есть чек / Certilogo")
        return {"light": "green", "label": "🟢 Высокий шанс легита", "reasons": reasons[:3] or ["низкий риск"], "tag_hint": hint if high_fake and not auth.get("strong_proof") else ""}
    reasons = list(auth.get("flags") or [])[:2] or (["хайп-бренд — часто подделывают"] if high_fake else ["проверьте детали"])
    return {"light": "yellow", "label": "🟡 Проверьте оригинальность", "reasons": reasons, "tag_hint": hint}


def compute_fat(listing: dict, econ: dict, cond: dict, auth: dict, cfg: dict | None = None) -> dict:
    """
    «🔥 Весь жир»: сделка попадает в топ, если даёт крупную чистую маржу и ROI, бренд известен,
    состояние без серьёзных нюансов, риск подделки низкий/средний, а вещь продаётся не дольше ~3 недель.
    """
    cfg = cfg or {}
    min_profit = int(cfg.get("fat_min_profit") or 4000)
    min_roi = int(cfg.get("fat_min_roi") or 40)
    profit = econ.get("est_profit")
    roi = econ.get("est_roi")
    brand = listing.get("brand") or ""
    reasons: list[str] = []

    if profit is None or roi is None or not brand:
        return {"is_fat": False, "fat_score": 0, "fat_reasons": []}

    liq_bonus = {"fast": 15, "medium": 9, "niche": 5}.get(econ.get("liquidity_tier") or "", 0)
    cond_bonus = {"new_tag": 10, "like_new": 8, "excellent": 5, "good": 1, "fair": -12}.get(cond.get("grade") or "", 0)
    auth_bonus = {"low": 6, "medium": -6, "high": -40}.get(auth.get("level") or "low", 0)
    src_bonus = int((SOURCES.get(listing.get("source") or "") or {}).get("arb_bonus", 0))
    drop_bonus = 5 if listing.get("price_drop") else 0
    # v3.5: сезон — в пик сделка «жирнее», заморозка денег — минус
    season_bonus = {"in": 6, "pre": 3}.get(econ.get("season_status") or "", 0)
    if econ.get("season_freeze"):
        season_bonus = -12
    drop_bonus += season_bonus

    score = 0.0
    score += min(45.0, max(-20.0, profit / max(min_profit, 1) * 22.0))
    score += min(25.0, max(-10.0, roi / 4.0))
    score += liq_bonus + cond_bonus + auth_bonus + src_bonus + drop_bonus
    if econ.get("value_mult", 1.0) >= 1.4:
        score += 6
    fat_score = int(max(0, min(100, round(score))))

    is_fat = (
        profit >= min_profit
        and roi >= min_roi
        and cond.get("grade") != "fair"
        and auth.get("level") != "high"
        and not auth.get("red_flags")
        and not econ.get("season_freeze")
        # Для часто подделываемых брендов «жир» только при низком риске или явных доказательствах оригинала
        and not (
            (listing.get("brand") or "") in HIGH_FAKE_RISK_BRANDS
            and auth.get("level") == "medium"
            and not auth.get("strong_proof")
        )
        and (econ.get("sell_days_max") or 99) <= 24
        and (listing.get("price") or 0) >= 500
    )
    if is_fat:
        reasons.append(f"+{profit} ₽ чистыми · ROI {roi}%")
        if econ.get("value_tags"):
            reasons.append(", ".join(econ["value_tags"][:2]))
        if src_bonus:
            reasons.append(f"арбитраж {SOURCES[listing['source']]['label']} → Avito")
        if econ.get("is_auction"):
            reasons.append("аукцион — ставьте до ожидаемого выкупа")
        if econ.get("season_status") == "in":
            reasons.append("пик сезона")
    # Инвариант: жирная сделка <=> fat_score >= 50 (удобно фильтровать в SQL)
    fat_score = max(50, fat_score) if is_fat else min(fat_score, 49)
    return {"is_fat": bool(is_fat), "fat_score": fat_score, "fat_reasons": reasons}


def full_assessment(
    listing: dict,
    commission_pct: float = 7.0,
    cfg: dict | None = None,
    condition: dict | None = None,
) -> dict:
    """Полный анализ лота: состояние, экономика, риск подделки и «жирность» (для БД, API и скоринга)."""
    title = listing.get("title") or ""
    desc = listing.get("description") or ""
    params = listing.get("params") or ""
    nuances = listing.get("nuances") if isinstance(listing.get("nuances"), list) else None
    cond = condition or assess_condition(title, desc, params, nuances=nuances, price=listing.get("price"))
    cat = listing.get("category") or classify_item_type(title, desc, params)
    brand = listing.get("brand") or detect_brand(f"{title} {desc}")
    src = listing.get("source") or "avito"
    cfg = cfg or {}
    season = season_mod.season_info(
        title, cat, params, price=listing.get("price"),
        month=cfg.get("season_month_override") or None,
        enabled=bool(cfg.get("season_enabled", True)),
    )
    size = listing.get("size") or extract_size(title, desc, params)
    econ = evaluate_resale_economics(
        brand=brand,
        title=title,
        category=cat,
        size=size,
        buy_price=listing.get("price"),
        condition=cond,
        has_delivery=bool(listing.get("has_delivery")),
        user_target_price=listing.get("target_price"),
        user_prep_cost=listing.get("prep_cost"),
        commission_pct=commission_pct,
        description=desc,
        source=src,
        deal_type=listing.get("deal_type") or "fixed",
        bids=int(listing.get("bids") or 0),
        ship_cost=source_ship_cost(src, cfg),
        season=season,
        pvz_cost=_cfg_int(cfg, "pvz_cost", DEFAULT_PVZ_COST),
        packaging_cost=_cfg_int(cfg, "packaging_cost", DEFAULT_PACKAGING_COST),
    )
    # «Новое» с признаками носки — оценку подделки считаем по фактическому б/у
    auth = assess_authenticity(listing, econ, brand=brand, cond_grade=cond.get("grade", ""))
    fat = compute_fat({**listing, "brand": brand, "source": src}, econ, cond, auth, cfg)
    legit = legit_light(listing, auth, brand, cat)
    verdict = build_verdict(
        listing, brand=brand, category=cat, size=size, cond=cond, econ=econ, auth=auth,
        legit=legit, season=season, nuances=nuances,
    )
    return {
        "condition": cond,
        "econ": econ,
        "auth": auth,
        "fat": fat,
        "brand": brand,
        "category": cat,
        "season": season,
        "legit": legit,
        "verdict": verdict,
    }


def _cfg_int(cfg: dict, key: str, default: int) -> int:
    try:
        v = cfg.get(key)
        return default if v is None or v == "" else max(0, int(v))
    except (TypeError, ValueError):
        return default


def _fmt_rub(v: int | float) -> str:
    return f"{int(round(v)):,}".replace(",", " ") + " ₽"


def build_verdict(
    listing: dict,
    brand: str,
    category: str,
    size: str,
    cond: dict,
    econ: dict,
    auth: dict,
    legit: dict,
    season: dict,
    nuances: list[str] | None = None,
) -> dict:
    """
    Decision Explainer: почему стоит (✅ ЗА) или не стоит (⚠️ ПРОТИВ) брать лот.
    Каждая строка — короткий человекочитаемый аргумент; сначала самые важные.
    """
    pros: list[str] = []
    cons: list[str] = []
    title = listing.get("title") or ""
    desc = strip_boilerplate(listing.get("description") or "")
    text = _norm(f"{title} {desc}")
    price = int(listing.get("price") or 0)
    buy = int(econ.get("expected_buy") or price or 0)
    market = econ.get("market_est")

    # --- ЗА --- (для «красных» лотов цену/маржу не хвалим: дешевизна там — признак подделки)
    is_red = legit.get("light") == "red"
    if market and buy and buy < market * 0.9 and not is_red:
        pct = round((1 - buy / market) * 100)
        pros.append(f"Цена на {pct}% ниже медианной по этой линейке (~{_fmt_rub(market)})")
    profit, roi = econ.get("est_profit"), econ.get("est_roi")
    if profit is not None and profit > 0 and not is_red:
        pros.append(f"Чистая маржа +{_fmt_rub(profit)} (ROI {roi}%) с учётом комиссии, доставки и упаковки")

    slang = detect_slang(f"{title} {desc}")
    unknowing = [w for w in UNKNOWING_SELLER_WORDS if w in text]
    bargain = [w.strip() for w in BARGAIN_WORDS if w.replace("ё", "е") in text]
    signals = [lbl for _, lbl in slang] + [f"«{w}»" for w in (unknowing + bargain)[:2]]
    if signals:
        pros.append("Признаки срочного слива / незнающего продавца: " + ", ".join(signals[:3]))

    sz = _is_golden_size(size, category)
    if sz > 0:
        pros.append(f"Ходовой размер ({size}) — {'38–44 EU' if category == 'footwear' else 'M/L/XL'}")
    if season.get("status") == "in":
        pros.append("Пик сезона — " + (season.get("profile_label") or "вещь") + " продаётся быстрее (×1.25)")
    elif season.get("status") == "pre":
        pros.append("Предсезонье — закупка по низу рынка до пика спроса (×1.1)")

    if legit.get("light") == "green":
        if auth.get("catalog_photo") == 0 or auth.get("seller_type") == "private":
            pros.append("Домашние фото и смешанный профиль продавца (высокий шанс легита)")
        else:
            pros.append("Риск подделки низкий")
    if auth.get("strong_proof"):
        pros.append("Есть доказательства оригинала (чек / Certilogo / QR)")
    if (econ.get("value_mult") or 1.0) >= 1.3 and econ.get("value_tags"):
        pros.append("Премиальная линейка/материал: " + ", ".join(econ["value_tags"][:2]))
    if cond.get("grade") in ("new_tag", "like_new"):
        pros.append(f"Состояние: {cond.get('label')}")
    if econ.get("liquidity_tier") == "fast":
        pros.append("Бренд с высоким спросом — быстрый выкуп")

    # --- ПРОТИВ ---
    if legit.get("light") == "red":
        cons.append("🔴 " + "; ".join(legit.get("reasons") or ["высокий риск подделки"]))
    if season.get("status") == "off":
        if season.get("freeze"):
            cons.append(f"Несезон: заморозка денег до {season.get('until') or 'сезона'} — продажа может затянуться на 2–3 месяца")
        else:
            cons.append("Несезон: продажа может затянуться на 2–3 месяца")
    if econ.get("mass_ceiling_note"):
        cons.append(econ["mass_ceiling_note"])
    if cond.get("downgraded"):
        cons.append(cond["downgraded"])
    prep = int(econ.get("prep_cost") or 0)
    if nuances is None:
        nuances = detect_nuances(title, desc)
    if nuances:
        cons.append(f"Обнаружены нюансы ({', '.join(nuances[:3])}) — заложен резерв {_fmt_rub(prep)}")
    if sz < 0:
        cons.append(f"Узкий размер ({size}) — {'XS / 46+ EU' if category == 'footwear' else 'XS / 3XL'}, продажа дольше")
    if brand in HIGH_FAKE_RISK_BRANDS and legit.get("light") != "red" and not auth.get("strong_proof"):
        hint = legit.get("tag_hint") or "Certilogo / Gold Tag"
        cons.append(f"Высокий риск подделки по бренду — запроси фото бирок: {hint}")
    elif legit.get("light") == "yellow" and legit.get("tag_hint"):
        cons.append(f"Проверь оригинальность: {legit['tag_hint']}")
    if auth.get("seller_type") == "shop":
        cons.append("Магазин / перекуп — цена обычно уже рыночная")
    if auth.get("catalog_photo") == 1 and legit.get("light") != "red":
        cons.append("Фото из каталога (белый студийный фон) — попроси живые фото")
    if profit is not None and profit <= 0:
        cons.append(f"Минус по марже: {_fmt_rub(profit)} после всех расходов")
    elif profit is not None and 0 < profit < 1000:
        cons.append(f"Тонкая маржа: всего +{_fmt_rub(profit)}")
    if not brand:
        cons.append("Бренд не определён — оценка рынка приблизительная")
    if econ.get("is_auction"):
        cons.append(f"Аукцион: финальная цена может вырасти ({econ.get('auction_note')})")
    if (econ.get("sell_days_max") or 0) > 30 and season.get("status") != "off":
        cons.append(f"Долгая продажа: {econ.get('sell_time_label', '').strip()}")

    return {"pros": pros[:7], "cons": cons[:7]}


# ---------------------------------------------------------------------------
# Фильтр мусора
# ---------------------------------------------------------------------------
def replica_hit(text_norm: str) -> str:
    """Возвращает метку найденного маркера реплики/спама (или '')."""
    cleaned = _strip_safe_negations(text_norm)
    for rx, label in _REPLICA_RES:
        if rx.search(cleaned):
            return label
    m = _STYLE_OF_RE.search(cleaned)
    if m:
        words = m.group(1).split()
        for n in range(1, len(words) + 1):
            cand = " ".join(words[:n])
            if detect_brand(cand) and not (n > 1 and detect_brand(" ".join(words[1:n]))):
                return f"«в стиле {cand}»"
    return ""


def is_junk_listing(
    listing: dict,
    extra_exclude: str = "",
    allow_kids: bool = False,
    strict_clothing_footwear: bool = True,
    blocked_sellers: list[str] | None = None,
) -> tuple[bool, str]:
    title = (listing.get("title") or "").strip()
    desc = strip_boilerplate((listing.get("description") or "").strip())
    params = (listing.get("params") or "").strip()
    seller = (listing.get("seller") or "").strip().lower()
    price = listing.get("price")

    if not title or len(title) < 3:
        return True, "пустой заголовок"

    if blocked_sellers and seller:
        for bs in blocked_sellers:
            b = bs.strip().lower()
            if b and (b == seller or (len(b) >= 4 and b in seller)):
                return True, f"продавец в ЧС ({bs})"

    if price is None or price < 300:
        # Аукционы «от 1 рубля» на Мешке — не мусор, если это не фейковая цена фиксированного лота
        if not (listing.get("deal_type") == "auction" and price and price >= 1):
            return True, "фейковая/договорная цена (< 300 ₽)"
    if price and price > 600_000:
        return True, "аномальная цена"

    title_norm = _norm(title)
    if TITLE_JUNK_RE.search(title_norm):
        return True, "упаковка/фурнитура/скупка"

    cleaned_text = _strip_safe_negations(_norm(f"{title} {desc}"))

    rep = replica_hit(cleaned_text)
    if rep:
        return True, f"реплика/спам ({rep})"

    if is_size_run(cleaned_text):
        return True, "магазинный размерный ряд"

    for rx, label in _SERVICE_RES:
        if rx.search(cleaned_text):
            return True, f"мусор/услуга ({label})"

    if not allow_kids:
        for rx in _KIDS_RES:
            if rx.search(cleaned_text):
                return True, "детская вещь"

    if extra_exclude:
        for kw in (k.strip() for k in extra_exclude.split(",") if k.strip()):
            if exclude_hit(cleaned_text, kw):
                return True, f"стоп-слово ({kw.lower()})"

    cat = listing.get("category") or classify_item_type(title, desc, params)
    if strict_clothing_footwear and cat == "other":
        if kw_in(title_norm, OTHER_ACCESSORY_KEYWORDS):
            return True, "аксессуар (не одежда/обувь)"

    return False, ""


# ---------------------------------------------------------------------------
# Скоринг относительно фильтра
# ---------------------------------------------------------------------------
def _load_cfg() -> dict:
    try:
        from app import settings  # локальный импорт, чтобы не было циклов
        return settings.load_settings()
    except Exception:
        return {}


def score_against_filter(
    listing: dict,
    f: dict | None = None,
    commission_pct: float | None = None,
    cfg: dict | None = None,
) -> tuple[int, list[str], bool]:
    """
    Скоринг лота 0..100 + причины + прошёл ли фильтр.
    Побочно записывает в listing: fake_risk, fat_score, seller_type (для сохранения в БД).
    """
    f = f or {}
    if cfg is None:
        cfg = _load_cfg()
    if commission_pct is None:
        commission_pct = float(cfg.get("commission_pct", 7.0) or 7.0)
    reasons: list[str] = []
    score = 18

    title = listing.get("title") or ""
    desc = listing.get("description") or ""
    params = listing.get("params") or ""
    price = listing.get("price") or 0
    text = _norm(f"{title} {desc} {params}")
    cleaned_text = _strip_safe_negations(text)
    src = (listing.get("source") or "avito").lower()

    # Фильтр по площадкам (если у фильтра указан список)
    f_sources = f.get("sources")
    if f_sources:
        allowed = [s.strip().lower() for s in str(f_sources).split(",") if s.strip()]
        if allowed and "all" not in allowed and src in SOURCES and src not in allowed:
            return 0, [f"Площадка {src} отключена в фильтре"], False

    for k in (k.strip() for k in (f.get("exclude_keywords") or "").split(",") if k.strip()):
        if exclude_hit(cleaned_text, k):
            return 0, [f"Стоп-слово: {k.lower()}"], False

    if f.get("only_delivery") and not listing.get("has_delivery"):
        return 0, ["Без доставки"], False

    cat = listing.get("category") or classify_item_type(title, desc, params)
    wanted_type = (f.get("item_type") or "both").lower()
    if wanted_type == "clothing" and cat == "footwear":
        return 0, ["Нужна одежда"], False
    if wanted_type == "footwear" and cat == "clothing":
        return 0, ["Нужна обувь"], False

    minp = f.get("min_price")
    maxp = f.get("max_price")
    is_auction = (listing.get("deal_type") or "fixed") == "auction"
    if minp and price < minp and not is_auction:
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

    # Полный анализ: состояние, линейка/материал, экономика с площадкой покупки, риск подделки, «жир»
    analysis = full_assessment(
        {**listing, "brand": detected_brand or "", "category": cat},
        commission_pct=commission_pct,
        cfg=cfg,
    )
    cond_info = analysis["condition"]
    econ = analysis["econ"]
    auth = analysis["auth"]
    fat = analysis["fat"]

    if cond_info["grade"] in ("new_tag", "like_new"):
        score += 10
        reasons.append(f"Состояние: {cond_info['label']}")
    elif cond_info["grade"] == "excellent":
        score += 5
    elif cond_info["grade"] == "fair":
        score -= 8
        reasons.append("Есть нюансы состояния")

    if econ.get("value_tags"):
        reasons.append("Линейка/материал: " + ", ".join(econ["value_tags"][:2]))
        if econ.get("value_mult", 1.0) >= 1.4:
            score += 6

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

    if is_auction:
        reasons.append(f"Аукцион · ставок: {int(listing.get('bids') or 0)}")

    # Риск подделки
    if auth["level"] == "high":
        score -= 25
        reasons.append("⚠️ Высокий риск подделки: " + ", ".join(auth["flags"][:2]))
    elif auth["level"] == "medium":
        score -= 8
        reasons.append("Проверьте оригинальность: " + ", ".join(auth["flags"][:2]))
    elif auth.get("strong_proof"):
        score += 12
        reasons.append("Доказательства оригинала (чек / Certilogo)")
    else:
        auth_hits = [w for w in AUTH_POSITIVE_WORDS if re.search(_B + re.escape(w) + _E, text)]
        if auth_hits:
            score += 6
            reasons.append(f"Маркер оригинала ({auth_hits[0]})")

    if auth.get("seller_type") == "private":
        score += 5
        reasons.append("Личный гардероб")
    elif auth.get("seller_type") == "shop":
        score -= 6

    bargain_hits = [w.strip() for w in BARGAIN_WORDS if w.replace("ё", "е") in text]
    if bargain_hits:
        score += 8
        reasons.append(f"Срочная продажа ({bargain_hits[0]})")
    # v3.5: незнающий продавец (сленг / вещи родственников / разбор шкафа) — повышенный шанс низкой цены
    slang_hits = detect_slang(f"{title} {desc}")
    unknowing_hits = [w for w in UNKNOWING_SELLER_WORDS if w in text]
    if slang_hits or unknowing_hits:
        score += 10
        lbl = slang_hits[0][1] if slang_hits else f"«{unknowing_hits[0]}»"
        reasons.append(f"Незнающий продавец ({lbl})")

    # v3.5: сезонность
    season = analysis.get("season") or {}
    if season.get("score_bonus"):
        score += int(season["score_bonus"])
        if season.get("tag"):
            reasons.append(season["tag"])

    legit = analysis.get("legit") or {}
    if legit.get("light") == "red" and auth["level"] != "high":
        score -= 20
        reasons.append("🔴 " + ", ".join((legit.get("reasons") or [])[:2]))

    arb = int((SOURCES.get(src) or {}).get("arb_bonus", 0))
    if arb and detected_brand:
        score += arb
        reasons.append(f"Арбитраж: {SOURCES[src]['label']} → Avito")

    item_size = listing.get("size") or extract_size(title, desc, params)
    wanted_size = (f.get("size") or "").strip().lower().replace(",", " ")
    if wanted_size:
        wanted_parts = [s.strip() for s in re.split(r"[\s,;]+", (f.get("size") or "").lower().replace("ё", "е")) if s.strip()]
        size_haystack = _norm(f"{item_size} {params}") if item_size else _norm(f"{title} {params}")

        def _has_exact_size(ws: str) -> bool:
            pat = _B + re.escape(ws.replace(",", ".")) + _E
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

    if fat["is_fat"]:
        reasons.insert(0, f"🔥 Весь жир: {fat['fat_reasons'][0] if fat['fat_reasons'] else 'топ-сделка'}")

    listing["fake_risk"] = auth["risk"]
    listing["legit"] = legit.get("light") or ""
    listing["fat_score"] = fat["fat_score"]
    listing["seller_type"] = auth.get("seller_type") or listing.get("seller_type") or ""

    return max(0, min(100, score)), reasons, True


def best_filter_for_listing(listing: dict, filters: list[dict]):
    best = None
    best_score = -1
    best_reasons: list[str] = []
    cfg = _load_cfg()
    for f in filters:
        if not f.get("enabled", 1):
            continue
        s, reasons, passed = score_against_filter(listing, f, cfg=cfg)
        if passed and s > best_score:
            best_score = s
            best = f
            best_reasons = reasons
    if best is None:
        s, reasons, _ = score_against_filter(listing, None, cfg=cfg)
        return None, s, reasons
    return best, best_score, best_reasons
