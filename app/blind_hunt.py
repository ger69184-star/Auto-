"""
v5.3 · 👁 Слепая охота (по желанию).

Широкие запросы БЕЗ бренда («худи оверсайз плотное», «джинсы клеш черные» …), Avito «сначала новые» (s=104),
потолок цены 6000 ₽. Продавец не знает, что у него Rick Owens или Margiela, — бренд в объявлении не указан, и поиск
по бренду такую вещь не находит. Кандидатов (вещи без распознанного бренда, ≥ 2 фото) смотрит vision-модель
(свой «🎯 Авто-Охотник» / qwen3-vl / любой OpenAI-совместимый сервер из Настроек → 👁️ ИИ-зрение). Ответ «ДА» — лот
попадает в ленту с бейджем «👁 Находка ИИ» и догадкой модели о бренде/стиле.
v5.6: по каждой находке ИИ-охотник ищет в интернете цену (розница и б/у) и похожие лоты в базе → оценка перепродажи.
"""
from __future__ import annotations

import logging
import re
import threading
import time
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
    return max(100, min(1_000_000, v))  # v5.9: любая цена — шире прежних 500…100 000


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
        _im = it.get("images")
        imgs: list = _im if isinstance(_im, list) else []
        if len([u for u in imgs if u]) < 2:
            continue
        if it.get("category") not in ("clothing", "footwear"):
            continue
        with _LOCK:
            if _key(it) in _CACHE:
                continue
        out.append(it)
    return out


# v5.7: масс-маркет, который маленькая модель иногда называет «брендом» при ответе ДА — это не находка
MASS_MARKET = (
    "zara", "h&m", "hm", "bershka", "pull&bear", "pull and bear", "stradivarius", "gloria jeans", "uniqlo",
    "mango", "reserved", "cropp", "sinsay", "o'stin", "ostin", "befree", "love republic", "lc waikiki",
    "koton", "colin's", "defacto", "shein", "terranova", "incity", "sela", "твое", "tvoe", "kari", "demix",
    "noname", "no name", "без бренда", "масс-маркет", "mass market", "китай", "aliexpress",
)
_MASS_RX = re.compile(r"(?<![a-zа-я0-9])(?:" + "|".join(re.escape(m) for m in MASS_MARKET) + r")(?![a-zа-я0-9])", re.I)


def is_mass_market(brand: str) -> bool:
    return bool(_MASS_RX.search(str(brand or "")))


def parse_answer(text: str) -> dict:
    """
    Ответ модели (JSON или свободный текст «ДА, Rick Owens — авангард») → {yes, brand, style, confidence, parsed}.
    parsed=False — ответ не разобрать (ни JSON, ни явного ДА/НЕТ): ask() переспросит модель один раз.
    """
    from app import ai_json

    t = (text or "").strip()
    data = ai_json.extract_json(t, want=("answer", "ответ", "verdict")) if t else None
    if isinstance(data, dict) and any(k in data for k in ("answer", "ответ", "verdict", "brand", "бренд")):
        raw_ans = data.get("answer", data.get("ответ", data.get("verdict")))
        if isinstance(raw_ans, bool):
            yes = raw_ans
        else:
            ans = str(raw_ans or "").strip()
            yes = bool(_YES_RE.search(ans)) or ans.lower() in ("true", "1", "archive", "архив", "люкс", "luxury")
        conf = ai_json.confidence(data.get("confidence", data.get("уверенность")), default=70 if yes else 0)
        from app.hunt_ai import _brand_or_empty

        brand = _brand_or_empty(data.get("brand") or data.get("бренд"))
        style = str(data.get("style") or data.get("стиль") or "").strip()[:80]
        res = {"yes": yes, "brand": brand, "style": style, "confidence": conf, "parsed": True}
        if yes and brand and is_mass_market(brand):
            # «ДА, Zara» — модель сама себе противоречит: масс-маркет по условию задачи — НЕТ
            res.update(yes=False, confidence=min(conf, 30), mass_market=True)
        return res
    if not t:
        return {"yes": False, "brand": "", "style": "", "confidence": 0, "parsed": False}
    if _NO_RE.search(t):
        return {"yes": False, "brand": "", "style": "", "confidence": 0, "parsed": True}
    yes = bool(_YES_RE.search(t))
    rest = re.sub(r"^\W*(?:да|yes)\W*", "", t, flags=re.I).strip()
    if yes and is_mass_market(rest[:80]):
        return {"yes": False, "brand": "", "style": rest[:80], "confidence": 30, "parsed": True, "mass_market": True}
    return {"yes": yes, "brand": "", "style": rest[:80] if yes else "", "confidence": 70 if yes else 0,
            "parsed": yes}


def guess_label(res: dict) -> str:
    parts = [x for x in (res.get("brand"), res.get("style")) if x]
    return " — ".join(parts) if parts else "дизайнерская вещь"


REPAIR_PROMPT = (
    "Твой прошлый ответ не удалось разобрать. Посмотри на фото ещё раз и верни ТОЛЬКО одну строку JSON без "
    'пояснений: {"answer": "ДА" или "НЕТ", "brand": "бренд или пусто", "style": "2–5 слов", "confidence": 0-100}'
)
DOUBLE_CHECK_BELOW = 80   # «ДА» увереннее этого не перепроверяем


def _photos(item: dict, cfg: dict) -> list[str]:
    """v5.7: те же правила выбора фото, что у vision-проверки — бирки крупно, общий вид, детали, без дублей."""
    from app import vision_ai

    n = max(1, min(6, int(cfg.get("blind_photos") or DEFAULT_PHOTOS)))
    try:
        urls = [u for u, _hint in vision_ai.photo_plan(item, n)]
    except Exception:  # noqa: BLE001
        urls = []
    if not urls:
        urls = [u for u in (item.get("images") or []) if isinstance(u, str) and u.startswith("http")][:n]
    return urls


def _remember(item: dict, res: dict) -> None:
    with _LOCK:
        _CACHE[_key(item)] = res
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)


def ask(item: dict, cfg: dict, timeout: int = 90) -> dict:
    """
    Один лот → vision-модель. Ошибки сети/модели не роняют прогон: {"yes": False, "error": "..."}.
    v5.7: фото по vision_ai.photo_plan; неразборчивый ответ — один переспрос строгим JSON; спорное «ДА»
    (уверенность < 80) — вторая проверка с фото в другом порядке (Настройки: blind_double_check), находка
    засчитывается, только если модель оба раза сказала «ДА».
    """
    from app import hunt_ai, vision_ai

    imgs = _photos(item, cfg)
    try:
        pairs = vision_ai._download(imgs)
        b64 = [b for _i, b in pairs]
        if not b64:
            return {"yes": False, "brand": "", "style": "", "confidence": 0, "error": "фото не загрузились"}
        title = (item.get("title") or "").strip()[:120]
        prompt = BLIND_PROMPT + (f"\nНазвание объявления: «{title}»" if title else "") + hunt_ai.prompt_knowledge(cfg)
        text = vision_ai.call_model(b64, prompt, cfg, timeout=timeout)
        res = parse_answer(text)
        repaired = False
        if not res.get("parsed") and (text or "").strip():
            text2 = vision_ai.call_model(b64, REPAIR_PROMPT, cfg, timeout=timeout)
            res2 = parse_answer(text2)
            if res2.get("parsed"):
                res, text, repaired = res2, text2, True
        checked = False
        if (res.get("yes") and len(b64) >= 2 and int(res.get("confidence") or 0) < DOUBLE_CHECK_BELOW
                and cfg.get("blind_double_check", True)):
            text3 = vision_ai.call_model(list(reversed(b64)), prompt, cfg, timeout=timeout)
            res3 = parse_answer(text3)
            checked = True
            if res3.get("parsed") and not res3.get("yes"):
                res = {**res, "yes": False, "confidence": min(int(res.get("confidence") or 0), 40),
                       "second_opinion": "НЕТ"}
            elif res3.get("yes"):
                res = {**res, "confidence": min(int(res.get("confidence") or 0), int(res3.get("confidence") or 0)) or 60,
                       "brand": res.get("brand") or res3.get("brand") or "", "second_opinion": "ДА"}
            else:
                # v5.8: второй ответ не разобрать — подтверждения нет; находка считается только при двух «ДА»
                res = {**res, "yes": False, "confidence": min(int(res.get("confidence") or 0), 40),
                       "second_opinion": "неразборчиво"}
    except Exception as e:  # noqa: BLE001
        return {"yes": False, "brand": "", "style": "", "confidence": 0, "error": str(e)[:160]}
    res["raw"] = (text or "")[:300]
    if repaired:
        res["repaired"] = True
    if checked:
        res["double_checked"] = True
    _remember(item, res)
    return res


def judge(items: list[dict], cfg: dict, on_progress=None, deadline: float | None = None,
          sink: dict | None = None) -> tuple[list[dict], dict]:
    """
    Прогоняет кандидатов через модель. Возвращает (находки с item["blind_find"], статистика).
    Находка = «ДА» с уверенностью ≥ MIN_CONFIDENCE.
    v5.10 ⏱ deadline (time.time()) — бюджет ИИ из «Длительности охоты»: новый лот не начинаем, если его уже
    не успеть (по среднему времени прошлых лотов), и честно отдаём найденное с stats["time_up"].
    sink {"found": [], "stats": {}} — находки и статистика пишутся туда же по ходу, чтобы при жёстком таймауте
    (зависшая модель) вызывающий код сохранил уже найденное.
    """
    found: list[dict] = sink["found"] if sink is not None else []
    stats = {"asked": 0, "yes": 0, "errors": 0, "last_error": ""}
    if sink is not None:
        sink["stats"] = stats
    total = len(items)
    in_row = 0  # ошибок подряд
    t_start = time.time()
    for i, it in enumerate(items, 1):
        if deadline:
            left = deadline - time.time()
            avg = (time.time() - t_start) / stats["asked"] if stats["asked"] else 0.0
            if left <= 0 or (avg and left < avg * 0.6):
                stats["time_up"] = True
                stats["left"] = total - i + 1
                break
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
            in_row += 1
            # v5.7: сервер модели упал посреди прогона — тоже останавливаемся (раньше только если «ДА» ещё не было)
            if in_row >= 3:
                stats["stopped"] = True
                break
            continue
        in_row = 0
        for k in ("double_checked", "repaired", "mass_market"):
            if res.get(k):
                stats[k] = stats.get(k, 0) + 1
        if res.get("yes") and int(res.get("confidence") or 0) >= MIN_CONFIDENCE:
            it["blind_find"] = {"guess": guess_label(res), **{k: res.get(k) for k in ("brand", "style", "confidence")}}
            web = web_check(it, res, cfg)
            if web:
                it["blind_find"]["web"] = web
                stats["web"] = stats.get("web", 0) + 1
            stats["yes"] += 1
            found.append(it)
    return found, stats


def web_check(item: dict, res: dict, cfg: dict) -> dict | None:
    """
    v5.6 🌐 Находку проверяет ИИ-охотник: интернет (розница / б/у по бренду-догадке) + похожие лоты в базе →
    вердикт и цена перепродажи. Выключено (hunt_ai_web=False) или ничего не нашлось → None.
    """
    if not cfg.get("hunt_ai_web", True) or not (res.get("brand") or item.get("brand")):
        return None
    from app import hunt_ai

    try:
        rs = hunt_ai.research(item, {"brand": res.get("brand") or "", "style": res.get("style") or ""})
        dec = hunt_ai.decide(item, rs, cfg, timeout=45)
    except Exception as e:  # noqa: BLE001
        log.info("Слепая охота: проверка в интернете не удалась: %s", e)
        return None
    if not (dec.get("resale") or rs["web"].get("sources") or rs["comps"].get("n")):
        return None
    return {"verdict": dec.get("verdict") or "", "resale": dec.get("resale") or 0, "retail": dec.get("retail") or 0,
            "profit": dec.get("profit"), "summary": dec.get("summary") or "", "brand": rs.get("brand") or "",
            "comps_n": int(rs["comps"].get("n") or 0),
            "sources": [s["url"] for s in (rs["web"].get("sources") or [])][:3],
            "label": hunt_ai.short_label({"decision": dec})}


def reset_cache() -> None:
    with _LOCK:
        _CACHE.clear()
