"""
Движок оценки (matching) лотов по фильтру.
Работает по тексту: бренд, ключевые слова, цена, размер, состояние.
В будущем сюда же можно добавить сравнение по фото (image-embedding).
"""
import re

from app.config import BRAND_ALIASES


def _norm(text: str) -> str:
    return (text or "").lower()


def detect_brand(text: str) -> str | None:
    """Определяет каноническое название бренда в тексте (по любому из вариантов написания)."""
    t = _norm(text)
    # Сначала проверяем многословные алиасы (точнее), затем однословные.
    items = sorted(BRAND_ALIASES.items(), key=lambda kv: -len(kv[0]))
    for alias, canonical in items:
        if re.search(r"(?<![a-zа-яё])" + re.escape(alias) + r"(?![a-zа-яё])", t):
            return canonical
    return None


def score_against_filter(listing: dict, f: dict):
    """
    Возвращает (score, reasons, passed):
      score   — итоговые баллы (>=0),
      reasons — список причин,
      passed  — прошёл ли лот фильтр (False, если словил стоп-слово).
    """
    reasons: list[str] = []
    score = 0
    text = _norm(f"{listing.get('title', '')} {listing.get('description', '')}")

    brands = [b.strip().lower() for b in (f.get("brands") or "").split(",") if b.strip()]
    brand_hit = None
    for b in brands:
        if re.search(r"(?<![a-zа-яё])" + re.escape(b) + r"(?![a-zа-яё])", text):
            brand_hit = b
            break
    if brand_hit:
        score += 40
        reasons.append(f"Бренд: {brand_hit}")
    else:
        # Если бренды заданы, а не совпали — сильно снижаем (фильтр про бренд, а его нет)
        if brands:
            score -= 25
            reasons.append("Бренд из фильтра не найден")

    inc = [k.strip().lower() for k in (f.get("include_keywords") or "").split(",") if k.strip()]
    for k in inc:
        if k in text:
            score += 10
            reasons.append(f"Ключевое слово: {k}")

    exc = [k.strip().lower() for k in (f.get("exclude_keywords") or "").split(",") if k.strip()]
    for k in exc:
        if k in text:
            reasons.append(f"Стоп-слово: {k}")
            return 0, reasons, False

    price = listing.get("price") or 0
    maxp = f.get("max_price") or 0
    minp = f.get("min_price") or 0
    if maxp:
        if price and price <= maxp:
            score += 20
            reasons.append(f"Цена ≤ {maxp}")
            if price <= maxp * 0.6:
                score += 20
                reasons.append("Цена значительно ниже порога")
        elif price and price > maxp:
            score -= 30
            reasons.append(f"Цена выше порога ({maxp})")
    if minp and price and price < minp:
        score -= 20
        reasons.append(f"Цена ниже минимума ({minp})")

    size = (f.get("size") or "").strip().lower()
    if size and size in _norm(listing.get("title", "")):
        score += 10
        reasons.append(f"Размер: {size}")

    cond = (f.get("condition") or "any")
    if cond == "new" and ("нов" in text or "new" in text or "nwt" in text):
        score += 5
        reasons.append("Состояние: новое")

    return max(score, 0), reasons, True


def best_filter_for_listing(listing: dict, filters: list[dict]):
    """Находит лучший подходящий фильтр для лота (макс. score среди прошедших)."""
    best = None
    best_score = -1
    best_reasons = []
    for f in filters:
        if not f.get("enabled", 1):
            continue
        s, reasons, passed = score_against_filter(listing, f)
        if passed and s > best_score:
            best_score = s
            best = f
            best_reasons = reasons
    return best, best_score, best_reasons
