"""
Конфигурация приложения Auto-Avito.
Все значения можно переопределить через переменные окружения или вкладку «Настройки».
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

# Реальная категория Avito: Одежда, обувь, аксессуары
AVITO_CATEGORY_ALL = "odezhda_obuv_aksessuary"

# Человекочитаемые названия городов -> slug на Avito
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
}


def normalize_region(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    if val in REGION_ALIASES:
        return REGION_ALIASES[val]
    return val or "all"


# Канонические названия брендов и их варианты написания (lowercase -> канон)
BRAND_ALIASES = {
    "nike": "Nike",
    "найк": "Nike",
    "adidas": "Adidas",
    "adidas originals": "Adidas",
    "адидас": "Adidas",
    "reebok": "Reebok",
    "рибок": "Reebok",
    "puma": "Puma",
    "пума": "Puma",
    "new balance": "New Balance",
    "нью баланс": "New Balance",
    "nb": "New Balance",
    "asics": "Asics",
    "асикс": "Asics",
    "salomon": "Salomon",
    "саломон": "Salomon",
    "converse": "Converse",
    "vans": "Vans",
    "timberland": "Timberland",
    "тимберленд": "Timberland",
    "dr. martens": "Dr. Martens",
    "dr martens": "Dr. Martens",
    "martens": "Dr. Martens",
    "мартенсы": "Dr. Martens",
    "stone island": "Stone Island",
    "стоун айленд": "Stone Island",
    "cp company": "CP Company",
    "c.p. company": "CP Company",
    "си пи компани": "CP Company",
    "supreme": "Supreme",
    "суприм": "Supreme",
    "palace": "Palace",
    "stussy": "Stussy",
    "stüssy": "Stussy",
    "carhartt": "Carhartt",
    "carhartt wip": "Carhartt WIP",
    "кархарт": "Carhartt",
    "the north face": "The North Face",
    "north face": "The North Face",
    "tnf": "The North Face",
    "норт фейс": "The North Face",
    "arc'teryx": "Arc'teryx",
    "arcteryx": "Arc'teryx",
    "арктерикс": "Arc'teryx",
    "patagonia": "Patagonia",
    "columbia": "Columbia",
    "alpha industries": "Alpha Industries",
    "ralph lauren": "Ralph Lauren",
    "polo ralph lauren": "Ralph Lauren",
    "ралф лорен": "Ralph Lauren",
    "lacoste": "Lacoste",
    "лакост": "Lacoste",
    "fred perry": "Fred Perry",
    "фред перри": "Fred Perry",
    "tommy hilfiger": "Tommy Hilfiger",
    "томми хилфигер": "Tommy Hilfiger",
    "calvin klein": "Calvin Klein",
    "levi's": "Levi's",
    "levis": "Levi's",
    "левайс": "Levi's",
    "diesel": "Diesel",
    "дизель": "Diesel",
    "hugo boss": "Hugo Boss",
    "armani": "Armani",
    "emporio armani": "Armani",
    "burberry": "Burberry",
    "барберри": "Burberry",
    "gucci": "Gucci",
    "гуччи": "Gucci",
    "louis vuitton": "Louis Vuitton",
    "prada": "Prada",
    "прада": "Prada",
    "balenciaga": "Balenciaga",
    "баленсиага": "Balenciaga",
    "dior": "Dior",
    "versace": "Versace",
    "moncler": "Moncler",
    "монклер": "Moncler",
    "canada goose": "Canada Goose",
    "канада гус": "Canada Goose",
    "rick owens": "Rick Owens",
    "рик оуэнс": "Rick Owens",
    "maison margiela": "Maison Margiela",
    "margiela": "Maison Margiela",
    "acne studios": "Acne Studios",
    "off-white": "Off-White",
    "off white": "Off-White",
    "fear of god": "Fear of God",
    "essentials": "Fear of God Essentials",
    "bape": "BAPE",
    "a bathing ape": "BAPE",
    "chrome hearts": "Chrome Hearts",
    "jordan": "Jordan",
    "air jordan": "Jordan",
    "джордан": "Jordan",
    "yeezy": "Yeezy",
    "golden goose": "Golden Goose",
    "bottega veneta": "Bottega Veneta",
    "saint laurent": "Saint Laurent",
    "celine": "Celine",
    "givenchy": "Givenchy",
    "valentino": "Valentino",
    "kenzo": "Kenzo",
    "comme des garcons": "Comme des Garcons",
    "cdg": "Comme des Garcons",
    "cav empt": "Cav Empt",
    "sacai": "Sacai",
    "undercover": "Undercover",
    "needles": "Needles",
    "kapital": "Kapital",
    "visvim": "Visvim",
    "wtaps": "WTAPS",
    "neighborhood": "Neighborhood",
    "hoka": "Hoka",
    "onitsuka tiger": "Onitsuka Tiger",
    "mizuno": "Mizuno",
    "saucony": "Saucony",
    "ugg": "UGG",
    "birkenstock": "Birkenstock",
}

# Премиальные / хайповые бренды для повышенной оценки ресейл-потенциала
TIER1_BRANDS = {
    "Stone Island", "CP Company", "Arc'teryx", "Balenciaga", "Prada", "Gucci",
    "Louis Vuitton", "Moncler", "Canada Goose", "Rick Owens", "Maison Margiela",
    "Chrome Hearts", "Dior", "Burberry", "Acne Studios", "Bottega Veneta",
    "Saint Laurent", "Celine", "Off-White", "Supreme", "Visvim", "Kapital",
}

# Дефолтные поисковые запросы для быстрого скана (когда поле запроса пустое):
# сбалансировано — и одежда, и обувь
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
    "Adidas кроссовки оригинал",
]


def known_brands() -> list[str]:
    return sorted(set(BRAND_ALIASES.values()))
