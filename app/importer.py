"""
Ручной импорт объявлений Avito по прямым ссылкам, JSON или CSV.
"""
import csv
import io
import json
from typing import Optional

from app import db
from app.avito import fetch_avito_item, is_avito_url
from app.matcher import (
    best_filter_for_listing,
    classify_item_type,
    detect_brand,
    extract_size,
    is_junk_listing,
)


def _source_from_url(url: str) -> str:
    return "avito" if is_avito_url(url) else "manual"


def _finalize(raw: dict, filters: list[dict]) -> dict:
    title = raw.get("title") or ""
    desc = raw.get("description") or ""
    params = raw.get("params") or ""
    brand = raw.get("brand") or detect_brand(f"{title} {desc} {params}")
    cat = raw.get("category") or classify_item_type(title, desc, params)
    if cat == "other" and brand:
        cat = "clothing"
    raw["brand"] = brand or ""
    raw["category"] = cat
    raw["size"] = raw.get("size") or extract_size(title, desc, params)
    best, score, reasons = best_filter_for_listing(raw, filters)
    raw["filter_id"] = best["id"] if best else None
    raw["score"] = max(0, score)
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
                warnings.append(f"Не удалось загрузить объявление Avito: {url}")
                continue
            junk, reason = is_junk_listing(item, strict_clothing_footwear=False)
            if junk and item.get("price") is None:
                warnings.append(f"Пропущено ({reason}): {url}")
                continue
            item = _finalize(item, filters)
        else:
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
            "category": str(row.get("category", "")),
            "size": str(row.get("size", "")),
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
            "category": row.get("category", ""),
            "size": row.get("size", ""),
        }
        raw = _finalize(raw, filters)
        db.upsert_listing(raw)
        inserted += 1
    return inserted, []


def import_text(text: str, urls: Optional[list[str]] = None) -> tuple[int, list[str]]:
    filters = db.list_filters(only_enabled=True)
    if urls:
        return import_urls(urls, filters)

    text = (text or "").strip()
    if not text:
        return 0, ["Пустой ввод"]

    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if lines and all(l.startswith(("http://", "https://")) for l in lines):
        return import_urls(lines, filters)

    if text.lstrip().startswith(("[", "{")):
        return import_json(text, filters)

    first = text.splitlines()[0].lower()
    if "title" in first and ("price" in first or "url" in first):
        return import_csv(text, filters)

    return import_urls(lines, filters)
