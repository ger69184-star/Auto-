"""Pydantic-схемы входных данных API."""
from typing import Optional

from pydantic import BaseModel, Field


class FilterCreate(BaseModel):
    name: str = Field(min_length=1)
    brands: str = ""
    include_keywords: str = ""
    exclude_keywords: str = ""
    item_type: str = "both"  # both | clothing | footwear
    min_price: Optional[int] = None
    max_price: Optional[int] = None
    size: str = ""
    region: str = "all"
    condition: str = "any"  # any | excellent_plus | new
    only_delivery: bool = False
    sources: str = "avito,youla,meshok"
    enabled: bool = True
    kinds: str = ""  # v5.4: виды вещей через запятую (jackets,sweaters,tshirts,pants,jeans,glasses,accessories,footwear)


class FilterUpdate(BaseModel):
    name: Optional[str] = None
    brands: Optional[str] = None
    include_keywords: Optional[str] = None
    exclude_keywords: Optional[str] = None
    item_type: Optional[str] = None
    min_price: Optional[int] = None
    max_price: Optional[int] = None
    size: Optional[str] = None
    region: Optional[str] = None
    condition: Optional[str] = None
    only_delivery: Optional[bool] = None
    sources: Optional[str] = None
    enabled: Optional[bool] = None
    kinds: Optional[str] = None


class ListingUpdate(BaseModel):
    status: Optional[str] = None  # new | watch | authentic | fake | bought | sold | skipped
    note: Optional[str] = None
    brand: Optional[str] = None
    category: Optional[str] = None
    size: Optional[str] = None
    price: Optional[int] = None
    target_price: Optional[int] = None
    prep_cost: Optional[int] = Field(default=None, ge=0)
    condition_grade: Optional[str] = None  # new_tag | like_new | excellent | good | fair | ""
    title: Optional[str] = None
    filter_id: Optional[int] = None
    favorite: Optional[bool] = None  # v4.0: «⭐ Избранное / На выкуп»


class ImportRequest(BaseModel):
    text: str = Field(default="", description="Ссылки Avito / Юлы / Мешка, JSON или CSV")
    urls: list[str] = Field(default_factory=list, description="Явный список ссылок")


class ScanManual(BaseModel):
    query: str = ""
    item_type: str = "both"  # both | clothing | footwear
    exclude_keywords: str = ""
    min_price: Optional[int] = None
    max_price: Optional[int] = None
    size: str = ""
    condition: str = "any"  # any | excellent_plus | new
    region: str = "all"
    pages: int = 2
    sort_avito: str = "date"  # date | price_asc | default
    only_delivery: bool = False
    expand_cyrillic: Optional[bool] = None
    sources: list[str] = Field(default_factory=list, description="avito / youla / meshok; пусто = из настроек")
    kinds: list[str] = Field(default_factory=list, description="v5.4: виды вещей — jackets, sweaters, tshirts, pants, "
                             "jeans, glasses, accessories, footwear; пусто = по полю «Категория»")
    mode: str = "normal"  # normal | fat («🔥 Весь жир») | archive (v5.3 «💎 Архив и Люкс» — строго по пулу)
    search_mode: str = ""  # v5.7: v2 «Классика» | v3 «Мульти-площадки» | v5 «Smart Hunter»; пусто — из настроек


class BlacklistSellerRequest(BaseModel):
    seller: str = ""
    seller_id: str = ""
    source: str = ""
    listing_id: Optional[int] = None  # v4.0: банить продавца конкретного лота (берём его ник/ID/площадку)
    reason: str = ""
    delete_listings: bool = True


class SessionResetRequest(BaseModel):
    clear_cookies: bool = False
