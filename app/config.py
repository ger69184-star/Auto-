"""
Конфигурация приложения Auto-Avito v3.0 (Avito + Юла + Мешок) и справочники брендов,
рыночных цен, линеек/материалов, риска подделок и ликвидности.
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

DB_PATH = os.getenv("AUTO_DB_PATH", str(DATA_DIR / "auto_avito.db"))
COOKIES_PATH = DATA_DIR / "avito_cookies.json"
BROWSER_PROFILE_DIR = DATA_DIR / "avito_profile"

AVITO_BASE = os.getenv("AVITO_BASE", "https://www.avito.ru")
DEFAULT_REGION = os.getenv("AVITO_REGION", "all")
REQUEST_TIMEOUT = int(os.getenv("AVITO_TIMEOUT", "20"))
MAX_PAGES = int(os.getenv("AVITO_MAX_PAGES", "2"))

USER_AGENT = os.getenv(
    "AVITO_UA",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
)

AVITO_CATEGORY_ALL = "odezhda_obuv_aksessuary"

YOULA_BASE = os.getenv("YOULA_BASE", "https://youla.ru")
MESHOK_BASE = os.getenv("MESHOK_BASE", "https://meshok.net")

# Площадки-источники. ship_cost — типичная стоимость пересылки купленной вещи вам (₽),
# arb_bonus — бонус к скорингу за «арбитраж» (на Юле/Мешке меньше перекупов, вещь перепродаётся на Avito).
SOURCES = {
    "avito": {"label": "Avito", "emoji": "🟢", "ship_cost": 0, "arb_bonus": 0},
    "youla": {"label": "Юла", "emoji": "🟣", "ship_cost": 300, "arb_bonus": 4},
    "meshok": {"label": "Мешок", "emoji": "🟠", "ship_cost": 400, "arb_bonus": 6},
}
ALL_SOURCES = tuple(SOURCES.keys())


def normalize_sources(raw) -> list[str]:
    """'avito,youla' / ['meshok'] / 'all' / '' -> упорядоченный список известных площадок."""
    if raw is None:
        return list(ALL_SOURCES)
    if isinstance(raw, str):
        parts = [p.strip().lower() for p in raw.replace(";", ",").split(",")]
    else:
        parts = [str(p).strip().lower() for p in raw]
    parts = [p for p in parts if p]
    if not parts or "all" in parts:
        return list(ALL_SOURCES)
    aliases = {"юла": "youla", "мешок": "meshok", "авито": "avito", "meshok.net": "meshok", "youla.ru": "youla"}
    out: list[str] = []
    for p in parts:
        p = aliases.get(p, p)
        if p in SOURCES and p not in out:
            out.append(p)
    return out or list(ALL_SOURCES)


def _explicit_sources(raw) -> list[str]:
    """Только реально выбранные известные площадки (без подстановки «все» для пустого ввода)."""
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = [p.strip().lower() for p in raw.replace(";", ",").split(",")]
    else:
        try:
            parts = [str(p).strip().lower() for p in raw]
        except TypeError:
            return []
    if "all" in parts:
        return list(ALL_SOURCES)
    aliases = {"юла": "youla", "мешок": "meshok", "авито": "avito", "meshok.net": "meshok", "youla.ru": "youla"}
    out: list[str] = []
    for p in parts:
        p = aliases.get(p, p)
        if p in SOURCES and p not in out:
            out.append(p)
    return out


def resolve_scan_sources(requested, enabled=None) -> list[str]:
    """
    v3.6: какие площадки сканировать. Явный выбор пользователя (галочки над формой / площадки фильтра)
    всегда главнее настроек; пусто или мусор → площадки из Настроек → если и там пусто — ВСЕ площадки.
    Раньше выбор пересекался с настройками, и при несовпадении скан молча шёл не туда (или никуда).
    """
    picked = _explicit_sources(requested)
    if picked:
        return picked
    return normalize_sources(enabled)


def source_from_url(url: str) -> str:
    low = (url or "").lower()
    if "avito.ru" in low:
        return "avito"
    if "youla.ru" in low or "youla.io" in low:
        return "youla"
    if "meshok.net" in low or "meshok.ru" in low:
        return "meshok"
    return "manual"

# Человекочитаемые названия регионов -> slug Avito
REGION_ALIASES = {
    "": "all",
    "all": "all",
    "rossiya": "all",
    "russia": "all",
    "россия": "all",
    "вся россия": "all",
    "рф": "all",
    "москва": "moskva",
    "мск": "moskva",
    "moskva": "moskva",
    "санкт-петербург": "sankt-peterburg",
    "спб": "sankt-peterburg",
    "питер": "sankt-peterburg",
    "spb": "sankt-peterburg",
    "sankt-peterburg": "sankt-peterburg",
    "екатеринбург": "ekaterinburg",
    "екб": "ekaterinburg",
    "ekaterinburg": "ekaterinburg",
    "казань": "kazan",
    "kazan": "kazan",
    "новосибирск": "novosibirsk",
    "нск": "novosibirsk",
    "novosibirsk": "novosibirsk",
    "краснодар": "krasnodar",
    "krasnodar": "krasnodar",
    "нижний новгород": "nizhniy_novgorod",
    "нн": "nizhniy_novgorod",
    "nizhniy_novgorod": "nizhniy_novgorod",
    "самара": "samara",
    "samara": "samara",
    "ростов-на-дону": "rostov-na-donu",
    "ростов": "rostov-na-donu",
    "rostov-na-donu": "rostov-na-donu",
    "брянск": "bryansk",
    "bryansk": "bryansk",
    "воронеж": "voronezh",
    "voronezh": "voronezh",
    "челябинск": "chelyabinsk",
    "chelyabinsk": "chelyabinsk",
    "уфа": "ufa",
    "ufa": "ufa",
    "красноярск": "krasnoyarsk",
    "krasnoyarsk": "krasnoyarsk",
    "пермь": "perm",
    "perm": "perm",
    "волгоград": "volgograd",
    "volgograd": "volgograd",
    "тюмень": "tyumen",
    "tyumen": "tyumen",
    "сочи": "sochi",
    "sochi": "sochi",
    "омск": "omsk",
    "omsk": "omsk",
    "саратов": "saratov",
    "saratov": "saratov",
    "тула": "tula",
    "tula": "tula",
    "курск": "kursk",
    "kursk": "kursk",
    "орёл": "orel",
    "орел": "orel",
    "orel": "orel",
    "калуга": "kaluga",
    "kaluga": "kaluga",
    "смоленск": "smolensk",
    "smolensk": "smolensk",
}


def normalize_region(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    if val in REGION_ALIASES:
        return REGION_ALIASES[val]
    return val or "all"


# Полный словарь ресейл-брендов (200+ марок: масс-хиты, кэжуал, горпкор, люкс и архивный авангард)
BRAND_ALIASES = {
    # --- Sportswear & Sneakers ---
    "nike": "Nike",
    "nike acg": "Nike ACG",
    "acg": "Nike ACG",
    "найк": "Nike",
    "adidas": "Adidas",
    "adidas originals": "Adidas",
    "адидас": "Adidas",
    "y-3": "Y-3",
    "y3": "Y-3",
    "new balance": "New Balance",
    "нью баланс": "New Balance",
    "нью бэланс": "New Balance",
    "nb": "New Balance",
    "asics": "Asics",
    "асикс": "Asics",
    "onitsuka tiger": "Onitsuka Tiger",
    "salomon": "Salomon",
    "саломон": "Salomon",
    "hoka": "Hoka",
    "hoka one one": "Hoka",
    "хока": "Hoka",
    "on running": "On Running",
    "cloudmonster": "On Running",
    "mizuno": "Mizuno",
    "мизуно": "Mizuno",
    "saucony": "Saucony",
    "саукони": "Saucony",
    "diadora": "Diadora",
    "диадора": "Diadora",
    "karhu": "Karhu",
    "veja": "Veja",
    "reebok": "Reebok",
    "рибок": "Reebok",
    "puma": "Puma",
    "пума": "Puma",
    "converse": "Converse",
    "конверс": "Converse",
    "vans": "Vans",
    "ванс": "Vans",
    "jordan": "Jordan",
    "air jordan": "Jordan",
    "джордан": "Jordan",
    "yeezy": "Yeezy",
    "изи": "Yeezy",
    "umbro": "Umbro",
    "умбро": "Umbro",
    "kappa": "Kappa",
    "ellesse": "Ellesse",
    "fila": "Fila",
    "champion": "Champion",
    "чемпион": "Champion",
    "sergio tacchini": "Sergio Tacchini",

    # --- Boots & Heritage / Designer Footwear ---
    "timberland": "Timberland",
    "тимберленд": "Timberland",
    "тимберленды": "Timberland",
    "dr. martens": "Dr. Martens",
    "dr martens": "Dr. Martens",
    "martens": "Dr. Martens",
    "мартенсы": "Dr. Martens",
    "мартинсы": "Dr. Martens",
    "solovair": "Solovair",
    "clarks": "Clarks",
    "clarks originals": "Clarks",
    "кларкс": "Clarks",
    "red wing": "Red Wing",
    "paraboot": "Paraboot",
    "паработ": "Paraboot",
    "diemme": "Diemme",
    "roa": "ROA",
    "norda": "Norda",
    "premiata": "Premiata",
    "премиата": "Premiata",
    "golden goose": "Golden Goose",
    "голден гус": "Golden Goose",
    "common projects": "Common Projects",
    "axel arigato": "Axel Arigato",
    "autry": "Autry",
    "maison mihara yasuhiro": "Maison Mihara Yasuhiro",
    "mihara yasuhiro": "Maison Mihara Yasuhiro",
    "camper": "Camper",
    "camperlab": "Camperlab",
    "eytys": "Eytys",
    "toga virilis": "Toga Virilis",
    "guidi": "Guidi",
    "гуиди": "Guidi",
    "ugg": "UGG",
    "угги ugg": "UGG",
    "birkenstock": "Birkenstock",
    "биркеншток": "Birkenstock",
    "blundstone": "Blundstone",
    "danner": "Danner",
    "merrell": "Merrell",
    "меррелл": "Merrell",
    "keen": "Keen",
    "scarpa": "Scarpa",
    "la sportiva": "La Sportiva",
    "salewa": "Salewa",
    "santoni": "Santoni",
    "сантони": "Santoni",
    "tod's": "Tod's",
    "tods": "Tod's",
    "church's": "Church's",
    "crockett & jones": "Crockett & Jones",
    "salvatore ferragamo": "Salvatore Ferragamo",
    "ferragamo": "Salvatore Ferragamo",
    "bally": "Bally",

    # --- Casual / Terrace / Workwear / Streetwear ---
    "stone island": "Stone Island",
    "стоун айленд": "Stone Island",
    "стон айленд": "Stone Island",
    "cp company": "CP Company",
    "c.p. company": "CP Company",
    "си пи компани": "CP Company",
    "ma.strum": "MA.STRUM",
    "ma strum": "MA.STRUM",
    "peaceful hooligan": "Peaceful Hooligan",
    "weekend offender": "Weekend Offender",
    "carhartt wip": "Carhartt WIP",
    "carhartt": "Carhartt",
    "кархарт": "Carhartt",
    "dickies": "Dickies",
    "дикис": "Dickies",
    "barbour": "Barbour",
    "барбур": "Barbour",
    "belstaff": "Belstaff",
    "woolrich": "Woolrich",
    "вулрич": "Woolrich",
    "fred perry": "Fred Perry",
    "фред перри": "Fred Perry",
    "lacoste": "Lacoste",
    "лакост": "Lacoste",
    "ralph lauren": "Ralph Lauren",
    "polo ralph lauren": "Ralph Lauren",
    "rrl": "RRL",
    "ральф лорен": "Ralph Lauren",
    "ралф лорен": "Ralph Lauren",
    "tommy hilfiger": "Tommy Hilfiger",
    "томми хилфигер": "Tommy Hilfiger",
    "calvin klein": "Calvin Klein",
    "кельвин кляйн": "Calvin Klein",
    "gant": "Gant",
    "гант": "Gant",
    "hackett": "Hackett",
    "paul & shark": "Paul & Shark",
    "пол шарк": "Paul & Shark",
    "lyle & scott": "Lyle & Scott",
    "levi's": "Levi's",
    "levis": "Levi's",
    "левайс": "Levi's",
    "левис": "Levi's",
    "diesel": "Diesel",
    "дизель": "Diesel",
    "evisu": "Evisu",
    "эвису": "Evisu",
    "true religion": "True Religion",
    "edwin": "Edwin",
    "nudie jeans": "Nudie Jeans",
    "massimo dutti": "Massimo Dutti",
    "массимо дутти": "Massimo Dutti",
    "cos": "COS",
    "supreme": "Supreme",
    "суприм": "Supreme",
    "palace": "Palace",
    "палас": "Palace",
    "stussy": "Stussy",
    "stüssy": "Stussy",
    "стюсси": "Stussy",
    "bape": "BAPE",
    "a bathing ape": "BAPE",
    "бейп": "BAPE",
    "aime leon dore": "Aime Leon Dore",
    "kith": "Kith",
    "noah": "Noah",
    "polar skate": "Polar Skate Co.",
    "dime": "Dime",
    "corteiz": "Corteiz",
    "represent": "Represent",
    "gallery dept": "Gallery Dept.",
    "rhude": "Rhude",
    "amiri": "Amiri",
    "амири": "Amiri",
    "denim tears": "Denim Tears",
    "sp5der": "Sp5der",
    "trapstar": "Trapstar",
    "oakley": "Oakley",
    "окли": "Oakley",

    # --- Outdoor / Gorpcore / Techwear ---
    "arc'teryx": "Arc'teryx",
    "arcteryx": "Arc'teryx",
    "арктерикс": "Arc'teryx",
    "acronym": "Acronym",
    "акроним": "Acronym",
    "ten c": "Ten C",
    "nemen": "Nemen",
    "the north face": "The North Face",
    "north face": "The North Face",
    "tnf": "The North Face",
    "норт фейс": "The North Face",
    "тнф": "The North Face",
    "patagonia": "Patagonia",
    "патагония": "Patagonia",
    "columbia": "Columbia",
    "коламбия": "Columbia",
    "mammut": "Mammut",
    "маммут": "Mammut",
    "haglöfs": "Haglofs",
    "haglofs": "Haglofs",
    "norrona": "Norrona",
    "and wander": "And Wander",
    "nanamica": "Nanamica",
    "goldwin": "Goldwin",
    "snow peak": "Snow Peak",
    "white mountaineering": "White Mountaineering",
    "maharishi": "Maharishi",
    "alpha industries": "Alpha Industries",
    "альфа индастриз": "Alpha Industries",
    "canada goose": "Canada Goose",
    "канада гус": "Canada Goose",
    "moncler": "Moncler",
    "монклер": "Moncler",
    "parajumpers": "Parajumpers",
    "pjs": "Parajumpers",
    "параджамперс": "Parajumpers",
    "moose knuckles": "Moose Knuckles",
    "mackage": "Mackage",
    "herno": "Herno",
    "херно": "Herno",
    "bogner": "Bogner",
    "богнер": "Bogner",

    # --- Archive / Avant-Garde / Japanese & Antwerp Designers ---
    "raf simons": "Raf Simons",
    "раф симонс": "Raf Simons",
    "raf simons archive": "Raf Simons",
    "adidas by raf simons": "Raf Simons",
    "helmut lang": "Helmut Lang",
    "хельмут ланг": "Helmut Lang",
    "maison margiela": "Maison Margiela",
    "martin margiela": "Maison Margiela",
    "mm6": "MM6 Maison Margiela",
    "margiela": "Maison Margiela",
    "марджела": "Maison Margiela",
    "мейсон марджела": "Maison Margiela",
    "rick owens": "Rick Owens",
    "drkshdw": "Rick Owens DRKSHDW",
    "рик оуэнс": "Rick Owens",
    "рик овенс": "Rick Owens",
    "yohji yamamoto": "Yohji Yamamoto",
    "йоджи ямамото": "Yohji Yamamoto",
    "issey miyake": "Issey Miyake",
    "homme plisse": "Homme Plisse Issey Miyake",
    "pleats please": "Issey Miyake",
    "иссей мияке": "Issey Miyake",
    "comme des garcons": "Comme des Garcons",
    "comme des garçons": "Comme des Garcons",
    "cdg": "Comme des Garcons",
    "ком де гарсон": "Comme des Garcons",
    "junya watanabe": "Junya Watanabe",
    "undercover": "Undercover",
    "андеркавер": "Undercover",
    "number (n)ine": "Number (N)ine",
    "number nine": "Number (N)ine",
    "takahiromiyashita": "TheSoloist",
    "thesoloist": "TheSoloist",
    "julius": "Julius",
    "boris bidjan saberi": "Boris Bidjan Saberi",
    "carol christian poell": "Carol Christian Poell",
    "ann demeulemeester": "Ann Demeulemeester",
    "анн демельмейстер": "Ann Demeulemeester",
    "dries van noten": "Dries Van Noten",
    "дрис ван нотен": "Dries Van Noten",
    "dirk bikkembergs": "Bikkembergs",
    "bikkembergs": "Bikkembergs",
    "биккембергс": "Bikkembergs",
    "kiko kostadinov": "Kiko Kostadinov",
    "кико костадинов": "Kiko Kostadinov",
    "martine rose": "Martine Rose",
    "craig green": "Craig Green",
    "wales bonner": "Wales Bonner",
    "enfants riches deprimes": "Enfants Riches Deprimes",
    "enfants riches déprimés": "Enfants Riches Deprimes",
    "1017 alyx 9sm": "1017 ALYX 9SM",
    "alyx": "1017 ALYX 9SM",
    "аликс": "1017 ALYX 9SM",
    "vivienne westwood": "Vivienne Westwood",
    "вивьен вествуд": "Vivienne Westwood",
    "jean paul gaultier": "Jean Paul Gaultier",
    "жан поль готье": "Jean Paul Gaultier",
    "haider ackermann": "Haider Ackermann",
    "cav empt": "Cav Empt",
    "sacai": "Sacai",
    "сакаи": "Sacai",
    "needles": "Needles",
    "kapital": "Kapital",
    "visvim": "Visvim",
    "wtaps": "WTAPS",
    "neighborhood": "Neighborhood",
    "human made": "Human Made",
    "engineered garments": "Engineered Garments",
    "nigel cabourn": "Nigel Cabourn",
    "auralee": "Auralee",
    "comoli": "Comoli",
    "beams": "Beams",

    # --- Luxury & Contemporary ---
    "our legacy": "Our Legacy",
    "acne studios": "Acne Studios",
    "акне студиос": "Acne Studios",
    "lemaire": "Lemaire",
    "лемер": "Lemaire",
    "a.p.c.": "A.P.C.",
    "ami paris": "AMI Paris",
    "maison kitsune": "Maison Kitsune",
    "jacquemus": "Jacquemus",
    "жаклин": "Jacquemus",
    "жакмюс": "Jacquemus",
    "isabel marant": "Isabel Marant",
    "sandro": "Sandro",
    "maje": "Maje",
    "vetements": "Vetements",
    "ветмо": "Vetements",
    "balenciaga": "Balenciaga",
    "баленсиага": "Balenciaga",
    "prada": "Prada",
    "прада": "Prada",
    "miu miu": "Miu Miu",
    "миу миу": "Miu Miu",
    "gucci": "Gucci",
    "гуччи": "Gucci",
    "louis vuitton": "Louis Vuitton",
    "луи виттон": "Louis Vuitton",
    "dior": "Dior",
    "christian dior": "Dior",
    "диор": "Dior",
    "fendi": "Fendi",
    "фенди": "Fendi",
    "givenchy": "Givenchy",
    "живанши": "Givenchy",
    "valentino": "Valentino",
    "валентино": "Valentino",
    "alexander mcqueen": "Alexander McQueen",
    "маккуин": "Alexander McQueen",
    "lanvin": "Lanvin",
    "ланвин": "Lanvin",
    "burberry": "Burberry",
    "барберри": "Burberry",
    "берберри": "Burberry",
    "bottega veneta": "Bottega Veneta",
    "боттега венета": "Bottega Veneta",
    "saint laurent": "Saint Laurent",
    "yves saint laurent": "Saint Laurent",
    "сен лоран": "Saint Laurent",
    "celine": "Celine",
    "селин": "Celine",
    "loewe": "Loewe",
    "лоэве": "Loewe",
    "jil sander": "Jil Sander",
    "джил сандер": "Jil Sander",
    "marni": "Marni",
    "марни": "Marni",
    "loro piana": "Loro Piana",
    "лоро пьяна": "Loro Piana",
    "brunello cucinelli": "Brunello Cucinelli",
    "брунелло кучинелли": "Brunello Cucinelli",
    "zegna": "Zegna",
    "ermenegildo zegna": "Zegna",
    "зенья": "Zegna",
    "kiton": "Kiton",
    "китон": "Kiton",
    "brioni": "Brioni",
    "бриони": "Brioni",
    "etro": "Etro",
    "этро": "Etro",
    "off-white": "Off-White",
    "off white": "Off-White",
    "офф вайт": "Off-White",
    "fear of god": "Fear of God",
    "essentials": "Fear of God Essentials",
    "palm angels": "Palm Angels",
    "палм ангелс": "Palm Angels",
    "chrome hearts": "Chrome Hearts",
    "хром хартс": "Chrome Hearts",
    "dsquared2": "Dsquared2",
    "dsquared": "Dsquared2",
    "дискваред": "Dsquared2",
    "hugo boss": "Hugo Boss",
    "хьюго босс": "Hugo Boss",
    "armani": "Armani",
    "emporio armani": "Armani",
    "giorgio armani": "Armani",
    "армани": "Armani",
    "versace": "Versace",
    "версаче": "Versace",
    "kenzo": "Kenzo",
    "кензо": "Kenzo",
    "moschino": "Moschino",
}

# Русские эквиваленты брендов для опции добора дешёвых лотов у обычных частных продавцов
BRAND_CYRILLIC_EQUIV = {
    "raf simons": "раф симонс",
    "rick owens": "рик оуэнс",
    "maison margiela": "марджела",
    "margiela": "марджела",
    "helmut lang": "хельмут ланг",
    "yohji yamamoto": "йоджи ямамото",
    "issey miyake": "иссей мияке",
    "comme des garcons": "ком де гарсон",
    "dries van noten": "дрис ван нотен",
    "vivienne westwood": "вивьен вествуд",
    "acne studios": "акне студиос",
    "stone island": "стоун айленд",
    "cp company": "си пи компани",
    "new balance": "нью баланс",
    "ralph lauren": "ральф лорен",
    "carhartt": "кархарт",
    "the north face": "норт фейс",
    "arc'teryx": "арктерикс",
    "arcteryx": "арктерикс",
    "tommy hilfiger": "томми хилфигер",
    "lacoste": "лакост",
    "timberland": "тимберленд",
    "dr. martens": "мартенсы",
    "asics": "асикс",
    "salomon": "саломон",
    "burberry": "барберри",
    "prada": "прада",
    "miumiu": "миу миу",
    "miu miu": "миу миу",
    "balenciaga": "баленсиага",
    "vetements": "ветмо",
    "moncler": "монклер",
    "canada goose": "канада гус",
    "parajumpers": "параджамперс",
    "fred perry": "фред перри",
    "barbour": "барбур",
    "massimo dutti": "массимо дутти",
    "premiata": "премиата",
    "golden goose": "голден гус",
    "chrome hearts": "хром хартс",
    "loro piana": "лоро пьяна",
    "brunello cucinelli": "брунелло кучинелли",
    "dior": "диор",
    "gucci": "гуччи",
    "fendi": "фенди",
    "saint laurent": "сен лоран",
    "bottega veneta": "боттега венета",
    "bikkembergs": "биккембергс",
}

TIER1_BRANDS = {
    "Raf Simons", "Rick Owens", "Rick Owens DRKSHDW", "Maison Margiela", "MM6 Maison Margiela",
    "Helmut Lang", "Yohji Yamamoto", "Issey Miyake", "Homme Plisse Issey Miyake",
    "Comme des Garcons", "Junya Watanabe", "Undercover", "Number (N)ine", "Kiko Kostadinov",
    "Dries Van Noten", "Ann Demeulemeester", "Guidi", "Carol Christian Poell",
    "Boris Bidjan Saberi", "Enfants Riches Deprimes", "1017 ALYX 9SM", "Vivienne Westwood",
    "Jean Paul Gaultier", "Acronym", "Ten C", "Visvim", "Kapital", "Sacai",
    "Stone Island", "CP Company", "Arc'teryx", "Balenciaga", "Vetements", "Prada", "Miu Miu",
    "Gucci", "Louis Vuitton", "Moncler", "Canada Goose", "Chrome Hearts", "Dior", "Fendi",
    "Burberry", "Acne Studios", "Lemaire", "Our Legacy", "Bottega Veneta", "Saint Laurent",
    "Celine", "Loewe", "Jil Sander", "Marni", "Loro Piana", "Brunello Cucinelli",
    "Kiton", "Brioni", "Zegna", "Barbour", "Paraboot",
}

# Базовая рыночная цена продажи оригинала на Avito в ОТЛИЧНОМ состоянии (8/10) (₽).
# Автоматически корректируется на тип вещи (верхняя одежда / обувь / трикотаж / футболка)
# и на авто-оценку состояния (Новое с биркой 10/10 .. С нюансами 4/10).
BRAND_EST_RESALE = {
    # Archive / Avant-Garde
    "Raf Simons": 26000,
    "Rick Owens": 25000,
    "Rick Owens DRKSHDW": 18500,
    "Maison Margiela": 23000,
    "MM6 Maison Margiela": 14500,
    "Helmut Lang": 15500,
    "Yohji Yamamoto": 21000,
    "Issey Miyake": 18500,
    "Homme Plisse Issey Miyake": 17500,
    "Comme des Garcons": 14500,
    "Junya Watanabe": 19000,
    "Undercover": 17500,
    "Number (N)ine": 20000,
    "TheSoloist": 22000,
    "Julius": 17000,
    "Boris Bidjan Saberi": 28000,
    "Carol Christian Poell": 55000,
    "Guidi": 42000,
    "Ann Demeulemeester": 19500,
    "Dries Van Noten": 17500,
    "Kiko Kostadinov": 22000,
    "Martine Rose": 15500,
    "Craig Green": 16500,
    "Wales Bonner": 15000,
    "Enfants Riches Deprimes": 45000,
    "1017 ALYX 9SM": 14500,
    "Vivienne Westwood": 15000,
    "Jean Paul Gaultier": 18000,
    "Haider Ackermann": 21000,
    "Cav Empt": 13500,
    "Sacai": 18500,
    "Needles": 11500,
    "Kapital": 22000,
    "Visvim": 32000,
    "WTAPS": 13500,
    "Neighborhood": 13000,
    "Human Made": 12000,
    "Acronym": 46000,
    "Ten C": 26000,
    "Nemen": 16500,

    # Luxury & Contemporary
    "Loro Piana": 42000,
    "Brunello Cucinelli": 38000,
    "Kiton": 36000,
    "Brioni": 29000,
    "Zegna": 21000,
    "Louis Vuitton": 36000,
    "Chrome Hearts": 35000,
    "Balenciaga": 26000,
    "Vetements": 24000,
    "Prada": 25000,
    "Miu Miu": 24000,
    "Dior": 27000,
    "Gucci": 23000,
    "Bottega Veneta": 27000,
    "Saint Laurent": 24000,
    "Celine": 25000,
    "Loewe": 24000,
    "Fendi": 21000,
    "Givenchy": 17500,
    "Valentino": 18500,
    "Alexander McQueen": 17500,
    "Lanvin": 15500,
    "Burberry": 16500,
    "Moncler": 29000,
    "Canada Goose": 27000,
    "Parajumpers": 18500,
    "Moose Knuckles": 20000,
    "Herno": 17500,
    "Jil Sander": 17500,
    "Marni": 16000,
    "Lemaire": 18500,
    "Acne Studios": 15000,
    "Our Legacy": 14500,
    "A.P.C.": 8500,
    "AMI Paris": 11500,
    "Maison Kitsune": 9000,
    "Jacquemus": 15500,
    "Isabel Marant": 11500,
    "Off-White": 15500,
    "Fear of God": 16000,
    "Fear of God Essentials": 7500,
    "Palm Angels": 12500,
    "Amiri": 22000,
    "Gallery Dept.": 16500,
    "Rhude": 14000,
    "Represent": 9500,
    "Dsquared2": 11500,
    "Etro": 11000,
    "Paul & Shark": 10500,
    "Hugo Boss": 7500,
    "Armani": 7500,
    "Versace": 13500,
    "Kenzo": 9500,
    "Bikkembergs": 9500,

    # Casual / Terrace / Outdoor / Streetwear
    "Stone Island": 17000,
    "CP Company": 13500,
    "MA.STRUM": 9500,
    "Arc'teryx": 18500,
    "Barbour": 13000,
    "Belstaff": 15500,
    "Woolrich": 14000,
    "Supreme": 12500,
    "Palace": 9500,
    "BAPE": 13500,
    "Stussy": 8000,
    "Aime Leon Dore": 12500,
    "Kith": 11000,
    "Carhartt WIP": 8500,
    "Carhartt": 7800,
    "Dickies": 4500,
    "The North Face": 8800,
    "Nike ACG": 9500,
    "Patagonia": 8500,
    "Mammut": 8500,
    "Haglofs": 7500,
    "Norrona": 12500,
    "And Wander": 14500,
    "Nanamica": 13500,
    "Snow Peak": 12000,
    "Alpha Industries": 8500,
    "Columbia": 5200,
    "Ralph Lauren": 6800,
    "RRL": 16500,
    "Lacoste": 5800,
    "Fred Perry": 5800,
    "Tommy Hilfiger": 5200,
    "Calvin Klein": 4800,
    "Gant": 5500,
    "Massimo Dutti": 5800,
    "COS": 5200,
    "Diesel": 7800,
    "Evisu": 12500,
    "True Religion": 9500,
    "Levi's": 5000,
    "Oakley": 7500,

    # Footwear & Sportswear
    "Paraboot": 19500,
    "Maison Mihara Yasuhiro": 18500,
    "Golden Goose": 16500,
    "Common Projects": 14000,
    "ROA": 17500,
    "Norda": 17000,
    "Diemme": 14000,
    "Premiata": 12500,
    "Axel Arigato": 11000,
    "Autry": 10500,
    "Santoni": 16500,
    "Tod's": 14500,
    "Salvatore Ferragamo": 14500,
    "Red Wing": 16000,
    "Solovair": 11500,
    "Dr. Martens": 9800,
    "Timberland": 8800,
    "Clarks": 7800,
    "Birkenstock": 7800,
    "UGG": 8500,
    "Salomon": 10800,
    "Hoka": 9800,
    "On Running": 10500,
    "New Balance": 9800,
    "Jordan": 11500,
    "Yeezy": 11000,
    "Y-3": 12500,
    "Asics": 8800,
    "Onitsuka Tiger": 8500,
    "Mizuno": 8200,
    "Nike": 7600,
    "Adidas": 6800,
    "Saucony": 6800,
    "Puma": 5500,
    "Reebok": 5200,
    "Vans": 4800,
    "Converse": 5200,
}

# Ликвидность брендов на Avito:
# 'fast' = масс-хиты (улетают за считанные дни),
# 'medium' = стабильный спрос (1-2 недели),
# 'niche' = архив / авангард / высокий чек (ценители, дольше экспозиция, но высокая маржа в ₽)
FAST_LIQUIDITY_BRANDS = {
    "Nike", "Nike ACG", "Adidas", "New Balance", "Asics", "Salomon", "Hoka", "On Running",
    "Stone Island", "CP Company", "Carhartt", "Carhartt WIP", "The North Face", "Arc'teryx",
    "Ralph Lauren", "Lacoste", "Fred Perry", "Massimo Dutti", "Dr. Martens", "Timberland",
    "Jordan", "Stussy", "Dickies", "Levi's", "Patagonia", "Alpha Industries", "Barbour",
}

NICHE_ARCHIVE_BRANDS = {
    "Raf Simons", "Rick Owens", "Rick Owens DRKSHDW", "Maison Margiela", "Helmut Lang",
    "Yohji Yamamoto", "Issey Miyake", "Homme Plisse Issey Miyake", "Junya Watanabe",
    "Undercover", "Number (N)ine", "TheSoloist", "Julius", "Boris Bidjan Saberi",
    "Carol Christian Poell", "Guidi", "Ann Demeulemeester", "Dries Van Noten",
    "Kiko Kostadinov", "Martine Rose", "Craig Green", "Enfants Riches Deprimes",
    "Vivienne Westwood", "Jean Paul Gaultier", "Haider Ackermann", "Acronym", "Ten C",
    "Visvim", "Kapital", "Sacai", "Loro Piana", "Brunello Cucinelli", "Kiton", "Brioni",
    "Chrome Hearts",
}

DEFAULT_CLOTHING_QUERIES = [
    "Stone Island куртка",
    "Carhartt толстовка",
    "The North Face пуховик",
    "Ralph Lauren свитер",
]

DEFAULT_FOOTWEAR_QUERIES = [
    "New Balance кроссовки оригинал",
    "Nike Air кроссовки оригинал",
    "Salomon кроссовки",
    "Asics кроссовки оригинал",
]


def known_brands() -> list[str]:
    return sorted(set(BRAND_ALIASES.values()))


# ---------------------------------------------------------------------------
# v3.0: точная оценка — линейки (дешёвые диффузные vs грайлы) и материалы
# ---------------------------------------------------------------------------
# (regex, бренды-владельцы или None для любых, множитель цены, метка)
# Порядок важен: применяется ПЕРВОЕ совпавшее правило в рамках одной группы бренда.
LINE_RULES = (
    # Armani: Exchange / EA7 сильно дешевле, Giorgio Armani — дороже
    (r"armani\s+exchange|(?<![a-z0-9])a\s*\|\s*x(?![a-z0-9])|(?<![a-z0-9])ea7(?![a-z0-9])|армани\s+эксчейндж", {"Armani"}, 0.5, "диффузная линия A|X / EA7"),
    (r"emporio\s+armani|эмпорио", {"Armani"}, 0.85, "Emporio Armani"),
    (r"giorgio\s+armani|armani\s+collezioni|black\s+label", {"Armani"}, 1.7, "Giorgio Armani mainline"),
    # Ralph Lauren
    (r"purple\s+label", {"Ralph Lauren"}, 3.0, "Purple Label"),
    (r"polo\s+bear|bear\s+sweater|медвед", {"Ralph Lauren"}, 1.7, "Polo Bear"),
    (r"polo\s+sport|rlx|polo\s+country|snow\s+beach|stadium|p-wing|hi\s*tech", {"Ralph Lauren"}, 1.35, "винтаж Polo Sport / RLX"),
    (r"lauren\s+ralph\s+lauren|(?<![a-z])chaps(?![a-z])|denim\s*&\s*supply", {"Ralph Lauren"}, 0.5, "диффузная линия Lauren / Chaps"),
    # Comme des Garcons
    (r"(?:cdg|comme\s+des\s+gar[cç]ons)\s+play|(?<![a-z])play\s+comme|сердечк", {"Comme des Garcons"}, 0.55, "CDG Play (масс-линия)"),
    (r"homme\s+plus|homme\s+deux|(?<![a-z])cdg\s+homme(?![a-z])", {"Comme des Garcons"}, 1.6, "CDG Homme Plus / Homme"),
    (r"(?:cdg|comme\s+des\s+gar[cç]ons)\s+shirt", {"Comme des Garcons"}, 0.95, "CDG Shirt"),
    # Stone Island / CP Company
    (r"shadow\s+project|шэдоу|шадоу", {"Stone Island"}, 1.9, "Shadow Project (грайл)"),
    (r"ghost\s+piece|(?<![a-z])ghost(?![a-z])|гоуст|гост\s+пис", {"Stone Island"}, 1.45, "Ghost Piece"),
    (r"ice\s+jacket|thermo[\s-]*sensitive|reflective|рефлектив|liquid\s+reflective|nylon\s+metal|нейлон\s+метал|(?<![a-z])marina(?![a-z])|membrana\s+3l|raso\s+gommato|hand\s+painted|tela\s+stella", {"Stone Island"}, 1.35, "технологичная ткань / Marina"),
    (r"junior|kids|детск", {"Stone Island", "CP Company"}, 0.45, "детская линия"),
    (r"mille\s+miglia|goggle|гоггл|очками\s+на\s+капюшоне|с\s+линзами", {"CP Company"}, 1.3, "Goggle / Mille Miglia"),
    # Arc'teryx
    (r"veilance|вейланс", {"Arc'teryx"}, 1.8, "Veilance"),
    (r"alpha\s*sv|beta\s*sv|alpha\s*ar|macai|therme|(?<![a-z])sv(?![a-z])|(?<![a-z])leaf(?![a-z])", {"Arc'teryx"}, 1.5, "Alpha/Beta SV · LEAF (топ-линейка)"),
    (r"beta\s*ar|beta\s*lt|beta\s*jacket|gamma\s*mx|zeta", {"Arc'teryx"}, 1.15, "Beta / Gamma"),
    (r"atom|squamish|incendo|(?<![a-z])bird\s+(?:word|head)\s+(?:tee|t-shirt)", {"Arc'teryx"}, 0.8, "базовая линейка"),
    # New Balance
    (r"(?<![0-9])99[0-3](?:v\d)?(?![0-9])|made\s+in\s+(?:usa|uk|england)|сделано\s+в\s+(?:сша|англии)|(?<![0-9])1500(?![0-9])|(?<![0-9])920(?![0-9])|(?<![0-9])670(?![0-9])", {"New Balance"}, 1.45, "Made in USA/UK (990-993/1500)"),
    (r"(?<![0-9])(?:1906|2002r?|9060|1000|860v2|610)(?![0-9])", {"New Balance"}, 1.15, "хайповая модель (1906/2002R/9060)"),
    (r"(?<![0-9])(?:574|327|373|500|515|237|480|411|408|997h)(?![0-9])|x[\s-]?90(?![0-9])|х[\s-]?90(?![0-9])", {"New Balance"}, 0.72, "масс-модель (574/373/X-90)"),
    # Levi's
    (r"(?<![a-z])lvc(?![a-z])|levi'?s\s+vintage\s+clothing|big\s*e(?![a-z])|selvedge|selvage|селвидж|сельвидж|made\s+in\s+usa|сделано\s+в\s+сша", {"Levi's"}, 2.0, "LVC / Selvedge / Made in USA"),
    (r"silver\s*tab|(?<![0-9])501(?![0-9])|type\s*(?:i|ii|iii|1|2|3)\s+trucker", {"Levi's"}, 1.15, "501 / SilverTab / Trucker"),
    # Carhartt
    (r"detroit|детройт", {"Carhartt", "Carhartt WIP"}, 1.55, "Detroit Jacket"),
    (r"active\s+jacket|chore\s+coat|michigan|double\s+knee|двойн\w*\s+колен|santa\s+fe|og\s+active", {"Carhartt", "Carhartt WIP"}, 1.25, "Chore / Active / Double Knee"),
    # Raf Simons — архив
    (r"(?:ss|aw|fw)\s*0[0-9](?![0-9])|(?:ss|aw|fw)\s*9[5-9](?![0-9])|(?<![0-9])200[0-5](?![0-9])|riot|virginia\s+creeper|consumed|peter\s+saville|closer|power\s+corruption|history\s+of\s+my\s+world|kollaps|nebraska|poltergeist", {"Raf Simons"}, 2.3, "архив Raf Simons (грайл)"),
    (r"fred\s+perry|фред\s+перри|eastpak", {"Raf Simons"}, 0.42, "коллаборация Fred Perry / Eastpak"),
    (r"ozweego|response\s+trail|detroit\s+runner|cylon|antei|orion|rs\s+runner", {"Raf Simons"}, 0.75, "кроссовки Raf x Adidas"),
    (r"sterling\s+ruby|(?<![a-z])runway(?![a-z])|подиум", {"Raf Simons"}, 1.5, "Runway / Sterling Ruby"),
    # Rick Owens
    (r"lilies|лилис", {"Rick Owens"}, 0.55, "Lilies (женская диффузия)"),
    (r"mainline|мейнлайн|stooges|bauhaus|(?<![a-z])kiss\s+boot", {"Rick Owens"}, 1.3, "Rick Owens mainline"),
    # Maison Margiela
    (r"(?<![a-z])tabi|таби|artisanal|(?<![a-z0-9])line\s*0(?![0-9])|replica\s+gat|(?<![a-z])gat(?![a-z])", {"Maison Margiela"}, 1.25, "Tabi / Artisanal / GAT"),
    # Nike / Jordan / Adidas — коллаборации
    (r"travis|трэвис|трэвиса|off[\s-]*white|sacai|fragment|union\s+la|a\s+ma\s+mani[eè]re|stussy|stüssy|supreme|comme\s+des|cactus\s+jack", {"Nike", "Jordan", "Nike ACG"}, 1.7, "коллаборация"),
    (r"acg|gore[\s-]*tex|mountain\s+fly|tech\s*fleece|техфлис", {"Nike"}, 1.15, "ACG / Gore-Tex / Tech Fleece"),
    (r"(?<![a-z])sb\s+dunk|dunk\s+low\s+sb|(?<![a-z])sb(?![a-z])", {"Nike"}, 1.25, "Nike SB"),
    (r"revolution|downshifter|court\s+vision|court\s+royale|tanjun|air\s+max\s+sc(?![a-z])|flex\s+experience|(?<![a-z])quest(?![a-z])|winflo|venture\s+runner|(?<![a-z])renew(?![a-z])|air\s+max\s+systm|nike\s+club(?![a-z])|club\s+fleece|(?<![a-z])park\s+20", {"Nike"}, 0.6, "базовая линейка Nike (масс-маркет)"),
    # The North Face / Moncler / Canada Goose
    (r"summit\s+series|steep\s+tech|himalayan|гималайск|nuptse\s+1996|1996\s+retro|purple\s+label|black\s+series|urban\s+exploration", {"The North Face"}, 1.35, "Summit / Steep Tech / Himalayan / 1996"),
    (r"grenoble|genius|гренобль|maya\s+70", {"Moncler"}, 1.2, "Grenoble / Genius"),
    (r"(?<![a-z])kids|youth|детск", {"Moncler", "Canada Goose", "The North Face"}, 0.45, "детская линия"),
)

# v3.5: «потолок» перепродажи для массовых бюджетных линеек (сколько бы ни стоил бренд в целом)
# (метка линейки из LINE_RULES, потолок рыночной цены в ₽, текст для «⚠️ ПРОТИВ»)
MASS_LINE_CEILINGS = (
    ("масс-модель (574/373/X-90)", 3500, "Массовая бюджетная линейка (NB 373/574/X-90) — потолок ~3 500 ₽"),
    ("базовая линейка Nike (масс-маркет)", 3000, "Базовая линейка Nike (Revolution / Court Vision / Club) — потолок ~3 000 ₽"),
    ("CDG Play (масс-линия)", 6500, "CDG Play — массовая линия, потолок ~6 500 ₽"),
)

# v3.5: сленг и ошибки «незнающих» продавцов → бренд. Такие формулировки = продавец не знает,
# что продаёт, и часто ставит цену ниже рынка (повышенный коэффициент «выгодности»).
# (regex по нормализованному тексту, бренд, человекочитаемая метка)
SLANG_BRAND_HINTS = (
    (r"(?:кофт\w*|худи|толстовк\w*|куртк\w*|ветровк\w*|олимпийк\w*|зипк\w*|свитшот\w*|анорак\w*|шапк\w*|панам\w*|бомбер\w*|овершот\w*)\s+(?:с|со)\s+(?:очками|очечками|линзами|линзой|окулярами)", "CP Company", "«кофта с очками»"),
    (r"(?:си\s*пи|сипи|cp)\s*(?:компани|кампани|компания|компани|company)", "CP Company", "«си пи компани»"),
    (r"(?:кофт\w*|худи|толстовк\w*|зипк\w*|свитшот\w*|куртк\w*|футболк\w*)\s+(?:с|со)\s+(?:акулой|акулами|акулья|пастью\s+акулы)|акулья\s+(?:кофта|толстовка|худи)|худи[\s-]акула", "BAPE", "«толстовка с акулой»"),
    (r"(?:кофт\w*|худи|толстовк\w*|зипк\w*|свитшот\w*|футболк\w*)\s+(?:с|со)\s+(?:обезьяной|обезьянкой|обезьянами|гориллой)", "BAPE", "«кофта с обезьяной»"),
    (r"(?:кофт\w*|куртк\w*|свитер\w*|джемпер\w*|овершот\w*|свитшот\w*)\s+(?:с|со)\s+(?:патчем|нашивкой)\s+на\s+рукаве", "Stone Island", "«патч на рукаве»"),
    (r"(?<![а-я])(?:бейп|бэйп|бейпа|бэйпа|бейпы)(?![а-я])", "BAPE", "«бейп»"),
    (r"(?<![а-я])(?:стоник\w*|стонайленд|стон\s+айленд|стоун\s+исланд|стон\s+исланд|стонисланд|стоунайленд)", "Stone Island", "«стоник / стон айленд»"),
    (r"(?:кроссовк\w*|кеды|кед|конверсы|converse)\s+(?:с|со)\s+(?:смайлик\w*|сердечк\w*\s+с\s+глаз\w*|сердечк\w*)", "Comme des Garcons", "«кроссовки со смайликом»"),
    (r"(?:кофт\w*|худи|толстовк\w*|футболк\w*)\s+(?:с|со)\s+(?:сердечк\w*\s+с\s+глаз\w*|глазастым\s+сердц\w*)", "Comme des Garcons", "«с сердечком с глазами»"),
    (r"(?:кофт\w*|куртк\w*|худи|ветровк\w*)\s+(?:с|со)\s+(?:компасом|нашивкой\s+компас|патчем\s+компас)", "Stone Island", "«кофта с компасом»"),
    (r"(?:куртк\w*|ветровк\w*)\s+(?:с|со)\s+(?:птичкой|птицей|археоптериксом|динозавром)\s*(?:на\s+груди)?", "Arc'teryx", "«куртка с птичкой»"),
    (r"(?<![а-я])(?:арктерикс|арктерик|артерикс|арктерех|арктерикс)(?![а-я])", "Arc'teryx", "«арктерикс»"),
)

# v4.0: генератор запросов «для незнающих продавцов» — как вещь описывают те, кто не знает бренд.
# Добавляются к поиску по бренду (настройка folk_queries). Выдача по ним распознаётся через SLANG_BRAND_HINTS.
BRAND_FOLK_QUERIES = {
    "CP Company": ("си пи компани", "кофта с очками", "куртка с линзами", "шапка с линзами"),
    "Stone Island": ("стон айленд", "кофта с компасом", "кофта с патчем на рукаве"),
    "BAPE": ("бейп", "толстовка с акулой", "кофта с обезьяной"),
    "Nike ACG": ("найк винтаж", "олимпийка найк 90"),
    "Nike": ("найк винтаж", "олимпийка найк 90"),
    "Arc'teryx": ("арктерикс", "куртка с птичкой"),
    "Comme des Garcons": ("кеды с сердечком", "кофта с сердечком с глазами"),
}
FOLK_QUERY_ALIASES = {  # как пользователь может написать бренд в запросе → ключ BRAND_FOLK_QUERIES
    "nike sb": "Nike", "nike acg": "Nike ACG", "acg": "Nike ACG", "cp": "CP Company", "c.p. company": "CP Company",
    "c.p.company": "CP Company", "stone": "Stone Island", "stoneisland": "Stone Island", "bape": "BAPE",
    "a bathing ape": "BAPE", "arcteryx": "Arc'teryx", "cdg": "Comme des Garcons",
}


def folk_queries_for(query_part: str) -> list[str]:
    """Народные запросы для одной части поискового запроса («C.P. Company» → «кофта с очками», …)."""
    q = (query_part or "").strip().lower()
    if not q:
        return []
    key = FOLK_QUERY_ALIASES.get(q)
    if not key:
        for k in BRAND_FOLK_QUERIES:
            if k.lower() == q:
                key = k
                break
    if not key:
        try:
            from app.matcher import detect_brand

            b = detect_brand(query_part)
        except Exception:  # noqa: BLE001
            b = ""
        key = b if b in BRAND_FOLK_QUERIES else ""
    return list(BRAND_FOLK_QUERIES.get(key, ()))


# v3.5: где у бренда смотреть подтверждение оригинала (подсказка 🟡 «запроси фото бирки»)
AUTH_TAG_HINTS = {
    "CP Company": "Certilogo-код на бирке (проверь на certilogo.com) + бирка с составом",
    "Stone Island": "Certilogo-код на бирке и «радужная» голограмма на патче, фото изнанки патча",
    "BAPE": "Gold Tag (золотая бирка) и звёздочка/«BAPE» на бирке ухода, ровная камуфляжная печать",
    "Arc'teryx": "бирка с моделью и номером «Style #», ровная вышивка логотипа-археоптерикса",
    "Moncler": "QR/NFC-бирка Moncler (проверка на code.moncler.com)",
    "Canada Goose": "голограмма на бирке и патч с вышитым логотипом",
    "The North Face": "бирка с RN 61661 / CA 30516 и заводским кодом",
    "Supreme": "бирки ворота + бирка ухода с датой сезона",
    "Off-White": "бирка с NFC/QR и заводским кодом",
    "Fear of God Essentials": "бирка ухода с RN и QR-кодом",
}
SNEAKER_AUTH_HINT = "фото бирки на языке (артикул / Style code) и сверь его с цветом пары"

# v3.5: входящие расходы сделки по умолчанию (переопределяются в Настройках)
DEFAULT_PVZ_COST = 180      # доставка купленной вещи до вашего ПВЗ
DEFAULT_PACKAGING_COST = 30  # пакет/коробка для отправки покупателю

# Материалы, повышающие (или понижающие) рыночную цену вещи
MATERIAL_RULES = (
    (r"кашемир|cashmere|кашемиров", 1.30, "кашемир"),
    (r"викунья|vicuna|vicuña", 1.80, "викунья"),
    (r"(?<![а-я])шелк|(?<![а-я])шёлк|(?<![a-z])silk(?![a-z])", 1.15, "шёлк"),
    (r"овчин|дублен|дублён|shearling|mouton|мутон", 1.35, "овчина / дублёнка"),
    (r"натуральн\w*\s+кож|(?<![а-я])кожан(?!ая\s+нашивк)|(?<![a-z])leather(?![a-z])|(?<![а-я])замш|suede", 1.25, "натуральная кожа / замша"),
    (r"гусин\w*\s+пух|натуральн\w*\s+пух|goose\s+down|(?<![a-z])down\s+[89]0|пух\s*[89]0\s*/|утин\w*\s+пух|duck\s+down", 1.10, "натуральный пух"),
    (r"gore[\s-]*tex|goretex|гортекс|гор-текс|event\s+membrane|pertex\s+shield|ventile|вентайл", 1.22, "мембрана Gore-Tex / Ventile"),
    (r"мерино|merino|альпак|alpaca|мохер|mohair|ангора|angora|(?<![а-я])шерст|(?<![a-z])wool(?![a-z])", 1.12, "шерсть / мерино"),
    (r"(?<![а-я])лен(?:ая|ой|ые|ую)?\s|(?<![a-z])linen(?![a-z])|(?<![а-я])льнян", 1.05, "лён"),
    (r"искусственн\w*\s+(?:кож|мех|замш)|эко[\s-]*кож|экокож|faux\s+(?:leather|fur)|кожзам|pu\s+leather", 0.75, "искусственная кожа / мех"),
)

# Бренды, которые массово подделывают — для них подозрительно низкая цена = красный флаг
HIGH_FAKE_RISK_BRANDS = {
    "Stone Island", "CP Company", "Moncler", "Canada Goose", "Balenciaga", "Off-White", "Gucci",
    "Louis Vuitton", "Dior", "Prada", "Chrome Hearts", "Yeezy", "Jordan", "Fear of God Essentials",
    "Palm Angels", "Amiri", "Supreme", "BAPE", "Burberry", "Arc'teryx", "Golden Goose", "Rick Owens",
    "Maison Margiela", "Vetements", "Represent", "Trapstar", "Corteiz", "Sp5der", "Gallery Dept.",
    "Denim Tears", "Kenzo", "Givenchy", "Versace", "Philipp Plein", "Dsquared2", "The North Face",
    "Saint Laurent", "Bottega Veneta", "Loro Piana", "Brunello Cucinelli", "Hermes", "Celine",
}

# Запросы режима «🔥 Весь жир»: самые ликвидные и маржинальные бренды/модели на всех площадках
FAT_DEFAULT_QUERIES = [
    "Stone Island",
    "Arc'teryx",
    "CP Company",
    "Carhartt Detroit",
    "Ralph Lauren",
    "New Balance 991",
    "Salomon XT-6",
    "Rick Owens",
]



# ---------------------------------------------------------------------------
# v4.1: расширенный словарь брендов (casual / terrace / outdoor / workwear / обувь / люкс)
# (бренд, алиасы латиницей и кириллицей, базовая медиана перепродажи «средней» вещи, ₽)
# Добавляем только отсутствующие алиасы/цены — существующие значения не трогаем.
# ---------------------------------------------------------------------------
_V41_BRANDS: tuple[tuple[str, tuple[str, ...], int], ...] = (
    # британский casual / terrace
    ("Lyle & Scott", ("lyle scott", "lyle and scott", "lyle&scott", "лайл скотт", "лайл энд скотт", "лайл и скотт", "лайл"), 5200),
    ("Ben Sherman", ("ben sherman", "бен шерман"), 4200),
    ("Pretty Green", ("pretty green", "претти грин"), 4500),
    ("Henri Lloyd", ("henri lloyd", "henri-lloyd", "генри ллойд", "хенри ллойд"), 5200),
    ("Marshall Artist", ("marshall artist", "маршал артист"), 5500),
    ("Farah", ("farah vintage", "farah", "фара винтаж"), 3500),
    ("Slazenger", ("slazenger", "слазенджер"), 2600),
    ("Lonsdale", ("lonsdale", "лонсдейл"), 2400),
    ("Le Coq Sportif", ("le coq sportif", "ле кок спортиф", "лекок"), 3800),
    ("Hummel", ("hummel", "хуммель", "хаммел"), 3000),
    ("Paul Smith", ("paul smith", "пол смит"), 7500),
    ("Baracuta", ("baracuta", "g9 baracuta", "баракута"), 9000),
    ("Aquascutum", ("aquascutum", "акваскутум"), 8500),
    ("Mackintosh", ("mackintosh", "макинтош"), 15000),
    ("Crombie", ("crombie", "кромби"), 9000),
    ("Grenfell", ("grenfell", "гренфелл"), 12000),
    ("Private White V.C.", ("private white", "private white vc", "private white v.c."), 14000),
    ("Pringle of Scotland", ("pringle of scotland", "pringle", "прингл"), 6500),
    ("Fila", ("fila vintage", "fila heritage", "фила винтаж", "фила"), 3800),
    ("Ellesse", ("эллесс", "эллеcсе", "елесе", "эллессе"), 3600),
    ("Kappa", ("каппа", "kappa kontroll"), 3200),
    ("Umbro", ("умбро", "umbro vintage"), 3000),
    ("Sergio Tacchini", ("серджио таккини", "сержио тачини"), 4200),
    ("Diadora", ("диадора",), 3600),
    ("Tommy Hilfiger", ("tommy jeans", "tommy", "томми", "томми хилфигер"), 5200),
    ("Weekend Offender", ("уикенд оффендер",), 4800),
    # итальянский / европейский sportswear
    ("Napapijri", ("napapijri", "napapiri", "напапири", "напапиджри", "напапийри", "напапижри"), 6500),
    ("K-Way", ("k-way", "k way", "кей вей", "кейвей"), 5000),
    ("North Sails", ("north sails", "норт сейлс"), 4800),
    ("Colmar", ("colmar", "колмар"), 9000),
    ("Peuterey", ("peuterey", "пьютери", "пойтерей"), 12000),
    ("Ciesse Piumini", ("ciesse piumini", "ciesse", "чиесе"), 8000),
    ("Save the Duck", ("save the duck", "сейв зе дак"), 6500),
    ("Iceberg", ("iceberg", "iceberg history"), 7000),
    ("Missoni", ("missoni", "миссони"), 9500),
    ("MSGM", ("msgm",), 7500),
    ("Philipp Plein", ("philipp plein", "philip plein", "филипп плейн", "филип плейн"), 9000),
    ("Dolce & Gabbana", ("dolce & gabbana", "dolce and gabbana", "dolce gabbana", "d&g", "дольче габбана", "дольче"), 14000),
    ("Balmain", ("balmain", "бальман", "балмейн"), 16000),
    ("Hermes", ("hermes", "hermès", "гермес", "эрмес"), 30000),
    ("Chanel", ("chanel", "шанель"), 28000),
    ("Thom Browne", ("thom browne", "том браун"), 18000),
    ("Alexander Wang", ("alexander wang", "александр ванг", "александр вонг"), 9000),
    ("Marcelo Burlon", ("marcelo burlon", "марсело бурлон"), 7000),
    ("Heron Preston", ("heron preston", "херон престон"), 8000),
    ("A-Cold-Wall", ("a-cold-wall", "a cold wall", "acw"), 9000),
    ("Ambush", ("ambush", "амбуш"), 9000),
    ("Ader Error", ("ader error", "адер эррор"), 7000),
    ("Brain Dead", ("brain dead", "braindead", "брейн дед"), 6500),
    ("Aries", ("aries arise", "aries"), 7000),
    ("Wacko Maria", ("wacko maria", "вако мария"), 12000),
    ("Mastermind Japan", ("mastermind japan", "mastermind world", "мастермайнд"), 15000),
    ("Billionaire Boys Club", ("billionaire boys club", "bbc icecream"), 6000),
    ("Obey", ("obey", "обей"), 3000),
    ("HUF", ("huf",), 3200),
    ("Thrasher", ("thrasher", "трешер", "трэшер"), 3000),
    ("Norse Projects", ("norse projects", "норс проджектс"), 7500),
    ("Wood Wood", ("wood wood",), 5500),
    ("Universal Works", ("universal works",), 6500),
    ("YMC", ("ymc you must create", "ymc"), 6000),
    ("Superdry", ("superdry", "супердрай"), 3200),
    ("G-Star Raw", ("g-star raw", "g-star", "gstar", "джи стар"), 4200),
    ("Replay", ("replay jeans", "реплей джинс"), 4200),
    ("Wrangler", ("wrangler", "вранглер", "ранглер"), 3200),
    ("Lee", ("lee jeans", "lee cooper", "ли купер"), 2800),
    ("Abercrombie & Fitch", ("abercrombie & fitch", "abercrombie", "аберкромби"), 3800),
    ("Hollister", ("hollister", "холлистер"), 2600),
    ("Nautica", ("nautica", "наутика"), 3800),
    ("Schott", ("schott nyc", "schott", "шотт"), 12000),
    ("Filson", ("filson", "филсон"), 11000),
    ("Pendleton", ("pendleton", "пендлтон"), 6500),
    ("Eddie Bauer", ("eddie bauer", "эдди бауэр"), 4800),
    ("L.L.Bean", ("l.l.bean", "ll bean", "llbean", "l.l. bean"), 5200),
    ("Penfield", ("penfield", "пенфилд"), 5000),
    ("Gramicci", ("gramicci", "грамичи"), 5500),
    ("Stan Ray", ("stan ray", "стэн рэй"), 5000),
    ("Ben Davis", ("ben davis",), 3800),
    ("Mitchell & Ness", ("mitchell & ness", "mitchell and ness", "митчелл энд несс"), 5000),
    ("Russell Athletic", ("russell athletic",), 3000),
    ("Kangol", ("kangol", "кангол"), 2600),
    ("Hugo Boss", ("hugo", "boss orange", "boss black", "boss green", "хьюго"), 0),
    # outdoor / gorp
    ("Berghaus", ("berghaus", "бергхаус", "бергауз", "бергхауз"), 6500),
    ("Helly Hansen", ("helly hansen", "хелли хансен", "хели хансен"), 6000),
    ("Fjallraven", ("fjallraven", "fjällräven", "фьялравен", "фьельравен"), 7500),
    ("Jack Wolfskin", ("jack wolfskin", "джек вольфскин"), 4500),
    ("Marmot", ("marmot", "мармот"), 6000),
    ("Rab", ("rab equipment", "rab microlight", "rab neutrino"), 8500),
    ("Mountain Hardwear", ("mountain hardwear", "маунтин хардвеар"), 7500),
    ("Montbell", ("montbell", "mont-bell", "монбел"), 7500),
    ("Peak Performance", ("peak performance", "пик перформанс"), 6500),
    ("Musto", ("musto", "мусто"), 6500),
    ("Kathmandu", ("kathmandu",), 4000),
    # обувь
    ("Ecco", ("ecco", "экко"), 4500),
    ("Sorel", ("sorel", "сорел"), 5500),
    ("Caterpillar", ("caterpillar", "cat footwear", "катерпиллер"), 4200),
    ("Grenson", ("grenson", "гренсон"), 12000),
    ("Loake", ("loake", "лоак"), 9000),
    ("Tricker's", ("tricker's", "trickers", "трикерс"), 16000),
    ("Alden", ("alden", "олден"), 22000),
    ("Sebago", ("sebago", "себаго"), 5500),
    ("Sperry", ("sperry", "сперри"), 3500),
    ("Moon Boot", ("moon boot", "moonboot", "мун бут", "мунбуты"), 5500),
    ("Hunter", ("hunter boots", "hunter original"), 4500),
    ("Lowa", ("lowa", "лова"), 9000),
    ("Meindl", ("meindl", "майндл"), 9500),
    ("Brooks Brothers", ("brooks brothers", "брукс бразерс"), 5500),
    ("Brooks", ("brooks running", "brooks ghost", "brooks glycerin", "брукс"), 5500),
    ("Lacoste", ("лакоста", "lacoste live", "chemise lacoste"), 0),
    ("Fred Perry", ("фред перри", "fred perry reissues"), 0),
    ("Barbour", ("барбур", "barbour international", "барбор"), 0),
    ("Ralph Lauren", ("ральф лорен", "ральф лоран", "polo by ralph lauren"), 0),
)

for _canon, _aliases, _price in _V41_BRANDS:
    BRAND_ALIASES.setdefault(_canon.lower(), _canon)
    for _a in _aliases:
        BRAND_ALIASES.setdefault(_a.lower(), _canon)
    if _price and _canon not in BRAND_EST_RESALE:
        BRAND_EST_RESALE[_canon] = _price

# Бренды, которые раньше распознавались, но без медианы — теперь с ориентиром цены
for _canon, _price in {
    "Auralee": 14000, "Bally": 9000, "Beams": 6000, "Blundstone": 8000, "Bogner": 12000, "Camper": 5000,
    "Camperlab": 8000, "Champion": 3200, "Church's": 18000, "Comoli": 18000, "Corteiz": 7000,
    "Crockett & Jones": 20000, "Danner": 12000, "Denim Tears": 12000, "Dime": 5500, "Edwin": 5000,
    "Engineered Garments": 12000, "Eytys": 9000, "Goldwin": 12000, "Hackett": 5500, "Karhu": 5000,
    "Keen": 4500, "La Sportiva": 8000, "Mackage": 22000, "Maharishi": 9000, "Maje": 6000, "Merrell": 4500,
    "Moschino": 8000, "Nigel Cabourn": 15000, "Noah": 8000, "Nudie Jeans": 5000, "Peaceful Hooligan": 4500,
    "Polar Skate Co.": 5000, "Salewa": 6000, "Sandro": 6000, "Scarpa": 8000, "Sp5der": 9000,
    "Toga Virilis": 14000, "Trapstar": 6500, "Veja": 5000, "White Mountaineering": 12000,
    "Ellesse": 3600, "Fila": 3800, "Kappa": 3200, "Umbro": 3000, "Sergio Tacchini": 4200, "Diadora": 3600,
    "Weekend Offender": 4800, "Lyle & Scott": 5200,
}.items():
    if _canon in set(BRAND_ALIASES.values()):
        BRAND_EST_RESALE.setdefault(_canon, _price)

# Кириллические эквиваленты для «расширить кириллицей»
for _lat, _cyr in {
    "lyle & scott": "лайл скотт", "ben sherman": "бен шерман", "napapijri": "напапири", "berghaus": "бергхаус",
    "ellesse": "эллесс", "fila": "фила", "tommy hilfiger": "томми хилфигер", "helly hansen": "хелли хансен",
    "fjallraven": "фьялравен", "paul smith": "пол смит", "pretty green": "претти грин", "henri lloyd": "генри ллойд",
    "dickies": "дикис", "carhartt": "кархарт",
}.items():
    BRAND_CYRILLIC_EQUIV.setdefault(_lat, _cyr)

FAST_LIQUIDITY_BRANDS.update({"Tommy Hilfiger", "Napapijri", "Lyle & Scott", "Ellesse", "Helly Hansen", "Fjallraven"})
NICHE_ARCHIVE_BRANDS.update({"Wacko Maria", "Mastermind Japan", "Thom Browne", "Comoli", "Auralee"})

# v4.1: casual drip — дешёвый ликвидный casual (закуп ≤ 1 200 ₽), который улетает за неделю
CASUAL_DRIP_BRANDS = (
    "Barbour", "Fred Perry", "Lyle & Scott", "Lacoste", "Ben Sherman", "Napapijri", "Berghaus", "Ellesse",
    "Fila", "Tommy Hilfiger", "Carhartt", "Dickies", "Nike", "Adidas",
)
CASUAL_DRIP_MAX_BUY = 1200
CASUAL_DRIP_QUERIES = [
    "Barbour", "Fred Perry", "Lyle & Scott", "Lacoste", "Ben Sherman", "Napapijri", "Berghaus", "Ellesse",
    "Fila Vintage", "Tommy Hilfiger", "Carhartt", "Dickies", "Nike винтаж", "Adidas Originals",
]
for _q in ("Barbour куртка", "Fred Perry поло", "Lyle & Scott свитшот", "Lacoste поло", "Napapijri анорак"):
    if _q not in DEFAULT_CLOTHING_QUERIES:
        DEFAULT_CLOTHING_QUERIES.append(_q)
for _q in CASUAL_DRIP_QUERIES:
    if _q not in FAT_DEFAULT_QUERIES:
        FAT_DEFAULT_QUERIES.append(_q)

# v4.1: «народные» запросы и сленг для casual-брендов
BRAND_FOLK_QUERIES.update({
    "Lyle & Scott": ("кофта с орлом", "свитшот с птичкой", "лайл скотт"),
    "Fred Perry": ("поло с венком", "фред перри"),
    "Barbour": ("куртка барбур", "футболка барбур", "barbour international"),
    "Napapijri": ("анорак напапири", "напапири"),
    "Lacoste": ("поло с крокодилом", "лакост"),
    "Ralph Lauren": ("поло с лошадкой", "ральф лорен"),
})
FOLK_QUERY_ALIASES.update({
    "lyle scott": "Lyle & Scott", "lyle and scott": "Lyle & Scott", "fred perry": "Fred Perry", "barbour": "Barbour",
    "napapijri": "Napapijri", "lacoste": "Lacoste", "polo ralph lauren": "Ralph Lauren", "ralph lauren": "Ralph Lauren",
})
SLANG_BRAND_HINTS = SLANG_BRAND_HINTS + (
    (r"(?:кофт\w*|свитшот\w*|джемпер\w*|свитер\w*|поло|футболк\w*|олимпийк\w*)\s+(?:с|со)\s+(?:орлом|орлом\s+на\s+груди|птичкой|птицей)", "Lyle & Scott", "«кофта с орлом»"),
    (r"(?:поло|футболк\w*|олимпийк\w*|свитер\w*|джемпер\w*)\s+(?:с|со)\s+(?:венком|лавровым\s+венком|колоском)", "Fred Perry", "«поло с венком»"),
    (r"(?:поло|футболк\w*|кофт\w*|свитер\w*|джемпер\w*)\s+(?:с|со)\s+(?:крокодилом|крокодильчиком|аллигатором)", "Lacoste", "«поло с крокодилом»"),
    (r"(?:поло|рубашк\w*|свитер\w*|джемпер\w*)\s+(?:с|со)\s+(?:лошадкой|лошадью|всадником|игроком\s+в\s+поло)", "Ralph Lauren", "«поло с лошадкой»"),
    (r"(?<![а-я])(?:напапири|напапиджри|напапийри)(?![а-я])", "Napapijri", "«напапири»"),
)

# v4.1: калибровка «лёгких» категорий (футболка / поло) и потолки б/у
LIGHT_PREMIUM_BRANDS = {
    "Rick Owens", "Rick Owens DRKSHDW", "Raf Simons", "Maison Margiela", "MM6 Maison Margiela", "Balenciaga", "BAPE",
    "Supreme", "Stone Island", "Chrome Hearts", "Vetements", "Comme des Garcons", "Yohji Yamamoto", "Undercover",
    "Number (N)ine", "Off-White", "Palace", "Gallery Dept.", "Enfants Riches Deprimes", "Denim Tears", "Sp5der",
    "Prada", "Gucci", "Dior", "Saint Laurent", "Louis Vuitton", "Givenchy", "Moncler", "CP Company", "Helmut Lang",
    "Kapital", "Visvim", "Celine", "Loewe", "Bottega Veneta", "Amiri", "Fear of God", "Human Made", "Wacko Maria",
    "Thom Browne", "Junya Watanabe", "Sacai", "Hermes", "Chanel", "Balmain", "Dolce & Gabbana", "Versace", "Burberry",
}
LIGHT_CAP_BRANDS = {
    "Barbour", "Ralph Lauren", "Lacoste", "Fred Perry", "Lyle & Scott", "Nike", "Adidas", "Tommy Hilfiger",
    "Ben Sherman", "Napapijri", "Berghaus", "Ellesse", "Fila", "Puma", "Reebok", "Champion", "Kappa", "Umbro",
    "Sergio Tacchini", "Diadora", "Carhartt", "Dickies", "Hackett", "Gant", "Calvin Klein", "Hugo Boss",
    "Henri Lloyd", "Pretty Green", "Le Coq Sportif", "Hummel", "Lonsdale", "Slazenger", "Farah", "Columbia",
    "The North Face", "Levi's", "Armani", "Paul & Shark", "Helly Hansen", "Superdry", "Nautica", "North Sails",
}
LIGHT_TEE_FACTOR = 0.42
LIGHT_POLO_FACTOR = 0.50
LIGHT_TEE_USED_CAP = 2600
LIGHT_POLO_USED_CAP = 3200
LIGHT_CLUB_USED_CAP = 2400
LIGHT_POLO_MARKER_BONUS = 1.25

# v4.1: Ralph Lauren — «городские» и хайповые серии подделывают массово
AUTH_TAG_HINTS.setdefault(
    "Ralph Lauren",
    "бирка ворота: у ретро-серий 2010-х (Chicago / London / Tokyo …) — тёмно-синяя «Polo by Ralph Lauren», "
    "у современных — сине-жёлтая; боковая бирка ухода с RN 41381, ровная вышивка всадника",
)

# ---------------------------------------------------------------------------
# v4.3: расширенный список брендов — российский стритвир/аутдор/обувь + недостающие мировые марки.
# Алиасы — только однозначные (никаких «рассвет», «волчок», «сплав», «coach» — это обычные слова).
# Русские склонения прописаны явно: алиасы сравниваются по границам слова.
# ---------------------------------------------------------------------------
_V43_BRANDS = (
    # --- Россия: стритвир ---
    ("Питерский Щит", ("питерский щит", "питерского щита", "питерскому щиту", "питерским щитом", "питерском щите",
                       "питерские щит", "spb shield", "spbshield", "spb-shield", "piterskiy shchit", "piterskiy shit",
                       "питерский щит x зенит"), 4500),
    ("Gosha Rubchinskiy", ("gosha rubchinskiy", "gosha rubchinsky", "гоша рубчинский", "гоши рубчинского", "рубчинский",
                           "рубчинского"), 9000),
    ("PACCBET", ("paccbet", "rassvet paccbet", "paccbet rassvet", "рассвет paccbet", "rassvet"), 6500),
    ("Anteater", ("anteater", "антитер", "антеатер"), 3500),
    ("Ushatava", ("ushatava", "ушатава"), 7000),
    ("Walk of Shame", ("walk of shame",), 8000),
    ("Volchok", ("volchok",), 3500),
    ("Zaporozhets Heritage", ("zaporozhets heritage", "zaporozhets"), 3500),
    ("Sputnik 1985", ("sputnik 1985", "sputnik1985", "спутник 1985"), 3500),
    ("GJO.E", ("gjo.e", "gjoe", "grunge john orchestra explosion", "grunge john orchestra"), 4000),
    ("Bosco Sport", ("bosco sport", "bosco di ciliegi", "боско спорт", "боско"), 3500),
    ("Zasport", ("zasport", "заспорт"), 3500),
    ("12 Storeez", ("12 storeez", "12storeez"), 3500),
    # --- Россия: аутдор / тактика ---
    ("Krakatau", ("krakatau", "кракатау"), 9000),
    ("Bask", ("bask",), 6000),
    ("Red Fox", ("red fox", "redfox", "ред фокс", "редфокс"), 5000),
    ("Sivera", ("sivera", "сивера"), 6000),
    ("Splav", ("splav",), 4000),
    ("Finntrail", ("finntrail", "финтрейл", "финнтрейл"), 5000),
    # --- Россия: обувь ---
    ("Ralf Ringer", ("ralf ringer", "ральф рингер", "ральфринге"), 2500),
    ("Carlo Pazolini", ("carlo pazolini", "pazolini", "карло пазолини", "пазолини"), 3500),
    ("Ekonika", ("ekonika", "эконика"), 3000),
    # --- мировые марки, которых не хватало ---
    ("Max Mara", ("max mara", "maxmara", "макс мара", "максмара"), 15000),
    ("Klattermusen", ("klattermusen", "klättermusen", "клаттермусен"), 15000),
    ("Houdini", ("houdini sportswear", "houdini"), 9000),
    ("Montane", ("montane",), 6000),
    ("Outdoor Research", ("outdoor research",), 6000),
    ("Black Diamond", ("black diamond",), 5500),
    ("Arc'teryx Veilance", ("veilance", "arcteryx veilance", "arc'teryx veilance"), 30000),
    ("Marc Jacobs", ("marc jacobs", "марк джейкобс"), 6000),
    ("Michael Kors", ("michael kors", "майкл корс"), 4000),
    ("Guess", ("guess",), 2500),
    ("Liu Jo", ("liu jo", "лиу джо"), 3500),
    ("MLB", ("mlb",), 2500),
    ("New Era", ("new era", "нью эра"), 1800),
    ("DC Shoes", ("dc shoes",), 2500),
    ("Quiksilver", ("quiksilver", "квиксильвер"), 2500),
    ("Billabong", ("billabong", "биллабонг"), 2500),
    ("Burton", ("burton", "бертон"), 5000),
    ("Volcom", ("volcom",), 2500),
    ("Etnies", ("etnies",), 2500),
    ("Karrimor", ("karrimor", "карримор"), 2500),
    ("Regatta", ("regatta",), 2500),
    ("Craghoppers", ("craghoppers",), 3000),
    ("John Richmond", ("john richmond", "джон ричмонд"), 5000),
    ("Cerruti 1881", ("cerruti 1881", "cerruti", "черрути"), 4500),
    ("Trussardi", ("trussardi", "труссарди"), 4500),
    ("Roberto Cavalli", ("roberto cavalli", "роберто кавалли"), 7000),
    ("Just Cavalli", ("just cavalli",), 4500),
    ("Moschino", ("love moschino",), 0),
    ("Stone Island", ("stone island shadow project", "shadow project"), 0),
    ("Daks", ("daks",), 6000),
    ("Harmont & Blaine", ("harmont & blaine", "harmont and blaine", "harmont blaine"), 5000),
    ("La Martina", ("la martina",), 4000),
    ("Refrigiwear", ("refrigiwear",), 7000),
    ("EA7", ("ea7", "ea7 emporio armani", "emporio armani ea7"), 3500),
    ("Armani Exchange", ("armani exchange", "a|x armani"), 3000),
    ("Everlast", ("everlast",), 2000),
    ("Weekday", ("weekday",), 2000),
    ("Arket", ("arket",), 3000),
    ("Baldinini", ("baldinini", "балдинини"), 6000),
)

for _canon, _aliases, _price in _V43_BRANDS:
    BRAND_ALIASES.setdefault(_canon.lower(), _canon)
    for _a in _aliases:
        BRAND_ALIASES.setdefault(_a.lower(), _canon)
    if _price and _canon not in BRAND_EST_RESALE:
        BRAND_EST_RESALE[_canon] = _price

for _lat, _cyr in {
    "spb shield": "питерский щит", "gosha rubchinskiy": "гоша рубчинский", "krakatau": "кракатау", "red fox": "ред фокс",
    "ralf ringer": "ральф рингер", "carlo pazolini": "карло пазолини", "baldinini": "балдинини", "max mara": "макс мара",
    "michael kors": "майкл корс", "ushatava": "ушатава", "sivera": "сивера", "finntrail": "финнтрейл",
}.items():
    BRAND_CYRILLIC_EQUIV.setdefault(_lat, _cyr)

FAST_LIQUIDITY_BRANDS.update({"Питерский Щит", "Gosha Rubchinskiy", "Max Mara", "Krakatau", "Ralf Ringer"})
NICHE_ARCHIVE_BRANDS.update({"Arc'teryx Veilance", "Klattermusen"})
HIGH_FAKE_RISK_BRANDS.update({"Gosha Rubchinskiy", "Max Mara", "Michael Kors", "Arc'teryx Veilance"})
LIGHT_CAP_BRANDS.update({"Питерский Щит", "Anteater", "Volchok", "Zaporozhets Heritage", "Sputnik 1985", "Bosco Sport",
                         "Zasport", "Guess", "MLB", "Quiksilver", "Billabong", "Volcom", "EA7", "Armani Exchange",
                         "Everlast", "Weekday", "Karrimor", "Regatta"})
BRAND_FOLK_QUERIES.update({
    "Питерский Щит": ("питерский щит", "spb shield", "бомбер питерский щит"),
    "Gosha Rubchinskiy": ("гоша рубчинский", "gosha rubchinskiy"),
})
FOLK_QUERY_ALIASES.update({
    "питерский щит": "Питерский Щит", "spb shield": "Питерский Щит", "gosha rubchinskiy": "Gosha Rubchinskiy",
    "гоша рубчинский": "Gosha Rubchinskiy",
})
AUTH_TAG_HINTS.setdefault(
    "Питерский Щит",
    "бирка ворота с щитом и надписью «Питерский Щит», ровная шелкография/вышивка щита, бирка состава с производителем",
)
AUTH_TAG_HINTS.setdefault(
    "Gosha Rubchinskiy",
    "бирка ворота «Гоша Рубчинский» + бирка Comme des Garcons Co. Ltd на боковом шве (коллекции 2014–2018), "
    "ровная печать кириллицы",
)


# ---------------------------------------------------------------------------
# v4.5: ротация запросов «по умолчанию» (пустой запрос). Раньше каждый скан искал одни и те же 4 запроса —
# свежие сделки по ним быстро кончались. Теперь каждый скан берёт следующие из большого пула ликвидных
# брендов/категорий — за день лента покрывает весь пул.
# ---------------------------------------------------------------------------
ROTATION_CLOTHING_QUERIES = list(dict.fromkeys(DEFAULT_CLOTHING_QUERIES + [
    "Stone Island свитшот", "C.P. Company куртка", "Carhartt куртка", "The North Face куртка", "Arc'teryx куртка",
    "Patagonia флиска", "Polo Ralph Lauren рубашка", "Stussy худи", "Supreme худи", "Moncler пуховик",
    "Canada Goose парка", "Nike ACG", "Adidas олимпийка винтаж", "Levi's 501", "Burberry тренч",
    "Tommy Hilfiger свитер", "Massimo Dutti пальто шерсть", "Hugo Boss пиджак", "Woolrich парка", "Fjallraven куртка",
    "Columbia куртка", "Helly Hansen куртка", "Alpha Industries бомбер", "Lacoste свитер", "Burberry рубашка",
    "Acne Studios", "Our Legacy", "COS шерсть", "Nike Tech Fleece", "Essentials Fear of God",
]))
ROTATION_FOOTWEAR_QUERIES = list(dict.fromkeys(DEFAULT_FOOTWEAR_QUERIES + [
    "Nike Air Max", "Nike Dunk", "Adidas Samba", "Dr. Martens ботинки", "Timberland ботинки", "Hoka кроссовки",
    "On Running кроссовки", "New Balance 990", "Salomon XT-6", "Asics Gel", "Converse Chuck 70", "Vans Old Skool",
]))


# ---------------------------------------------------------------------------
# v5.0 · Smart Hunter — веса и словари 5-этапного алгоритма (значения по умолчанию; всё меняется в Настройках)
# ---------------------------------------------------------------------------
HUNTER_DEFAULTS: dict = {
    "hunter_enabled": True,
    # Этап 1 — матрица запросов
    "hunter_fresh": True,              # поток «Свежий улов»: сначала новые + коридор цены
    "hunter_fresh_lo": 0.15,           # нижняя граница коридора (доля медианы бренда) — отсекаем пустые приманки
    "hunter_fresh_hi": 0.65,           # верхняя граница — отсекаем оверпрайс магазинов
    "hunter_gems": True,               # поток «Опечатки и сленг» (Hidden Gems)
    "hunter_gems_per_brand": 1,        # 1–2 опечатки на бренд
    "hunter_offseason": True,          # поток «Несезонный арбитраж»
    "hunter_offseason_share": 0.2,     # доля бюджета запросов
    "hunter_offseason_discount": 0.55, # дисконт к рынку для ❄ Арбитраж
    # Этап 2 — фильтр на лету
    "hunter_emoji_max": 2,             # больше эмодзи в заголовке — спам магазина
    "hunter_retail_price_filter": True,  # «Новое» + цена на 99/49/90 — товарный бизнес
    "hunter_geo_bonus": 500,           # баллы очереди догрузки за лот с доставкой из региона
    # Этап 3 — очередь догрузки
    "hunter_liq_hype": 1.3,
    "hunter_liq_niche": 0.8,
    "hunter_uninformed_bonus": 1500,
    "hunter_risk_penalty": 2000,
    "hunter_risk_price_share": 0.35,
    # Этап 4 — антифрод продавца
    "hunter_profile_same_max": 5,      # > N объявлений одного бренда / категории — перекуп
    "hunter_household_bonus": 30,
    "hunter_reseller_margin_cut": 0.7, # описание с замерами по пунктам — ожидаемая маржа × 0.7
    # Этап 5 — динамическая цена и выкуп
    "hunter_floor_samples": 5,         # средняя 5 самых дешёвых предложений бренд + вид вещи в базе
    "hunter_instant_discount": 0.35,
    "hunter_instant_trust": 65,
    "hunter_instant_tg": True,
    "hunter_instant_vision": True,
    "hunter_msg_template": "Здравствуйте! Готов оформить Авито Доставкой прямо сейчас, если нет дырок и пятен. Отправите?",
}
# (мин, макс) для числовых весов — нормализация настроек
HUNTER_LIMITS: dict = {
    "hunter_fresh_lo": (0.0, 0.6), "hunter_fresh_hi": (0.3, 1.5), "hunter_gems_per_brand": (0, 2),
    "hunter_offseason_share": (0.0, 0.5), "hunter_offseason_discount": (0.2, 0.9), "hunter_emoji_max": (0, 10),
    "hunter_geo_bonus": (0, 5000), "hunter_liq_hype": (1.0, 2.0), "hunter_liq_niche": (0.3, 1.0),
    "hunter_uninformed_bonus": (0, 10000), "hunter_risk_penalty": (0, 20000), "hunter_risk_price_share": (0.1, 0.8),
    "hunter_profile_same_max": (2, 30), "hunter_household_bonus": (0, 60), "hunter_reseller_margin_cut": (0.3, 1.0),
    "hunter_floor_samples": (3, 10), "hunter_instant_discount": (0.1, 0.8), "hunter_instant_trust": (0, 100),
}

# Масс-маркет хайп — продаётся быстрее всего (Liquidity × 1.3)
HUNTER_HYPE_BRANDS = (
    "Stone Island", "Carhartt", "Nike ACG", "Salomon", "Ralph Lauren", "The North Face", "Arc'teryx", "CP Company",
    "Stussy", "Patagonia", "Nike", "Adidas", "New Balance", "Lacoste", "Fred Perry", "Barbour", "Levi's", "Asics",
    "Moncler", "Supreme", "Fear of God Essentials", "Dr. Martens", "Tommy Hilfiger", "Napapijri", "Columbia",
)

# Частые опечатки / транслит (поток Hidden Gems) — бренд → запросы. Только то, что реально пишут незнающие продавцы.
HIDDEN_GEM_TYPOS: dict = {
    "Stone Island": ("стон айленд", "стоун айленд", "стон исланд"),
    "Raf Simons": ("раф симонс", "раф симмонс"),
    "Arc'teryx": ("арктерикс", "арктерекс"),
    "Carhartt": ("кархарт", "кархартт"),
    "Maison Margiela": ("марджела", "маржела"),
    "Lacoste": ("лакост", "лакосте"),
    "Ralph Lauren": ("поло ральф", "ральф лаурен"),
    "CP Company": ("си пи компани", "сп компани"),
    "The North Face": ("норт фейс", "north fase"),
    "Moncler": ("монклер", "монклэр"),
    "Stussy": ("стусси", "стуси"),
    "Salomon": ("саломон", "соломон кроссовки"),
    "Nike ACG": ("найк асг", "nike acg"),
    "Barbour": ("барбур", "барбор"),
    "Patagonia": ("патагония", "патагониа"),
    "Burberry": ("барбери", "бербери"),
    "Fred Perry": ("фред перри", "фрэд пери"),
    "Levi's": ("левис", "левайс"),
    "New Balance": ("нью беланс", "нью баланс"),
    "Comme des Garcons": ("комме де гарсон", "комм де гарсон"),
    "Yohji Yamamoto": ("йоджи ямамото", "ямамото"),
    "Rick Owens": ("рик оуэнс", "рик овенс"),
    "Dr. Martens": ("мартинсы", "доктор мартинс"),
    "Canada Goose": ("канада гус", "канада гуз"),
    "Napapijri": ("напапири", "напапджири"),
    "Helly Hansen": ("хелли хансен", "хели хансен"),
    "Supreme": ("суприм", "суприме"),
    "Off-White": ("офф вайт", "оф вайт"),
    "Balenciaga": ("баленсиага", "баленсияга"),
    "Hugo Boss": ("хуго босс", "хьюго босс"),
    "Tommy Hilfiger": ("томми хилфигер", "томи хилфигер"),
    "Asics": ("асикс", "асикс гель"),
    "Columbia": ("коламбия", "коламбия куртка"),
    "Diesel": ("дизель джинсы", "дизель куртка"),
    "Prada": ("прада",),
    # v5.1: больше брендов с «народным» написанием (обувь и масс-маркет — самые частые лоты частников)
    "Nike": ("найк", "найки"),
    "Adidas": ("адидас", "адидас оригиналс"),
    "Reebok": ("рибок", "рибок классик"),
    "Vans": ("ванс", "вансы"),
    "Converse": ("конверс", "конверсы"),
    "Timberland": ("тимберленд", "тимберленды"),
    "Puma": ("пума кроссовки",),
    "Mizuno": ("мизуно",),
    "Saucony": ("саукони",),
    "Hoka": ("хока",),
    "Jordan": ("джорданы", "джордан кроссовки"),
    "BAPE": ("бейп", "бэйп"),
    "Calvin Klein": ("кельвин кляйн", "калвин кляйн"),
    "Yeezy": ("изи буст", "йизи"),
}
# Безопасные опечатки — добавляем в словарь брендов, чтобы лоты из потока Hidden Gems сохраняли бренд
# (без общеупотребительных слов: «акне», «колумбия», «адик», «прадо» и т.п. сюда не попадают)
_GEM_ALIAS_SAFE = (
    ("stone islend", "Stone Island"), ("раф симмонс", "Raf Simons"), ("raf simmons", "Raf Simons"),
    ("арктерекс", "Arc'teryx"), ("arcterix", "Arc'teryx"), ("кархартт", "Carhartt"), ("carhart", "Carhartt"),
    ("маржела", "Maison Margiela"), ("маржиела", "Maison Margiela"), ("margela", "Maison Margiela"),
    ("лакосте", "Lacoste"), ("lacost", "Lacoste"), ("поло ральф", "Ralph Lauren"), ("ральф лаурен", "Ralph Lauren"),
    ("ralf lauren", "Ralph Lauren"), ("сп компани", "CP Company"), ("north fase", "The North Face"),
    ("монклэр", "Moncler"), ("стусси", "Stussy"), ("стуси", "Stussy"), ("stusy", "Stussy"), ("salamon", "Salomon"),
    ("соломон", "Salomon"), ("патагониа", "Patagonia"), ("барбери", "Burberry"), ("бербери", "Burberry"),
    ("burbery", "Burberry"), ("фрэд пери", "Fred Perry"), ("нью беланс", "New Balance"),
    ("комме де гарсон", "Comme des Garcons"), ("комм де гарсон", "Comme des Garcons"), ("ямамото", "Yohji Yamamoto"),
    ("доктор мартинс", "Dr. Martens"), ("канада гуз", "Canada Goose"), ("напапджири", "Napapijri"),
    ("суприме", "Supreme"), ("оф вайт", "Off-White"), ("баленсияга", "Balenciaga"), ("хуго босс", "Hugo Boss"),
    ("томи хилфигер", "Tommy Hilfiger"), ("коламбия", "Columbia"),
    # v5.1
    ("стон айлэнд", "Stone Island"), ("найки", "Nike"), ("вансы", "Vans"), ("конверсы", "Converse"),
    ("тимберленды", "Timberland"), ("джорданы", "Jordan"), ("бэйп", "BAPE"), ("калвин кляйн", "Calvin Klein"),
    ("йизи", "Yeezy"), ("рибок классик", "Reebok"),
)
for _a, _canon in _GEM_ALIAS_SAFE:
    BRAND_ALIASES.setdefault(_a, _canon)

# Несезонный арбитраж: что искать в «противоположный» сезон (месяц → виды вещей)
OFFSEASON_KINDS: dict = {
    "winter": ("шорты", "футболка", "ветровка", "поло"),        # дек–фев: летнее и демисезон дешевле всего
    "spring": ("пуховик", "парка", "свитер шерсть"),             # мар–май: зима уже никому не нужна
    "summer": ("пуховик", "свитер шерсть", "парка", "пальто"),   # июн–авг
    "autumn": ("шорты", "футболка", "поло"),                     # сен–ноя
}


# ---------------------------------------------------------------------------
# v5.3 · 💎 Архив и Люкс — отдельный пул (режим скана mode="archive"): ротация только по этим брендам +
# ПРИНУДИТЕЛЬНО «народные» запросы (без бренда — их пишут незнающие продавцы), независимо от folk_queries
# ---------------------------------------------------------------------------
ARCHIVE_LUX_QUERIES = [
    "Rick Owens", "DRKSHDW", "Raf Simons", "Maison Margiela", "MM6", "Balenciaga", "Vetements", "Undercover",
    "Number Nine", "Yohji Yamamoto", "Comme des Garcons", "Stone Island", "C.P. Company", "Arc'teryx",
    "Acne Studios", "Our Legacy", "Martine Rose", "Enfants Riches Deprimes", "Lanvin", "Givenchy", "Marcelo Burlon",
]
ARCHIVE_FOLK_QUERIES = [
    "кофта с компасом", "кофта с очками", "кроссовки таби", "худи с крыльями", "штаны карго авангард",
]
ARCHIVE_BRANDS_PER_SCAN = 4  # брендов пула за один скан (по кругу: 21 бренд ≈ 6 сканов)
ARCHIVE_FOLK_PER_SCAN = 2    # «народных» запросов за скан (всегда, даже при выключенной настройке folk_queries)

SLANG_BRAND_HINTS = SLANG_BRAND_HINTS + (
    # таби — фирменный раздвоенный мысок Maison Margiela (носки «таби» отсеивает фильтр мусора — только обувь)
    (r"(?:кроссовк\w*|кед\w*|ботинк\w*|ботильон\w*|сапог\w*|сапожк\w*|туфл\w*|балетк\w*|сандал\w*|мокасин\w*)\s+таби"
     r"|(?<![а-я])таби\s+(?:кроссовк\w*|кед\w*|ботинк\w*|ботильон\w*|сапог\w*|сапожк\w*|туфл\w*|балетк\w*|мокасин\w*)",
     "Maison Margiela", "«кроссовки таби»"),
)

# ---------------------------------------------------------------------------
# v5.3 · 👁 Слепая охота — широкие запросы БЕЗ бренда, «сначала новые» (s=104), потолок цены; кандидатов смотрит
# vision-модель: дизайнерский архив / люкс / редкий стритвир → лента с бейджем «👁 Находка ИИ»
# ---------------------------------------------------------------------------
BLIND_HUNT_QUERIES = ["худи оверсайз плотное", "джинсы клеш черные", "кроссовки массивные", "куртка мембрана"]
BLIND_HUNT_MAX_PRICE = 6000


# ---------------------------------------------------------------------------
# v5.4 · 🔎 Любой бренд, любая модель, любая вещь
#   * виды вещей (чипы «Что ищем»): куртки, кофты/худи, футболки, штаны, джинсы, очки, аксессуары, обувь;
#   * пустой запрос + выбранные виды → ротация брендовых запросов именно этого вида;
#   * очки и аксессуары (сумки, рюкзаки, кепки, ремни…) больше не отсеиваются, если их ищут явно.
# ---------------------------------------------------------------------------
BRAND_ALIASES.update({
    # очки
    "ray-ban": "Ray-Ban", "ray ban": "Ray-Ban", "rayban": "Ray-Ban", "рэй бэн": "Ray-Ban", "рей бен": "Ray-Ban",
    "рейбен": "Ray-Ban", "рэйбэн": "Ray-Ban", "рэй-бэн": "Ray-Ban", "рей-бен": "Ray-Ban",
    "gentle monster": "Gentle Monster", "джентл монстр": "Gentle Monster",
    "persol": "Persol", "персол": "Persol",
    "oliver peoples": "Oliver Peoples",
    "maui jim": "Maui Jim", "мауи джим": "Maui Jim",
    "moscot": "Moscot", "москот": "Moscot",
    "mykita": "Mykita", "микита": "Mykita",
    "carrera": "Carrera", "каррера": "Carrera",
    "cartier": "Cartier", "картье": "Cartier",
    "tom ford": "Tom Ford", "том форд": "Tom Ford",
    # сумки и аксессуары
    "porter yoshida": "Porter Yoshida", "yoshida porter": "Porter Yoshida", "head porter": "Porter Yoshida",
    "porter-yoshida": "Porter Yoshida", "yoshida & co": "Porter Yoshida",
    # просто «coach» не берём: «coach jacket» — это фасон (коуч-куртка), а не бренд
    "coach new york": "Coach", "coach 1941": "Coach", "coach ny": "Coach",
    "furla": "Furla", "фурла": "Furla",
    "longchamp": "Longchamp", "лонгчамп": "Longchamp", "лоншан": "Longchamp",
    "hysteric glamour": "Hysteric Glamour",
})

BRAND_EST_RESALE.update({
    # база — «типичная вещь бренда»; для очков множитель вида 0.75 (база = цена очков б/у / 0.75)
    "Ray-Ban": 7000,
    "Gentle Monster": 13000,
    "Persol": 11000,
    "Oliver Peoples": 16000,
    "Maui Jim": 9500,
    "Moscot": 12000,
    "Mykita": 16000,
    "Carrera": 4700,
    "Cartier": 52000,
    "Tom Ford": 16000,
    "Porter Yoshida": 9500,
    "Coach": 8500,
    "Furla": 6500,
    "Longchamp": 6000,
    "Hysteric Glamour": 9500,
})
HIGH_FAKE_RISK_BRANDS.update({"Cartier", "Ray-Ban", "Gentle Monster", "Tom Ford"})

# Виды вещей: id → (подпись, эмодзи, слова для поиска на площадке)
ITEM_KINDS: dict = {
    "jackets": ("Куртки", "🧥", ("куртка", "пуховик", "ветровка")),
    "sweaters": ("Кофты и худи", "🧶", ("худи", "свитшот", "кофта", "свитер")),
    "tshirts": ("Футболки", "👕", ("футболка", "лонгслив")),
    "pants": ("Штаны", "👖", ("штаны", "брюки", "карго")),
    "jeans": ("Джинсы", "👖", ("джинсы",)),
    "glasses": ("Очки", "🕶", ("очки",)),
    "accessories": ("Аксессуары", "👜", ("сумка", "кепка", "рюкзак", "ремень")),
    "footwear": ("Обувь", "👟", ("кроссовки", "ботинки")),
}
ACCESSORY_KINDS = ("glasses", "accessories")

# Пустой запрос + выбранный вид → брендовые запросы этого вида (ротация по кругу, как обычная)
KIND_QUERIES: dict = {
    "jackets": [
        "Stone Island куртка", "Arc'teryx куртка", "The North Face пуховик", "Moncler пуховик", "C.P. Company куртка",
        "Carhartt куртка", "Barbour куртка", "Patagonia куртка", "Nike ACG куртка", "Canada Goose", "Supreme куртка",
        "Rick Owens куртка", "Prada куртка", "Acronym куртка", "Ralph Lauren куртка", "Stussy куртка",
    ],
    "sweaters": [
        "Stone Island свитшот", "C.P. Company худи", "Carhartt худи", "Supreme худи", "Stussy худи", "Ralph Lauren свитер",
        "Acne Studios свитер", "Rick Owens худи", "BAPE худи", "Palace худи", "Comme des Garcons кофта",
        "Maison Kitsune свитшот", "Arc'teryx флиска", "Polar Skate худи", "Fear of God худи", "Represent худи",
    ],
    "tshirts": [
        "Stone Island футболка", "Comme des Garcons футболка", "Stussy футболка", "Supreme футболка", "BAPE футболка",
        "Rick Owens футболка", "Vetements футболка", "Balenciaga футболка", "Raf Simons футболка", "Palace футболка",
        "Carhartt футболка", "Maison Margiela футболка", "Undercover футболка", "Hysteric Glamour футболка",
    ],
    "pants": [
        "Stone Island штаны", "Carhartt штаны", "Nike ACG штаны", "Arc'teryx штаны", "Rick Owens брюки", "Prada брюки",
        "C.P. Company карго", "Our Legacy брюки", "Acronym штаны", "Y-3 штаны", "Maharishi штаны", "Stussy штаны",
    ],
    "jeans": [
        "Levi's Vintage Clothing", "Diesel джинсы", "Acne Studios джинсы", "Evisu джинсы", "Rick Owens джинсы",
        "Raf Simons джинсы", "Balenciaga джинсы", "Kapital джинсы", "Carhartt джинсы", "Our Legacy джинсы",
        "Maison Margiela джинсы", "Helmut Lang джинсы", "Undercover джинсы", "A.P.C. джинсы", "Nudie Jeans",
        "Number Nine джинсы",
    ],
    "glasses": [
        "очки Ray-Ban", "очки Oakley", "очки Gentle Monster", "очки Persol", "очки Prada", "очки Gucci",
        "очки Chrome Hearts", "очки Oliver Peoples", "очки Dior", "очки Balenciaga", "очки Maui Jim", "очки Mykita",
        "очки Moscot", "очки Tom Ford", "очки Carrera", "очки Saint Laurent",
    ],
    "accessories": [
        "сумка Prada", "рюкзак Arc'teryx", "кепка Stone Island", "сумка Stone Island", "сумка C.P. Company",
        "ремень Gucci", "сумка Carhartt", "кепка Supreme", "шапка Carhartt", "рюкзак The North Face",
        "сумка Porter Yoshida", "рюкзак Supreme", "сумка Coach", "шарф Burberry", "кепка Palace", "шапка Acne Studios",
        "сумка Rick Owens", "кошелек Comme des Garcons",
    ],
    "footwear": [
        "New Balance кроссовки", "Salomon кроссовки", "Nike кроссовки", "Asics кроссовки", "Adidas Samba",
        "Rick Owens кроссовки", "Maison Margiela кроссовки", "Dr. Martens ботинки", "Reebok Instapump Fury",
        "Balenciaga кроссовки", "Yohji Yamamoto кроссовки", "Clarks Wallabee",
    ],
}

# Популярные модели: как их пишут с ошибками / по-русски → как ищем и сверяем (regex по нормализованному запросу)
MODEL_ALIASES: list = [
    (r"insta\s*pump|instant\s*pump|инста\s*памп|инстапамп|инстаппамп", "instapump"),
    (r"pump\s*fury|памп\s*фьюри", "pump fury"),
    (r"af\s*-?\s*1|форсы|форсики|(?:аир|эир|эйр)\s*форс\w*\s+1", "air force 1"),
    (r"(?:аир|эир|эйр)\s*форс\w*", "air force"),
    (r"(?:аир|эир|эйр)\s*макс\w*", "air max"),
    (r"вапормакс\w*", "vapormax"),
    (r"(?:данк|дунк)\w*", "dunk"),
    (r"самб\w*", "samba"),
    (r"газел+\w*", "gazelle"),
    (r"кампус\w*", "campus"),
    (r"спе[цз]иал\w*|спешл\w*", "spezial"),
    (r"(?:изики|изи\s*буст\w*|изи)(?![а-я])", "yeezy"),
    (r"нупси|нуптсе|нупце", "nuptse"),
    (r"трипл\s*с|triple-s", "triple s"),
    (r"(?<![а-я])таби(?![а-я])", "tabi"),
    (r"геобаскет\w*|geo\s+basket", "geobasket"),
    (r"рамонес\w*|рамонс\w*", "ramones"),
    (r"гост\s*пис\w*|ghost\s*peace", "ghost piece"),
    (r"вомеро", "vomero"),
    (r"кайано|каяно", "kayano"),
    (r"озвиго|ozwego", "ozweego"),
    (r"xt\s*-?\s*6|хт\s*-?\s*6", "xt-6"),
    (r"спид\s*трейнер\w*|speed\s*trainers?", "speed trainer"),
    (r"бокс\s*лого|бокслого|box-logo|boxlogo", "box logo"),
    (r"шадоу\s*проджект|shadow-project", "shadow project"),
    (r"(?:кортез|кортец)\w*", "cortez"),
    (r"(?:валлаби|уоллаби|вэллаби)\w*", "wallabee"),
    (r"(?:акула|акулой|акулу|акулы)(?![а-я])", "shark"),
    (r"миньон\w*", "minion"),
    (r"камуфляж\w*|(?<![а-я])камо(?![а-я])", "camo"),
]

# Слова в запросе, которые НЕ являются частью модели (служебные / маркетинговые)
QUERY_STOPWORDS = (
    "x", "х", "и", "с", "со", "на", "в", "для", "от", "by", "the", "a", "and", "&", "collab", "коллаб", "коллаборация",
    "оригинал", "оригинальные", "оригинальный", "оригинальная", "original", "ориг", "orig", "новые", "новый", "новая",
    "новое", "new", "бу", "б/у", "мужские", "мужская", "мужской", "женские", "женская", "женский", "men", "women", "mens",
    "унисекс", "unisex", "размер", "size", "vintage", "винтаж", "винтажный", "винтажная", "редкие", "редкий", "редкая",
    "rare", "lot", "лот", "купить", "продам",
)
# Цвета — желательно совпадение, но не обязательно (продавец мог не указать цвет в заголовке)
QUERY_SOFT_WORDS = (
    "черные", "черный", "черная", "черное", "черн", "black", "белые", "белый", "белая", "white", "серые", "серый",
    "серая", "grey", "gray", "синие", "синий", "синяя", "blue", "красные", "красный", "красная", "red", "зеленые",
    "зеленый", "зеленая", "green", "бежевые", "бежевый", "бежевая", "beige", "коричневые", "коричневый", "brown",
    "хаки", "khaki", "navy", "olive", "оливковый", "розовые", "розовый", "pink", "желтые", "желтый", "yellow",
    "фиолетовые", "фиолетовый", "purple", "оранжевые", "оранжевый", "orange", "оверсайз", "oversize", "oversized",
)


# ---------------------------------------------------------------------------
# v5.9 📚 Большая база вещей (app/catalog_data.py): новые бренды, русские написания, цены б/у.
# Только ДОБАВЛЯЕМ (setdefault): существующие алиасы/цены программы не меняются. Написания из справочника
# проходят тот же фильтр безопасности, что и модели (catalog.alias_ok): никаких коротких/обычных слов.
# CATALOG_CANON: имя в справочнике → каноническое имя программы (C.P. Company → CP Company и т.п.).
# ---------------------------------------------------------------------------
_CATALOG_CANON_FIXED = {"Takahiromiyashita TheSoloist": "TheSoloist"}  # полное имя в справочнике, короткое — в программе


def _merge_catalog() -> dict[str, str]:
    from app.catalog import alias_ok, band_mid, parse_catalog

    canon_map: dict[str, str] = {}
    for _b in parse_catalog():
        names = [_b.name] + _b.ru
        existing = _CATALOG_CANON_FIXED.get(_b.name) or next((BRAND_ALIASES[n.lower()] for n in names if n.lower() in BRAND_ALIASES), None)
        if existing is None:
            existing = next((k for k in BRAND_EST_RESALE if k.lower() == _b.name.lower()), None)
        canon = existing or _b.name
        canon_map[_b.name] = canon
        if not _b.generic and alias_ok(_b.name) and not existing:
            BRAND_ALIASES.setdefault(_b.name.lower(), canon)
        for _a in _b.ru:
            if alias_ok(_a):
                BRAND_ALIASES.setdefault(_a.lower().replace("ё", "е"), canon)
        if canon not in BRAND_EST_RESALE and _b.lo and _b.hi and not (_b.generic and canon == _b.name):
            BRAND_EST_RESALE[canon] = band_mid(_b.lo, _b.hi)
        cyr = next((a for a in _b.ru if any("а" <= ch <= "я" for ch in a.lower()) and alias_ok(a)), "")
        if cyr and not _b.generic:
            BRAND_CYRILLIC_EQUIV.setdefault(canon.lower(), cyr)
    return canon_map


CATALOG_CANON: dict[str, str] = _merge_catalog()
