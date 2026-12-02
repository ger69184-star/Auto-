"""Pydantic-модели для входных данных API."""
from typing import Optional

from pydantic import BaseModel, Field


class FilterCreate(BaseModel):
    name: str
    brands: str = ""
    include_keywords: str = ""
    exclude_keywords: str = ""
    min_price: Optional[int] = None
    max_price: Optional[int] = None
    size: str = ""
    region: str = ""
    condition: str = "any"  # any | new | used
    enabled: bool = True


class FilterUpdate(BaseModel):
    name: Optional[str] = None
    brands: Optional[str] = None
    include_keywords: Optional[str] = None
    exclude_keywords: Optional[str] = None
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
    price: Optional[int] = None
    title: Optional[str] = None
    filter_id: Optional[int] = None


class ImportRequest(BaseModel):
    # Либо список ссылок (по одной на строку), либо вставленный JSON/CSV-текст.
    text: str = Field(default="", description="Ссылки Avito, JSON или CSV")
    urls: list[str] = Field(default_factory=list, description="Явный список ссылок")
