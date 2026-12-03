"""
Ручной импорт объявлений Avito / Юлы / Мешка по прямым ссылкам, JSON или CSV.
"""
import csv
import io
import json
from typing import Optional

from app import db
from app.avito import fetch_avito_item
from app.common import price_from_text
from app.config import source_from_url
from app.meshok import fetch_meshok_item
from app.youla import fetch_youla_item
from app.matcher import (
    best_filter_for_listing,
    classify_item_type,
    detect_brand,
    detect_nuances,
    extract_size,
    is_junk_listing,
)


FETCHERS = {
    "avito": (fetch_avito_item, "Avito"),
    "youla": (fetch_youla_item, "Юлы"),
    "meshok": (fetch_meshok_item, "Мешка"),
}


def _source_from_url(url: str) -> str:
    return source_from_url(url)


def fetch_item_any(url: str):
    """Загружает карточку с любой поддерживаемой площадки по домену ссылки."""
    src = source_from_url(url)
    fn = FETCHERS.get(src)
    return fn[0](url) if fn else None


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
    raw["nuances"] = raw.get("nuances") if raw.get("nuances") is not None else detect_nuances(title, desc)
    if not raw.get("images") and raw.get("image_url"):
        raw["images"] = [raw["image_url"]]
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
        src = source_from_url(url)
        if src in FETCHERS:
            fetch_fn, label = FETCHERS[src]
            try:
                item = fetch_fn(url)
            except Exception as e:  # noqa: BLE001
                item = None
                warnings.append(f"Ошибка загрузки {label}: {str(e)[:100]}")
            if not item:
                warnings.append(f"Не удалось загрузить объявление {label}: {url}")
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
                "images": [],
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
        if not isinstance(row, dict):
            continue
        imgs = row.get("images") if isinstance(row.get("images"), list) else []
        img_u = str(row.get("image_url") or (imgs[0] if imgs else ""))
        raw = {
            "source": _source_from_url(str(row.get("url", ""))),
            "external_id": str(row.get("id") or row.get("external_id") or row.get("url", "")),
            "title": str(row.get("title", "")),
            "description": str(row.get("description", "")),
            "params": str(row.get("params", "")),
            "price": price_from_text(row.get("price")) if row.get("price") not in (None, "") else None,
            "url": str(row.get("url", "")),
            "image_url": img_u,
            "images": imgs or ([img_u] if img_u else []),
            "location": str(row.get("location", "")),
            "seller": str(row.get("seller", "")),
            "has_delivery": bool(row.get("has_delivery", False)),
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
    # Автоопределение разделителя (, или ;)
    first_line = text.splitlines()[0] if text.splitlines() else ""
    delim = ";" if first_line.count(";") > first_line.count(",") else ","
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), delimiter=delim)
    inserted = 0
    for row in reader:
        url = row.get("url") or row.get("Ссылка") or row.get("Ссылка Avito") or ""
        title = row.get("title") or row.get("Название") or ""
        price_raw = row.get("price") or row.get("Цена (₽)") or ""
        target_raw = row.get("target_price") or row.get("Ожид. продажа (₽)") or ""
        # Исправление v3.0: «3500.00» больше не превращается в 350000 ₽
        price_val = price_from_text(str(price_raw)) if str(price_raw).strip() else None
        target_val = price_from_text(str(target_raw)) if str(target_raw).strip() else None
        raw = {
            "source": _source_from_url(url),
            "external_id": str(row.get("id") or row.get("ID") or row.get("external_id") or url),
            "title": title,
            "description": row.get("description") or "",
            "price": price_val,
            "target_price": target_val,
            "url": url,
            "image_url": row.get("image_url") or "",
            "location": row.get("location") or row.get("Город") or "",
            "seller": row.get("seller") or row.get("Продавец") or "",
            "posted_at": row.get("posted_at") or "",
            "brand": row.get("brand") or row.get("Бренд") or "",
            "category": row.get("category") or "",
            "size": row.get("size") or row.get("Размер") or "",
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
    if ("title" in first or "название" in first) and ("price" in first or "url" in first or "цена" in first):
        return import_csv(text, filters)

    return import_urls(lines, filters)
