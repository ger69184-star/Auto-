"""
Ручной импорт объявлений.
Поддерживает:
  * список ссылок на Avito (по одной на строку) — парсим каждую через avito.fetch_avito_item,
  * вставленный JSON — список объектов с полями title/price/url/...,
  * CSV с заголовками.
Результат сразу оценивается (matcher) по всем включённым фильтрам.
"""
import csv
import io
import json
import logging
from typing import Optional

from app import db
from app.avito import fetch_avito_item, is_avito_url
from app.config import BRAND_ALIASES
from app.matcher import best_filter_for_listing, detect_brand

log = logging.getLogger("importer")


def _source_from_url(url: str) -> str:
    if is_avito_url(url):
        return "avito"
    return "manual"


def _finalize(raw: dict, filters: list[dict]) -> dict:
    """Дополняет лот брендом и оценкой по лучшему фильтру."""
    brand = raw.get("brand") or detect_brand(f"{raw.get('title','')} {raw.get('description','')}")
    raw["brand"] = brand or ""
    best, score, reasons = best_filter_for_listing(raw, filters)
    raw["filter_id"] = best["id"] if best else None
    raw["score"] = score
    raw["reasons"] = reasons
    return raw


def import_urls(urls: list[str], filters: list[dict]) -> tuple[int, list[str]]:
    inserted = 0
    warnings: list[str] = []
    for url in urls:
        url = url.strip()
        if not url:
            continue
        if is_avito_url(url):
            item = fetch_avito_item(url)
            if not item:
                warnings.append(f"Не удалось распознать объявление: {url}")
                continue
            item = _finalize(item, filters)
        else:
            # Не Avito — сохраняем как есть, пытаемся вытащить заголовок из URL
            item = _finalize({
                "source": "manual",
                "external_id": url,
                "title": url,
                "description": "",
                "price": None,
                "url": url,
                "image_url": "",
                "location": "",
                "seller": "",
                "posted_at": "",
            }, filters)
        db.upsert_listing(item)
        inserted += 1
    return inserted, warnings


def import_json(text: str, filters: list[dict]) -> tuple[int, list[str]]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        return 0, [f"Невалидный JSON: {e}"]
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return 0, ["JSON должен быть списком объектов"]
    inserted = 0
    for row in data:
        raw = {
            "source": _source_from_url(row.get("url", "")),
            "external_id": str(row.get("id") or row.get("external_id") or row.get("url", "")),
            "title": str(row.get("title", "")),
            "description": str(row.get("description", "")),
            "price": int(row["price"]) if row.get("price") not in (None, "") else None,
            "url": str(row.get("url", "")),
            "image_url": str(row.get("image_url", "")),
            "location": str(row.get("location", "")),
            "seller": str(row.get("seller", "")),
            "posted_at": str(row.get("posted_at", "")),
            "brand": str(row.get("brand", "")),
        }
        raw = _finalize(raw, filters)
        db.upsert_listing(raw)
        inserted += 1
    return inserted, []


def import_csv(text: str, filters: list[dict]) -> tuple[int, list[str]]:
    reader = csv.DictReader(io.StringIO(text))
    inserted = 0
    for row in reader:
        raw = {
            "source": _source_from_url(row.get("url", "")),
            "external_id": str(row.get("id") or row.get("external_id") or row.get("url", "")),
            "title": row.get("title", ""),
            "description": row.get("description", ""),
            "price": int(row["price"]) if row.get("price") not in (None, "") else None,
            "url": row.get("url", ""),
            "image_url": row.get("image_url", ""),
            "location": row.get("location", ""),
            "seller": row.get("seller", ""),
            "posted_at": row.get("posted_at", ""),
            "brand": row.get("brand", ""),
        }
        raw = _finalize(raw, filters)
        db.upsert_listing(raw)
        inserted += 1
    return inserted, []


def import_text(text: str, urls: Optional[list[str]] = None) -> tuple[int, list[str]]:
    """
    Главная точка импорта. Определяет формат по содержимому.
    Возвращает (число добавленных, предупреждения).
    """
    filters = db.list_filters(only_enabled=True)
    warnings: list[str] = []

    if urls:
        return import_urls(urls, filters)

    text = (text or "").strip()
    if not text:
        return 0, ["Пустой ввод"]

    # 1) Похоже на ссылки (каждая строка — URL)?
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if lines and all(_looks_like_url(l) for l in lines):
        return import_urls(lines, filters)

    # 2) JSON?
    if text.lstrip().startswith("["):
        return import_json(text, filters)

    # 3) CSV (есть заголовок с известными колонками)?
    first = text.splitlines()[0].lower()
    if "title" in first and ("price" in first or "url" in first):
        return import_csv(text, filters)

    # 4) Иначе — считаем, что это список ссылок
    return import_urls(lines, filters)


def _looks_like_url(s: str) -> bool:
    return s.startswith("http://") or s.startswith("https://")
