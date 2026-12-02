"""
Конфигурация приложения.
Все значения можно переопределить через переменные окружения.
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

# Путь к базе SQLite
DB_PATH = os.getenv("AUTO_DB_PATH", str(DATA_DIR / "auto_avito.db"))

# Настройки парсера Avito
AVITO_BASE = os.getenv("AVITO_BASE", "https://www.avito.ru")
DEFAULT_REGION = os.getenv("AVITO_REGION", "rossiya")  # slug региона, напр. "moskva"
USER_AGENT = os.getenv(
    "AVITO_UA",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
)
# Прокси в формате "http://user:pass@host:port" (опционально)
PROXY = os.getenv("AVITO_PROXY", "")
REQUEST_TIMEOUT = int(os.getenv("AVITO_TIMEOUT", "20"))
MAX_PAGES = int(os.getenv("AVITO_MAX_PAGES", "2"))  # сколько страниц просматривать за прогон (консервативно)
PAGE_DELAY = float(os.getenv("AVITO_PAGE_DELAY", "1.5"))  # задержка между страницами (вежливость)

# Если True — парсер пытается использовать Playwright (нужно доустановить сами браузеры).
# Пока основной путь — requests + BeautifulSoup.
USE_PLAYWRIGHT = os.getenv("AVITO_USE_PLAYWRIGHT", "0") == "1"

# Категория одежды/обуви на Avito
AVITO_CATEGORY = "odezhda_i_obuv"

# Канонические названия брендов и их варианты написания ( lowercase -> канон ).
# Используется для нормализации и автодополнения.
BRAND_ALIASES = {
    "nike": "Nike",
    "adidas": "Adidas",
    "adidas originals": "Adidas",
    "reebok": "Reebok",
    "puma": "Puma",
    "new balance": "New Balance",
    "nb": "New Balance",
    "converse": "Converse",
    "vans": "Vans",
    "stone island": "Stone Island",
    "si": "Stone Island",
    "supreme": "Supreme",
    "stone": "Stone Island",
    "cp company": "CP Company",
    "c.p. company": "CP Company",
    "chrome hearts": "Chrome Hearts",
    "off-white": "Off-White",
    "off white": "Off-White",
    "palace": "Palace",
    "stussy": "Stussy",
    "carhartt": "Carhartt",
    "carhartt wip": "Carhartt WIP",
    "the north face": "The North Face",
    "north face": "The North Face",
    "tnf": "The North Face",
    "gucci": "Gucci",
    "louis vuitton": "Louis Vuitton",
    "lv": "Louis Vuitton",
    "prada": "Prada",
    "versace": "Versace",
    "balenciaga": "Balenciaga",
    "dior": "Dior",
    "chanel": "Chanel",
    "burberry": "Burberry",
    "ralph lauren": "Ralph Lauren",
    "rl": "Ralph Lauren",
    "lacoste": "Lacoste",
    "levi's": "Levi's",
    "levis": "Levi's",
    "tommy hilfiger": "Tommy Hilfiger",
    "calvin klein": "Calvin Klein",
    "ck": "Calvin Klein",
    "armani": "Armani",
    "emporio armani": "Armani",
    "kenzo": "Kenzo",
    "yeezy": "Yeezy",
    "jordan": "Jordan",
    "air jordan": "Jordan",
    "hugo boss": "Hugo Boss",
    "boss": "Hugo Boss",
    "descente": "Descente",
    "canada goose": "Canada Goose",
    "moncler": "Moncler",
    "golden goose": "Golden Goose",
    "ggdb": "Golden Goose",
    "salomon": "Salomon",
    "arc'teryx": "Arc'teryx",
    "arcteryx": "Arc'teryx",
    "alpha industries": "Alpha Industries",
    "alpha": "Alpha Industries",
    "columbia": "Columbia",
    "north face": "The North Face",
    "timberland": "Timberland",
    "dr. martens": "Dr. Martens",
    "docs": "Dr. Martens",
    "martens": "Dr. Martens",
    "asics": "Asics",
    "salvatore ferragamo": "Ferragamo",
    "ferragamo": "Ferragamo",
    "givenchy": "Givenchy",
    "valentino": "Valentino",
    "bottega veneta": "Bottega Veneta",
    "acne studios": "Acne Studios",
    "maison margiela": "Maison Margiela",
    "margiela": "Maison Margiela",
    "rick owens": "Rick Owens",
    "fear of god": "Fear of God",
    "fog": "Fear of God",
    "essentials": "Fear of God Essentials",
    "celine": "Celine",
    "saint laurent": "Saint Laurent",
    "ysl": "Saint Laurent",
    "AMI": "Ami Paris",
    "ami paris": "Ami Paris",
    "comme des garcons": "Comme des Garcons",
    "cdg": "Comme des Garcons",
    "visvim": "Visvim",
    "kapital": "Kapital",
    "needles": "Needles",
    "wtaps": "WTAPS",
    "uniform experiment": "Uniform Experiment",
    "engineered garments": "Engineered Garments",
    "eg": "Engineered Garments",
    "supreme": "Supreme",
    "bape": "BAPE",
    "a bathing ape": "BAPE",
    "stüssy": "Stussy",
    "cavempt": "Cav Empt",
    "sacai": "Sacai",
    "undercover": "Undercover",
    "number (n)ine": "Number (N)ine",
    "neighborhood": "Neighborhood",
    "nbhd": "Neighborhood",
    "warehouse": "Warehouse",
    "fullcount": "Fullcount",
    "sugar cane": "Sugar Cane",
    "denime": "Denime",
    "samurai jeans": "Samurai Jeans",
    "orslow": "OrSlow",
    "graphzero": "Graphzero",
    "toys mccoy": "Toys McCoy",
    "rainbow country": "Rainbow Country",
}


def known_brands():
    """Уникальный отсортированный список канонических брендов (для автодополнения)."""
    return sorted(set(BRAND_ALIASES.values()))
