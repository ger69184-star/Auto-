"""
🧾 Достоверность объявления (v5.2): сколько фото на самом деле, не противоречат ли друг другу заголовок,
параметры, описание и фото, нет ли приманки ценой или мошеннических схем.

Итог `check(listing, cfg)`:
    {"score": 0..100, "level": "ok|warn|bad", "reject": bool, "label": "...", "photos": N|None,
     "photos_known": bool, "issues": [{"code", "sev": "hard|soft|info", "pts", "text"}]}

* «hard» — объявление недостоверно само по себе (1 фото, «реальная цена в лс», предоплата на карту,
  ИИ-зрение видит другой бренд или другую вещь) → скрывается сразу.
* «soft» — снижает балл (противоречие размера/состояния/бренда, только каталожные фото, контакты вне площадки);
  при балле ниже порога (по умолчанию 45) объявление тоже скрывается.
* «info» — пояснение без штрафа (например, число фото ещё не проверено).

Фото считаются «подтверждёнными», когда их число известно точно: страница объявления открыта (deep fetch),
площадка сообщила число фото в выдаче (photo_count) или фото осмотрены локально (дубли одного снимка не в счёт).
Если число не подтверждено (Юла/Мешок показывают в выдаче одну обложку), объявление по этому признаку не скрывается.
"""
from __future__ import annotations

import re

from app.config import HIGH_FAKE_RISK_BRANDS

DEFAULT_MIN_PHOTOS = 2
DEFAULT_MIN_SCORE = 45

# ---------------------------------------------------------------------------
# Текстовые признаки
# ---------------------------------------------------------------------------
_PRICE_BAIT_RE = re.compile(
    r"(?:цен[аыу]\s+(?:не\s+актуальн|условн|символическ|для\s+поиск|ненастоящ|не\s+настоящ|не\s+окончательн"
    r"|указан[аы]?\s+(?:не\s*верн|неверн|не\s+та|для\s+поиск|за\s+(?:1|одн))"
    r"|уточняйте|узнавайте|по\s+запросу|в\s+лс|в\s+личк|в\s+личных|в\s+сообщени|договорн\w*\s+в\s+лс)"
    r"|реальн\w*\s+цен|настоящ\w*\s+цен|точн\w*\s+цен\w*\s+(?:в\s+лс|в\s+личк|по\s+запрос|уточн)"
    r"|только\s+обмен|цен[аы]\s+за\s+(?:1|одн[уа])\s+(?:шт|ед|вещ|кроссов|ботин|пар[уы]?\b))"
)
_FOREIGN_PHOTO_RE = re.compile(
    r"(?:фото|фотк\w*|фотографи\w*|снимк\w*)\s+(?:не\s+мо[иё]|не\s+наш|из\s+интернет|с\s+сайта|взят\w*\s+(?:из|с)"
    r"|для\s+примера|для\s+наглядност|с\s+офиц\w*\s+сайт|из\s+каталог|с\s+пои?зон|не\s+реальн)"
)
_SOLD_TITLE_RE = re.compile(r"(?<![а-яё])(?:продан[оаы]?|нет\s+в\s+наличии|резерв|забронирован[оаы]?)(?![а-яё])")
_NOT_IN_STOCK_RE = re.compile(r"(?<![а-яё])нет\s+в\s+наличии(?![а-яё])")
_PREPAY_RE = re.compile(r"(?<![а-яё])предоплат\w*")
# v5.9: «скину фото как на картинке» — не оплата на карту (раньше «на карт» ловило «картинку», а «кин» — середину слов)
_CARD_PAY_RE = re.compile(
    r"(?<![а-яё])(?:оплат\w*|перевод\w*|скин\w*|кин\w*)\s+(?:\S+\s+)?"
    r"(?:на\s+карт(?!инк|очк\w*\s+авито)|по\s+номеру\s+карт|на\s+сбер|на\s+тинькоф)"
    r"|(?<![а-яё])на\s+карту\s+(?:сбер|тинькоф|альфа|втб)"
)
_CONTACT_RE = re.compile(
    r"(?:t\.me/|wa\.me/|(?<![а-яёa-z])(?:телеграм\w*|телеге|тг\s*:|whats\s?app|ватсап\w*|вотсап\w*|вацап\w*"
    r"|telegram|viber|вайбер\w*|инст[аы]?\s*:|instagram)(?![а-яёa-z]))"
)
_NEG_BEFORE_RE = re.compile(r"(?<![а-яё])(?:без|не|ни\s+разу\s+не|никогда\s+не|нет|не\s+нужн\w*|не\s+беру|отсутству\w*)\s*$")
# отрицание ПОСЛЕ слова в той же фразе: «пятен, дыр нет», «предоплата не нужна», «затяжки отсутствуют»
_NEG_AFTER_RE = re.compile(r"^[^.!?;\n]{0,28}?(?<![а-яё])(?:нет|отсутству\w*|не\s+нужн\w*|не\s+требу\w*|не\s+беру)(?![а-яё])")

_NEW_CLAIM_RE = re.compile(r"(?<![а-яё])нов(?:ый|ая|ое|ые|ую)(?![а-яё])")
_LIKE_NEW_RE = re.compile(r"(?:как|почти|практически|в)\s+нов\w*")
_WITH_TAG_RE = re.compile(r"(?<![а-яё])(?:с\s+бирк\w*|с\s+этикетк\w*|бирк\w*\s+не\s+срезан\w*|новое\s+с\s+бирк)")
_WEAR_RE = re.compile(r"(?<![а-яё])(?:носил\w*|ношен\w*|следы\s+носки|б/у|потерт\w*|потёрт\w*|катышк\w*|затяжк\w*)")
_DEFECT_RE = re.compile(r"(?<![а-яё])(?:пятн\w*|пятен|дырк\w*|дыр[аы]?(?![а-яё])|порван\w*|прожж\w*|зацепк\w*)")

_NEXT_KEY = r"(?=\s+[А-ЯЁA-Z][а-яёa-z]+(?:\s[а-яё]+){0,2}\s*:|\s*[·;|]|$)"
_PARAM_BRAND_RE = re.compile(r"[Бб]ренд\s*:?\s*(.+?)" + _NEXT_KEY)
_PARAM_SIZE_RE = re.compile(r"[Рр]азмер\s*:?\s*(.+?)" + _NEXT_KEY)
_PARAM_STATE_RE = re.compile(r"[Сс]остояние\s*:?\s*(.+?)" + _NEXT_KEY)
_NO_BRAND_VALUES = ("другой", "другое", "другие", "нет бренда", "без бренда", "noname", "no name", "неизвестн", "не указан")
# суббренды/линейки, которые не противоречат «родителю»
_BRAND_FAMILY = (
    {"Nike", "Jordan", "Nike ACG", "Nike SB"},
    {"Adidas", "Yeezy", "Y-3"},
    {"Ralph Lauren", "Polo Ralph Lauren"},
    {"Carhartt", "Carhartt WIP"},
    {"Comme des Garcons", "CDG Play"},
    {"Yohji Yamamoto", "Y-3"},
    {"Maison Margiela", "MM6"},
    {"Hugo Boss", "Boss", "Hugo"},
    {"Tommy Hilfiger", "Tommy Jeans"},
    {"Calvin Klein", "Calvin Klein Jeans"},
)


def _num(v) -> int:
    """Число из ответа ИИ/базы: 85, «85», «85%», 0.85 → 85; мусор → 0 (раньше «85%» роняло проверку)."""
    from app import ai_json

    try:
        return int(ai_json.confidence(v, default=0))
    except Exception:  # noqa: BLE001
        return 0


def _neg_hits(rx: re.Pattern, text: str) -> list[str]:
    """Совпадения без отрицания перед ними («без предоплаты», «ни разу не носил» не считаются)."""
    out = []
    for m in rx.finditer(text):
        before = text[max(0, m.start() - 22):m.start()]
        if _NEG_BEFORE_RE.search(before) or _NEG_AFTER_RE.search(text[m.end():m.end() + 40]):
            continue
        out.append(m.group(0))
    return out


def _param(rx: re.Pattern, params: str) -> str:
    m = rx.search(params or "")
    return m.group(1).strip(" .,:") if m else ""


def _related(a: str, b: str) -> bool:
    if not a or not b or a == b:
        return True
    la, lb = a.lower(), b.lower()
    if la in lb or lb in la or la.split()[0] == lb.split()[0]:
        return True
    return any(a in fam and b in fam for fam in _BRAND_FAMILY)


def _brand_of(text: str) -> str:
    from app.matcher import detect_brand

    return detect_brand(text) or text


def _letter_gap(a: dict, b: dict) -> float | None:
    from app.sizes import LETTERS

    if a.get("eu_num") and b.get("eu_num"):
        return abs(float(a["eu_num"]) - float(b["eu_num"]))
    la, lb = a.get("letters") or [a.get("letter")], b.get("letters") or [b.get("letter")]
    la = [x for x in la if x in LETTERS]
    lb = [x for x in lb if x in LETTERS]
    if not la or not lb:
        return None
    return float(min(abs(LETTERS.index(x) - LETTERS.index(y)) for x in la for y in lb))


def _size_conflict(s1: str, s2: str, category: str, brand: str) -> bool:
    from app.sizes import normalize_size

    if not s1 or not s2:
        return False
    a = normalize_size(s1, category, brand)
    b = normalize_size(s2, category, brand)
    gap = _letter_gap(a, b)
    if gap is None:
        return False
    return gap >= (1.5 if (a.get("eu_num") and b.get("eu_num")) else 2)


# ---------------------------------------------------------------------------
# Фото
# ---------------------------------------------------------------------------
def photo_facts(listing: dict) -> tuple[int | None, bool, str]:
    """
    (сколько разных фото у объявления, известно ли это точно, пояснение).
    Точно: страница открыта (deep fetch), площадка сообщила число фото, или фото осмотрены локально.
    """
    imgs = listing.get("images") if isinstance(listing.get("images"), list) else []
    n_imgs = len([u for u in imgs if u])
    try:
        pc = int(listing.get("photo_count")) if listing.get("photo_count") not in (None, "") else -1
    except (TypeError, ValueError):
        pc = -1
    vis = listing.get("vision") if isinstance(listing.get("vision"), dict) else {}
    loc = vis.get("local") if isinstance(vis.get("local"), dict) else None
    if not loc and isinstance(listing.get("vision_local"), dict):
        loc = listing["vision_local"]
    loc = loc or {}

    known = False
    count: int | None = None
    n_loc0 = int(loc.get("photos") or 0)
    if listing.get("deep_fetched") and pc > 0:
        count, known = max(n_imgs, pc), True
    elif listing.get("deep_fetched") and n_imgs >= 1 and n_loc0 >= 1:
        # старые догруженные лоты (до v5.2 без счётчика): фото со страницы уже осмотрены локально
        count, known = n_imgs, True
    elif pc > 0:
        count, known = max(pc, n_imgs), True
    elif n_imgs >= 2:
        count, known = n_imgs, True  # в выдаче уже видно ≥ 2 фото — порог в 2 фото точно пройден
    else:
        count = n_imgs or None  # одна обложка выдачи (или ни одной) — число фото ещё не проверено
    why = ""
    n_loc = int(loc.get("photos") or 0)
    uniq = int(loc.get("unique") or n_loc)
    if n_loc >= 2 and uniq < n_loc:
        # одинаковые снимки (одно фото, залитое несколько раз) не считаем; неосмотренные — считаем разными
        rest = max(0, (count or 0) - n_loc)
        eff = uniq + rest
        if count is None or eff < count:
            why = f"{n_loc} фото, но разных снимков {uniq}"
            count, known = eff, True
    elif n_loc >= 1 and count is None:
        count, known = n_loc, False
    return count, known, why


# ---------------------------------------------------------------------------
# Итоговая проверка
# ---------------------------------------------------------------------------
def settings_of(cfg: dict | None) -> tuple[bool, int, int]:
    cfg = cfg or {}
    enabled = bool(cfg.get("cred_enabled", True))
    try:
        min_photos = max(1, min(5, int(cfg.get("min_photos", DEFAULT_MIN_PHOTOS))))
    except (TypeError, ValueError):
        min_photos = DEFAULT_MIN_PHOTOS
    try:
        min_score = max(0, min(90, int(cfg.get("cred_min_score", DEFAULT_MIN_SCORE))))
    except (TypeError, ValueError):
        min_score = DEFAULT_MIN_SCORE
    return enabled, min_photos, min_score


def check(listing: dict, cfg: dict | None = None, brand: str = "", category: str = "") -> dict:
    enabled, min_photos, min_score = settings_of(cfg)
    vision_hard = "hard" if bool((cfg or {}).get("vision_ai_hide", True)) else "soft"
    title = str(listing.get("title") or "")
    desc = str(listing.get("description") or "")
    params = str(listing.get("params") or "")
    brand = brand or str(listing.get("brand") or "")
    category = category or str(listing.get("category") or "")
    t_low = title.lower().replace("ё", "е")
    d_low = desc.lower().replace("ё", "е")
    text = f"{t_low} \n {d_low}"
    issues: list[dict] = []

    def add(code: str, sev: str, pts: int, msg: str) -> None:
        if not any(i["code"] == code for i in issues):
            issues.append({"code": code, "sev": sev, "pts": pts, "text": msg})

    # --- 📷 фото ---
    count, known, why = photo_facts(listing)
    if count is not None and known and count < min_photos:
        add("few_photos", "hard", 100, f"📷 {why or ('всего ' + str(count) + ' фото')} — нужно хотя бы {min_photos}: "
            "по одному снимку подлинность и состояние не проверить")
    elif count is not None and count < min_photos and not known:
        add("photos_unverified", "info", 0, "📷 в выдаче видна одна обложка — число фото проверится при открытии объявления")

    # --- 💸 приманка ценой, проданное, чужие фото ---
    bait = _PRICE_BAIT_RE.search(text)
    if bait:
        add("price_bait", "hard", 100, f"💸 цена не настоящая: «{bait.group(0)}»")
    if _SOLD_TITLE_RE.search(t_low):
        add("sold", "hard", 100, "🚫 в заголовке «продано / резерв / нет в наличии»")
    elif _NOT_IN_STOCK_RE.search(d_low):
        add("not_in_stock", "soft", 30, "🚫 в описании «нет в наличии»")
    fp = _FOREIGN_PHOTO_RE.search(text)
    if fp:
        add("foreign_photo_text", "hard", 100, f"📷 продавец сам пишет, что фото не его: «{fp.group(0)}»")

    # --- 🕵️ мошеннические схемы ---
    prepay = _neg_hits(_PREPAY_RE, text)
    card = _CARD_PAY_RE.search(text)
    contact = _CONTACT_RE.search(text)
    if card:
        add("card_pay", "hard", 100, f"🕵️ оплата переводом на карту: «{card.group(0)}» — мимо безопасной сделки")
    elif prepay and contact:
        add("prepay", "hard", 100, "🕵️ предоплата + общение вне площадки — классическая схема обмана")
    elif prepay:
        add("prepay", "soft", 35, "🕵️ просит предоплату — безопаснее Авито Доставка с оплатой при получении")
    if contact:
        add("contact_out", "soft", 30, f"🕵️ зовёт общаться вне площадки («{contact.group(0)}»)")

    # --- 🔀 противоречия ---
    p_brand_raw = _param(_PARAM_BRAND_RE, params)
    if p_brand_raw:
        from app.matcher import detect_brand

        p_low = p_brand_raw.lower()
        t_brand = detect_brand(title) or brand
        if any(v in p_low for v in _NO_BRAND_VALUES):
            if t_brand and t_brand in HIGH_FAKE_RISK_BRANDS:
                add("brand_param", "soft", 20, f"🔀 в заголовке {t_brand}, а в параметрах «{p_brand_raw}»")
        else:
            p_brand = detect_brand(p_brand_raw) or p_brand_raw
            if t_brand and not _related(p_brand, t_brand):
                add("brand_conflict", "soft", 35, f"🔀 в заголовке {t_brand}, а в параметрах бренд «{p_brand_raw}»")

    p_state = _param(_PARAM_STATE_RE, params).lower()
    claims_tag = bool(_WITH_TAG_RE.search(text)) or "с бирк" in p_state
    claims_new = claims_tag or p_state.startswith("нов") or (
        bool(_NEW_CLAIM_RE.search(t_low)) and not _LIKE_NEW_RE.search(t_low))
    if claims_new:
        defects = _neg_hits(_DEFECT_RE, d_low)
        wear = _neg_hits(_WEAR_RE, d_low)
        if defects:
            add("cond_conflict", "soft", 25, f"🔀 заявлено «новое», а в описании «{defects[0]}»")
        elif wear and claims_tag:
            add("cond_conflict", "soft", 20, f"🔀 заявлено «новое с биркой», а в описании «{wear[0]}»")

    p_size = _param(_PARAM_SIZE_RE, params)
    if p_size:
        from app.matcher import extract_size

        t_size = extract_size(title)
        if t_size and _size_conflict(t_size, p_size, category, brand):
            add("size_conflict", "soft", 20, f"🔀 размер в заголовке {t_size}, а в параметрах {p_size}")

    # --- 👁️ фото: локальный осмотр ---
    vis = listing.get("vision") if isinstance(listing.get("vision"), dict) else {}
    loc = vis.get("local") if isinstance(vis.get("local"), dict) else (listing.get("vision_local") or {})
    if isinstance(loc, dict):
        n_loc = int(loc.get("photos") or 0)
        if n_loc >= 2 and int(loc.get("studio") or 0) >= n_loc:
            add("all_catalog", "soft", 25, f"👁️ все {n_loc} фото каталожные — самой вещи у продавца не видно")
        if loc.get("foreign"):
            add("stolen_photo", "soft", 35,
                f"👁️ этот же снимок у другого продавца («{str(loc['foreign'][0].get('title') or '')[:40]}»)")
        small = max(int(loc.get("lowres") or 0), int(loc.get("blurry") or 0))
        uniq = int(loc.get("unique") or n_loc)
        if uniq >= 2 and small >= uniq:
            add("blurry", "soft", 15, "👁️ все фото мелкие или размытые — деталей не разглядеть")

    # --- 👁️ ИИ-зрение ---
    vai = vis.get("ai") if isinstance(vis.get("ai"), dict) else {}
    if vai and not vai.get("error") and vai.get("verdict"):
        conf = _num(vai.get("confidence"))
        other = str(vai.get("brand_seen") or "").strip()
        if vai.get("brand_match") == "no" and not (other and brand and _related(_brand_of(other), brand)):
            msg = f"👁️ ИИ-зрение: на фото {('бренд ' + other) if other else 'другой бренд'}, а заявлен {brand or 'другой'}"
            strong = bool(other or conf >= 60) and vision_hard == "hard"
            add("vision_brand", "hard" if strong else "soft", 100 if strong else 35, msg)
        if vai.get("item_match") == "no":
            seen = str(vai.get("item") or "").strip()
            msg = "👁️ ИИ-зрение: на фото не та вещь, что в заголовке" + (f" ({seen[:60]})" if seen else "")
            strong = conf >= 50 and vision_hard == "hard"
            add("vision_item", "hard" if strong else "soft", 100 if strong else 35, msg)
        if vai.get("same_item") == "no":
            add("vision_mixed", "soft", 30, "👁️ ИИ-зрение: на фото разные вещи — непонятно, что продаётся")
        if vai.get("stock_photos") is True:
            add("vision_stock", "soft", 25, "👁️ ИИ-зрение: фото из интернета / каталога, а не снимки продавца")
        tag_size = str(vai.get("size_on_tag") or "").strip()
        lst_size = str(listing.get("size") or p_size or "")
        if tag_size and lst_size and _size_conflict(tag_size, lst_size, category, brand):
            add("vision_size", "soft", 25, f"👁️ ИИ-зрение: на бирке размер {tag_size}, а в объявлении {lst_size}")
        vc = vai.get("condition_score")
        if isinstance(vc, (int, float)) and claims_new and 0 < vc <= 6:
            add("vision_cond", "soft", 20, f"👁️ ИИ-зрение: состояние по фото {vc}/10, а заявлено «новое»")

    hard = [i for i in issues if i["sev"] == "hard"]
    score = max(0, 100 - sum(i["pts"] for i in issues if i["sev"] == "soft"))
    if hard:
        score = min(score, 15)
    reject = enabled and (bool(hard) or score < min_score)
    level = "bad" if (hard or score < min_score) else ("warn" if score < 80 else "ok")
    label = {"ok": f"🧾 Достоверно {score}/100", "warn": f"🧾 Есть вопросы {score}/100",
             "bad": f"🧾 Недостоверно {score}/100"}[level]
    issues.sort(key=lambda i: (i["sev"] != "hard", i["sev"] == "info", -i["pts"]))
    return {"score": score, "level": level, "reject": reject, "label": label, "photos": count, "photos_known": known,
            "issues": issues, "enabled": enabled}


SHORT = {
    "few_photos": "мало фото", "price_bait": "цена-приманка («в лс»)", "sold": "продано / резерв",
    "foreign_photo_text": "«фото не мои»", "card_pay": "оплата на карту", "prepay": "предоплата",
    "vision_brand": "ИИ-зрение: другой бренд", "vision_item": "ИИ-зрение: другая вещь",
}


def short(cred: dict) -> str:
    """Причина для группировки в отчёте скана: «недостоверно: мало фото»."""
    for i in cred.get("issues") or []:
        if i["sev"] == "hard":
            return "недостоверно: " + SHORT.get(i["code"], i["code"])
    return "недостоверно: низкий балл доверия"


def reason(cred: dict) -> str:
    """Короткая причина отсева для журнала скана."""
    for i in cred.get("issues") or []:
        if i["sev"] == "hard":
            return i["text"]
    bad = [i for i in cred.get("issues") or [] if i["sev"] == "soft"]
    return f"балл {cred.get('score')}: " + "; ".join(i["text"] for i in bad[:2]) if bad else "недостоверно"
