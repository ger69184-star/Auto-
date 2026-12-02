"""Pydantic-модели для входных данных API."""
from typing import Optional

from pydantic import BaseModel, Field


class FilterCreate(BaseModel):
    name: str
    brands: str = ""
    include_keywords: str = ""
    exclude_keywords: str = ""
    item_type: str = "both"  # both | clothing | footwear
    min_price: Optional[int] = None
    max_price: Optional[int] = None
    size: str = ""
    region: str = "all"
    condition: str = "any"  # any | new | used
    enabled: bool = True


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
    enabled: Optional[bool] = None


class ListingUpdate(BaseModel):
    status: Optional[str] = None
    note: Optional[str] = None
    brand: Optional[str] = None
    category: Optional[str] = None
    price: Optional[int] = None
    title: Optional[str] = None
    filter_id: Optional[int] = None


class ImportRequest(BaseModel):
    text: str = Field(default="", description="Ссылки Avito, JSON или CSV")
    urls: list[str] = Field(default_factory=list, description="Явный список ссылок")


class ScanManual(BaseModel):
    """Параметры ручного скана Avito прямо из панели сканирования."""
    query: str = ""
    item_type: str = "both"  # both | clothing | footwear
    exclude_keywords: str = ""
    min_price: Optional[int] = None
    max_price: Optional[int] = None
    size: str = ""
    region: str = "all"
    pages: int = 1
    sort_avito: str = "date"  # date (s=104) | price_asc (s=1) | default
