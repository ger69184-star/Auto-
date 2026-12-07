"""
v5.3 · 👁 Слепая охота (по желанию).

Широкие запросы БЕЗ бренда («худи оверсайз плотное», «джинсы клеш черные» …), Avito «сначала новые» (s=104),
потолок цены 6000 ₽. Продавец не знает, что у него Rick Owens или Margiela, — бренд в объявлении не указан, и поиск
по бренду такую вещь не находит. Кандидатов (вещи без распознанного бренда, ≥ 2 фото) смотрит vision-модель
(Ollama qwen3-vl:8b / любой OpenAI-совместимый сервер из Настроек → 👁️ ИИ-зрение). Ответ «ДА» — лот попадает в ленту
с бейджем «👁 Находка ИИ» и догадкой модели о бренде/стиле.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from collections import OrderedDict

from app.config import BLIND_HUNT_MAX_PRICE, BLIND_HUNT_QUERIES

log = logging.getLogger("blind_hunt")

# Формулировка из ТЗ + просьба ответить JSON-ом (Ollama с format=json и ProxyAPI с json_object иначе ломают ответ).
BLIND_PROMPT = (
    "Определи, является ли вещь на фото дизайнерским архивом, люксом или редким стритвиром "
    "(оцени крой, фурнитуру, бирки, силуэт). Ответь кратко: ДА/НЕТ и предполагаемый бренд/стиль.\n"
    "Обычный масс-маркет (Zara, H&M, Bershka, Gloria Jeans, noname с рынка) — это НЕТ. Если не уверен — НЕТ.\n"
    'Верни ТОЛЬКО JSON: {"answer": "ДА" или "НЕТ", "brand": "предполагаемый бренд или пусто", '
    '"style": "стиль/линейка в 2–5 словах", "confidence": число 0–100}'
)

DEFAULT_LIMIT = 8        # vision-запросов за один прогон (локальная модель отвечает 10–40 с на лот)
DEFAULT_PHOTOS = 3       # фото на лот: общий вид + 2 детали — бирки/фурнитура
MIN_CONFIDENCE = 55      # «ДА» с меньшей уверенностью не берём

_YES_RE = re.compile(r"^\W*(?:да|yes)(?![а-яa-z])", re.I)
_NO_RE = re.compile(r"^\W*(?:нет|no)(?![а-яa-z])", re.I)

# Кэш ответов модели: один и тот же лот при следующем прогоне не отправляем повторно
_CACHE: OrderedDict[str, dict] = OrderedDict()
_CACHE_MAX = 3000
_LOCK = threading.Lock()


def queries(cfg: dict | None = None) -> list[str]:
    raw = str((cfg or {}).get("blind_queries") or "").strip()
    qs = [q.strip() for q in re.split(r"[,;\n]", raw) if q.strip()] if raw else list(BLIND_HUNT_QUERIES)
    return qs[:6]


def max_price(cfg: dict | None = None) -> int:
    try:
        v = int((cfg or {}).get("blind_max_price") or BLIND_HUNT_MAX_PRICE)
    except (TypeError, ValueError):
        v = BLIND_HUNT_MAX_PRICE
    return max(500, min(100_000, v))


def _key(item: dict) -> str:
    return f"{item.get('source') or 'avito'}:{item.get('external_id') or item.get('url') or ''}"


def candidates(items: list[dict], cfg: dict | None = None, limit: int | None = None) -> list[dict]:
    """
    Кого показать модели: вещи без распознанного бренда (бренд в названии — это обычный поиск, а не «слепая»
    находка), с ценой не выше потолка и минимум 2 фото (одно фото не оценить, к тому же это признак фейка/кидалова).
    Свежие — первыми (выдача уже «сначала новые»), уже спрошенные — пропускаем.
    """
    cfg = cfg or {}
    cap = max_price(cfg)
    lim = DEFAULT_LIMIT if limit is None else max(0, int(limit))
    out: list[dict] = []
    for it in items:
        if len(out) >= lim:
            break
        if (it.get("brand") or "").strip():
            continue
        price = it.get("price") or 0
        if not price or price > cap:
            continue
        imgs = it.get("images") if isinstance(it.get("images"), list) else []
        if len([u for u in imgs if u]) < 2:
            continue
        if it.get("category") not in ("clothing", "footwear"):
            continue
        with _LOCK:
            if _key(it) in _CACHE:
                continue
        out.append(it)
    return out


def parse_answer(text: str) -> dict:
    """Ответ модели (JSON или свободный текст «ДА, Rick Owens — авангард») → {yes, brand, style, confidence}."""
    t = (text or "").strip()
    data: dict | None = None
    if t:
        m = re.search(r"\{.*\}", t, re.S)
        if m:
            try:
                data = json.loads(m.group(0))
            except (TypeError, ValueError):
                data = None
    if isinstance(data, dict):
        ans = str(data.get("answer") or data.get("ответ") or data.get("verdict") or "").strip()
        yes = bool(_YES_RE.search(ans)) or ans.lower() in ("true", "1")
        try:
            conf = int(float(data.get("confidence") or (70 if yes else 0)))
        except (TypeError, ValueError):
            conf = 70 if yes else 0
        brand = str(data.get("brand") or data.get("бренд") or "").strip()[:60]
        style = str(data.get("style") or data.get("стиль") or "").strip()[:80]
        return {"yes": yes, "brand": brand, "style": style, "confidence": max(0, min(100, conf))}
    if _NO_RE.search(t) or not t:
        return {"yes": False, "brand": "", "style": "", "confidence": 0}
    yes = bool(_YES_RE.search(t))
    rest = re.sub(r"^\W*(?:да|yes)\W*", "", t, flags=re.I).strip()
    return {"yes": yes, "brand": "", "style": rest[:80], "confidence": 70 if yes else 0}


def guess_label(res: dict) -> str:
    parts = [x for x in (res.get("brand"), res.get("style")) if x]
    return " — ".join(parts) if parts else "дизайнерская вещь"


def ask(item: dict, cfg: dict, timeout: int = 90) -> dict:
    """Один лот → vision-модель. Ошибки сети/модели не роняют прогон: {"yes": False, "error": "..."}."""
    from app import vision_ai

    imgs = [u for u in (item.get("images") or []) if u][: max(1, int(cfg.get("blind_photos") or DEFAULT_PHOTOS))]
    try:
        b64 = [b for _i, b in vision_ai._download(imgs)]
        if not b64:
            return {"yes": False, "brand": "", "style": "", "confidence": 0, "error": "фото не загрузились"}
        title = (item.get("title") or "").strip()[:120]
        prompt = BLIND_PROMPT + (f"\nНазвание объявления: «{title}»" if title else "")
        text = vision_ai.call_model(b64, prompt, cfg, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return {"yes": False, "brand": "", "style": "", "confidence": 0, "error": str(e)[:160]}
    res = parse_answer(text)
    res["raw"] = (text or "")[:300]
    with _LOCK:
        _CACHE[_key(item)] = res
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    return res


def judge(items: list[dict], cfg: dict, on_progress=None) -> tuple[list[dict], dict]:
    """
    Прогоняет кандидатов через модель. Возвращает (находки с item["blind_find"], статистика).
    Находка = «ДА» с уверенностью ≥ MIN_CONFIDENCE.
    """
    found: list[dict] = []
    stats = {"asked": 0, "yes": 0, "errors": 0, "last_error": ""}
    total = len(items)
    for i, it in enumerate(items, 1):
        if on_progress:
            try:
                on_progress(i, max(1, total), f"👁 Слепая охота: ИИ смотрит {i}/{total} — {(it.get('title') or '')[:50]}")
            except Exception:  # noqa: BLE001
                pass
        res = ask(it, cfg)
        stats["asked"] += 1
        if res.get("error"):
            stats["errors"] += 1
            stats["last_error"] = res["error"]
            if stats["errors"] >= 3 and not stats["yes"]:
                break  # сервер модели не отвечает — не тратим время на остальных
            continue
        if res.get("yes") and int(res.get("confidence") or 0) >= MIN_CONFIDENCE:
            it["blind_find"] = {"guess": guess_label(res), **{k: res.get(k) for k in ("brand", "style", "confidence")}}
            stats["yes"] += 1
            found.append(it)
    return found, stats


def reset_cache() -> None:
    with _LOCK:
        _CACHE.clear()
