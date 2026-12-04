"""
v4.0: авто-перевод размеров в единую сетку.

Одежда → буквенная сетка XS…4XL (RU/IT 44–58, Lacoste 2–8, японская 0–5 / WTAPS 01–04, джинсы W28–W40,
«S/P», «M/M», «L/G», «XL/TG», «48 (M)»). Обувь → EU с шагом 0.5 (EU как есть, см стельки → EU, US/UK → EU).

normalize_size(raw, category, brand, title) -> {"letter": "M", "eu": "", "label": "M · RU 48", "kind": "clothing"}
"""
from __future__ import annotations

import re

LETTERS = ("XXS", "XS", "S", "M", "L", "XL", "XXL", "3XL", "4XL")
SHOE_EU_RANGE = (34.0, 49.0)

# RU / IT / EU мужская сетка одежды (44 = XS … 58 = 4XL); нечётные — «между»
RU_TO_LETTER = {
    40: "XXS", 42: "XS", 44: "XS", 46: "S", 48: "M", 50: "L", 52: "XL", 54: "XXL", 56: "3XL", 58: "4XL", 60: "4XL",
}
LACOSTE = {1: "XXS", 2: "XS", 3: "S", 4: "M", 5: "L", 6: "XL", 7: "XXL", 8: "3XL", 9: "4XL"}
JP_NUM = {0: "XS", 1: "S", 2: "M", 3: "L", 4: "XL", 5: "XXL"}
JP_BRANDS = {
    "Visvim", "Kapital", "Neighborhood", "WTAPS", "Undercover", "Comme des Garcons", "Comme des Garcons Homme",
    "Junya Watanabe", "Sacai", "Issey Miyake", "Homme Plisse Issey Miyake", "Yohji Yamamoto", "Number (N)ine",
    "Needles", "Engineered Garments", "Auralee", "Porter Classic", "Hysteric Glamour", "A Bathing Ape", "BAPE",
    "Human Made", "Kolor", "Nanamica", "And Wander", "Snow Peak", "Uniqlo", "Beams", "Orslow", "Kith",
}
WAIST_TO_LETTER = {
    27: "XS", 28: "XS", 29: "S", 30: "S", 31: "M", 32: "M", 33: "L", 34: "L", 35: "XL", 36: "XL", 38: "XXL", 40: "3XL", 42: "4XL",
}
# Мужская сетка Nike/Jordan US → EU (самая частая на ресейле)
US_TO_EU = {
    4: 36, 4.5: 36.5, 5: 37.5, 5.5: 38, 6: 38.5, 6.5: 39, 7: 40, 7.5: 40.5, 8: 41, 8.5: 42, 9: 42.5, 9.5: 43,
    10: 44, 10.5: 44.5, 11: 45, 11.5: 45.5, 12: 46, 12.5: 47, 13: 47.5, 14: 48.5, 15: 49.5,
}
_LETTER_ALIASES = {
    "2XS": "XXS", "XXS": "XXS", "XS": "XS", "S": "S", "M": "M", "L": "L", "XL": "XL", "XXL": "XXL", "2XL": "XXL",
    "XXXL": "3XL", "3XL": "3XL", "XXXXL": "4XL", "4XL": "4XL",
}
_LETTER_RE = re.compile(r"(?<![A-Z0-9])(XXXXL|XXXL|4XL|3XL|2XL|XXL|2XS|XXS|XL|XS|S|M|L)(?![A-Z0-9])")
_SLASH_US_RE = re.compile(r"(?<![A-Z0-9])(XXL|XL|L|M|S|XS)\s*/\s*(?:P|M|G|TG|EG|XG|CH|XP|XXG)(?![A-Z])")
_CM_RE = re.compile(r"(?<![\d.,])(2[0-9]|3[0-2])(?:[.,](\d))?\s*(?:см|cm|сантиметр)", re.IGNORECASE)
_US_RE = re.compile(r"(?:\bus\s*m?\s*|(?<![\d.,])(?=\d{1,2}(?:[.,]5)?\s*us\b))(\d{1,2}(?:[.,]5)?)(?:\s*us\b)?", re.IGNORECASE)
_UK_RE = re.compile(r"\buk\s*(\d{1,2}(?:[.,]5)?)\b|(?<![\d.,])(\d{1,2}(?:[.,]5)?)\s*uk\b", re.IGNORECASE)
_EU_RE = re.compile(r"(?<![\d.,])(3[4-9]|4[0-9])(?:[.,](5|33|66|67|3|6))?(?:\s*(?:eu|eur|ru|размер|р-р|р\.))?(?![\d])", re.IGNORECASE)
_WAIST_RE = re.compile(r"\bw\s*(2[6-9]|3[0-9]|4[0-2])\b|\b(2[6-9]|3[0-9]|4[0-2])\s*/\s*(?:2[6-9]|3[0-6])\b", re.IGNORECASE)
_RU_NUM_RE = re.compile(r"(?<![\d.,])(4[0-9]|5[0-9]|60)(?![\d.,])")
_SMALL_NUM_RE = re.compile(r"^(?:size\s*|размер\s*|р-р\s*)?0?([0-9])$", re.IGNORECASE)


def _round_half(x: float) -> float:
    return round(x * 2) / 2


def _fmt_eu(x: float) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".") + " EU"


def cm_to_eu(cm: float) -> float:
    """Длина стопы/стельки в см → EU (≈ (см + 1.5) × 1.5, как у Nike/Adidas)."""
    return _round_half((cm + 1.5) * 1.5)


def us_to_eu(us: float) -> float:
    if us in US_TO_EU:
        return float(US_TO_EU[us])
    return _round_half(us + 33)


def uk_to_eu(uk: float) -> float:
    return _round_half(uk * 1.27 + 31.9)


def ru_to_letter(n: int) -> str:
    if n in RU_TO_LETTER:
        return RU_TO_LETTER[n]
    if n % 2 and (n - 1) in RU_TO_LETTER:  # 49 → между M и L: берём меньший
        return RU_TO_LETTER[n - 1]
    return ""


def _empty(kind: str = "") -> dict:
    return {"letter": "", "eu": "", "label": "", "kind": kind, "letters": []}


def normalize_shoe(raw: str) -> dict:
    s = (raw or "").strip()
    if not s:
        return _empty("footwear")
    low = s.lower().replace(",", ".")
    eu: float | None = None
    src = ""
    m = _CM_RE.search(low)
    if m:
        cm = float(m.group(1) + ("." + m.group(2) if m.group(2) else ""))
        eu, src = cm_to_eu(cm), f"{cm:g} см"
    if eu is None:
        m = _UK_RE.search(low)
        if m:
            uk = float((m.group(1) or m.group(2)))
            if 2 <= uk <= 15:
                eu, src = uk_to_eu(uk), f"UK {uk:g}"
    if eu is None and "us" in low:
        m = _US_RE.search(low)
        if m:
            us = float(m.group(1))
            if 3 <= us <= 16:
                eu, src = us_to_eu(us), f"US {us:g}"
    if eu is None:
        m = re.search(r"(?<![\d.])(3[4-9]|4[0-9])\s+([12])/3(?!\d)", low)  # Adidas «44 2/3»
        if m:
            eu = _round_half(float(m.group(1)) + int(m.group(2)) / 3)
    if eu is None:
        m = _EU_RE.search(low)
        if m:
            frac = m.group(2) or ""
            val = float(m.group(1)) + (0.5 if frac in ("5", "33", "3", "66", "67", "6") else 0.0)
            eu = _round_half(val)
    if eu is None or not (SHOE_EU_RANGE[0] <= eu <= SHOE_EU_RANGE[1]):
        return _empty("footwear")
    label = _fmt_eu(eu) + (f" · {src}" if src else "")
    return {"letter": "", "eu": _fmt_eu(eu), "eu_num": eu, "label": label, "kind": "footwear", "letters": []}


def normalize_clothing(raw: str, brand: str = "") -> dict:
    s = (raw or "").strip()
    if not s:
        return _empty("clothing")
    up = s.upper().replace("Х", "X").replace("С", "S").replace("М", "M").replace("Л", "L")  # кириллица-двойники
    letters: list[str] = []
    src = ""
    m = _SLASH_US_RE.search(up)
    if m:
        letters = [_LETTER_ALIASES[m.group(1)]]
        src = s
    if not letters:
        found = [_LETTER_ALIASES[x] for x in _LETTER_RE.findall(up)]
        for x in found:
            if x not in letters:
                letters.append(x)
    if not letters:
        m = _WAIST_RE.search(s)
        if m:
            w = int(m.group(1) or m.group(2))
            if w in WAIST_TO_LETTER:
                letters, src = [WAIST_TO_LETTER[w]], f"W{w}"
    if not letters:
        m = _SMALL_NUM_RE.match(s.strip())
        if m:
            n = int(m.group(1))
            if brand and brand.lower().startswith("lacoste") and n in LACOSTE:
                letters, src = [LACOSTE[n]], f"Lacoste {n}"
            elif brand in JP_BRANDS and n in JP_NUM:
                letters, src = [JP_NUM[n]], f"JP {n}"
            elif n in JP_NUM and brand in ("WTAPS", "Neighborhood"):
                letters, src = [JP_NUM[n]], f"0{n}"
    if not letters:
        nums = [int(x) for x in _RU_NUM_RE.findall(s)]
        for n in nums:
            let = ru_to_letter(n)
            if let and let not in letters:
                letters.append(let)
        if letters:
            src = "RU " + "-".join(str(n) for n in nums[:2])
    if not letters:
        return _empty("clothing")
    letters.sort(key=LETTERS.index)
    main = letters[0]
    label = "/".join(letters[:2]) + (f" · {src}" if src and src.upper() not in ("/".join(letters[:2]),) else "")
    return {"letter": main, "eu": "", "label": label, "kind": "clothing", "letters": letters[:3]}


def normalize_size(raw: str, category: str = "", brand: str = "", title: str = "") -> dict:
    """Единая точка входа: тип вещи определяет сетку; если тип неизвестен — пробуем обувь, затем одежду."""
    raw = (raw or "").strip()
    if not raw:
        return _empty(category)
    if category == "footwear":
        return normalize_shoe(raw)
    if category == "clothing":
        return normalize_clothing(raw, brand)
    shoe = normalize_shoe(raw)
    if shoe["eu"] and not _LETTER_RE.search(raw.upper()):
        return shoe
    return normalize_clothing(raw, brand)


def size_matches(wanted: str, norm: dict) -> bool | None:
    """
    Подходит ли нормализованный размер вещи под запрос пользователя («M», «48», «42.5», «L,XL», «43 EU»).
    None — у вещи размер не распознан (решение принимает вызывающий код).
    """
    if not norm or not (norm.get("letter") or norm.get("eu")):
        return None
    parts = [p.strip() for p in re.split(r"[,;]+|\s{2,}", wanted or "") if p.strip()]
    if not parts:
        return True
    for p in parts:
        if norm.get("kind") == "footwear" and norm.get("eu_num"):
            w = normalize_shoe(p if re.search(r"[a-zа-я]", p, re.IGNORECASE) else f"{p} eu")
            if w.get("eu_num") and abs(w["eu_num"] - norm["eu_num"]) <= 0.5:
                return True
        else:
            w = normalize_clothing(p)
            if w.get("letter") and w["letter"] in (norm.get("letters") or [norm.get("letter")]):
                return True
    return False


FEED_SIZE_OPTIONS = {
    "clothing": list(LETTERS[1:8]),
    "footwear": [f"{x:g}" for x in [36, 37, 38, 39, 40, 41, 42, 42.5, 43, 44, 44.5, 45, 46, 47]],
}
