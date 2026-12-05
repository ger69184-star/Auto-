"""
👁️ ИИ-зрение v4.3 — vision-модель смотрит на САМУ ВЕЩЬ (логотип, бирки, швы, фурнитуру), а не на описание.

Работает через:
  * Ollama на этом же ПК (бесплатно, офлайн, без блокировок): `ollama pull qwen3-vl:8b` → провайдер «ollama»;
  * любой OpenAI-совместимый сервер /v1/chat/completions (ProxyAPI.ru, OpenRouter, свой прокси) — нужен ключ.

Модели отправляются только фото (до 4–6 штук, уменьшенные до 896 px) + бренд и тип вещи. Цена, описание и
продавец НЕ передаются — чтобы вердикт был чисто визуальным. Ответ — строгий JSON:
вердикт original / replica / unclear, уверенность, что видно на фото, пункты проверки бренда и что запросить.
Результат кэшируется в базе (listings.vision_json) и учитывается 🤖 ИИ-антирепликой с большим весом.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import re
import threading
import time

from PIL import Image

from app import fetcher, settings
from app.config import AUTH_TAG_HINTS, HIGH_FAKE_RISK_BRANDS, SNEAKER_AUTH_HINT

log = logging.getLogger("vision_ai")

MAX_SIDE = 896
TIMEOUT_SEC = 120
VERDICTS = ("original", "replica", "unclear")

# Общие визуальные признаки оригинала/реплики по категориям — модель проверяет их по фото
GENERIC_CHECKS = {
    "clothing": (
        "логотип/патч: пропорции, шрифт, ровность вышивки, плотность стежка, нет ли «плывущих» букв",
        "внутренние бирки: шрифт, ровность печати, состав, страна, коды; нет ли орфографических ошибок",
        "швы: ровные строчки одинакового шага, обработка края, нет торчащих ниток",
        "фурнитура: молнии (YKK / Riri / Lampo — гравировка на бегунке), кнопки, люверсы с маркировкой бренда",
        "ткань: фактура, плотность, посадка — соответствует ли модели бренда",
    ),
    "footwear": (
        "бирка на языке: артикул (style code), страна, размеры, шрифт",
        "логотип на боковине/пятке: форма, расположение, качество нанесения",
        "строчка и проклейка: ровность, следы клея, симметрия пары",
        "подошва и стелька: рисунок протектора, печать на стельке",
        "форма колодки и носка — характерна ли для модели",
    ),
}
BRAND_CHECKS = {
    "Stone Island": "патч-компас: цвет (горчично-жёлтый, не лимонный), ровные края, 2 пуговицы; изнанка патча; Certilogo на бирке",
    "CP Company": "линзы Goggle: гравировка «C.P. Company» на оправе, ровная посадка линз; металлическая табличка; Certilogo",
    "Arc'teryx": "вышивка археоптерикса (чёткие «перья», ровный контур), бирка «Style #», герметичные молнии Watertight",
    "The North Face": "вышивка логотипа (ровные дуги, одинаковая толщина), бирка RN 61661, бегунки молний с логотипом",
    "Moncler": "петушок-патч (ровная эмаль/ткань), бирка с QR/NFC, голограмма, молнии Lampo/Riri",
    "Canada Goose": "патч с картой (чёткие контуры, правильные цвета), голограмма на бирке, мех/капюшон",
    "Nike": "свуш: форма и угол, строчка вокруг; бирка с артикулом и датой производства",
    "Adidas": "трилистник/три полосы: пропорции, ровность; бирка с артикулом",
    "Ralph Lauren": "вышивка всадника: детали клюшки и лошади, плотность; бирка ворота «Polo by Ralph Lauren» / сине-жёлтая",
    "Lacoste": "крокодил: зубы, хвост, глаз чётко вышиты; бирка с размером цифрой; перламутровые пуговицы",
    "BAPE": "камуфляж с головами обезьян (не обрывается на швах), Gold Tag, ровная акула на худи",
    "Supreme": "box logo: шрифт Futura Heavy Oblique, ровные края, плотная вышивка; бирка ворота",
    "Balenciaga": "шрифт логотипа, бирка с белым текстом на чёрном, серийный номер",
    "Rick Owens": "бирки «Rick Owens» (шрифт), качество кожи/ткани, швы — у реплик кривые",
    "Питерский Щит": "щит-логотип (ровные контуры, шелкография без трещин), бирка ворота «Питерский Щит»",
}

PROMPT = """Ты — опытный эксперт по легит-чеку (проверке подлинности) брендовой одежды и обуви для ресейла.
Тебе дают ТОЛЬКО фотографии вещи из объявления. Цена, описание и продавец намеренно скрыты — оценивай исключительно то,
что видно на фото. Не делай выводов из качества съёмки или фона — смотри на саму вещь.

Заявленный бренд: {brand}
Тип вещи: {category}
Что проверить для этого бренда: {brand_checks}
Общие пункты: {generic}

Правила:
- «replica» — только если на фото есть КОНКРЕТНЫЕ визуальные признаки подделки (кривой/неправильный логотип, ошибки на бирке,
  неправильная фурнитура и т.п.). Назови их.
- «original» — только если видны характерные детали оригинала (бирки, логотип, фурнитура) и нет признаков подделки.
- «unclear» — если ключевые детали (логотип крупно, бирки) не видны или фото слишком мелкие. Это нормальный ответ.
- confidence — 0..100, насколько ты уверен по увиденному. Не завышай.
- Пиши кратко и по-русски.

Ответь СТРОГО одним JSON-объектом без пояснений вокруг:
{{"verdict": "original|replica|unclear", "confidence": 0-100, "item": "что за вещь на фото (тип, цвет, модель если узнаёшь)",
"brand_visible": true/false, "brand_match": "yes|no|unknown",
"checks": [{{"point": "что проверял", "status": "ok|bad|unknown", "note": "что видно"}}],
"red_flags": ["..."], "green_flags": ["..."], "condition": "состояние по фото", "ask_seller": ["какие фото запросить"]}}"""


def configured(cfg: dict | None = None) -> bool:
    cfg = cfg or settings.load_settings()
    return bool(cfg.get("vision_ai_enabled")) and bool(cfg.get("vision_ai_base_url")) and bool(cfg.get("vision_ai_model"))


def _img_b64(data: bytes) -> str | None:
    try:
        im = Image.open(io.BytesIO(data))
        im.draft("RGB", (MAX_SIDE * 2, MAX_SIDE * 2))
        im = im.convert("RGB")
        k = MAX_SIDE / max(im.size)
        if k < 1:
            im = im.resize((int(im.width * k), int(im.height * k)), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as e:  # noqa: BLE001
        log.debug("img_b64: %s", e)
        return None


def pick_photos(listing: dict, max_photos: int) -> list[str]:
    """
    Какие фото отправить: сначала крупные планы бирок/деталей (их нашёл локальный осмотр), потом первое фото,
    потом остальные по порядку. Дубли снимков пропускаем.
    """
    imgs = listing.get("images") if isinstance(listing.get("images"), list) else []
    if not imgs and listing.get("image_url"):
        imgs = [listing["image_url"]]
    imgs = [u for u in imgs if str(u or "").startswith("http")]
    loc = ((listing.get("vision") or {}).get("local") or listing.get("vision_local") or {})
    per = loc.get("per_photo") or []
    order: list[int] = []
    if per and len(per) <= len(imgs):
        order += [i for i, p in enumerate(per) if p.get("tag")]
        order += [i for i, p in enumerate(per) if p.get("detail") and i not in order]
    if 0 not in order and imgs:
        order.insert(min(1, len(order)), 0)
    order += [i for i in range(len(imgs)) if i not in order]
    return [imgs[i] for i in order[:max(1, max_photos)]]


def _extract_json(text: str) -> dict | None:
    if not text:
        return None
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        pass
    m = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:  # noqa: BLE001
            return None
    return None


def normalize_result(raw: dict | None, model: str = "") -> dict:
    raw = raw if isinstance(raw, dict) else {}
    verdict = str(raw.get("verdict") or "unclear").strip().lower()
    if verdict not in VERDICTS:
        verdict = {"fake": "replica", "реплика": "replica", "оригинал": "original", "authentic": "original",
                   "legit": "original"}.get(verdict, "unclear")
    try:
        cf = float(str(raw.get("confidence") or 0).strip().rstrip("%"))
    except (TypeError, ValueError):
        cf = 0.0
    if 0 < cf < 1:  # модель ответила долей (0.82), а не процентами
        cf *= 100
    conf = max(0, min(100, int(round(cf))))

    def _list(key: str, n: int = 6) -> list[str]:
        v = raw.get(key)
        if isinstance(v, str):
            v = [v]
        return [str(x).strip()[:200] for x in (v or []) if str(x).strip()][:n]

    checks = []
    for c in raw.get("checks") or []:
        if isinstance(c, dict) and c.get("point"):
            st = str(c.get("status") or "unknown").lower()
            checks.append({"point": str(c["point"])[:120], "status": st if st in ("ok", "bad", "unknown") else "unknown",
                           "note": str(c.get("note") or "")[:200]})
    bm = str(raw.get("brand_match") or "unknown").lower()
    return {
        "verdict": verdict,
        "confidence": conf,
        "item": str(raw.get("item") or "")[:160],
        "brand_visible": bool(raw.get("brand_visible")),
        "brand_match": bm if bm in ("yes", "no", "unknown") else "unknown",
        "checks": checks[:8],
        "red_flags": _list("red_flags"),
        "green_flags": _list("green_flags"),
        "condition": str(raw.get("condition") or "")[:160],
        "ask_seller": _list("ask_seller", 4),
        "model": model,
        "ts": int(time.time()),
    }


def _post(url: str, payload: dict, headers: dict, timeout: int) -> dict:
    import requests  # локальный сервер Ollama / облачный API — без TLS-маскировки

    r = requests.post(url, json=payload, headers=headers, timeout=timeout)
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
    return r.json()


def call_model(images_b64: list[str], prompt: str, cfg: dict, timeout: int = TIMEOUT_SEC) -> str:
    provider = cfg.get("vision_ai_provider") or "custom"
    base = str(cfg.get("vision_ai_base_url") or "").rstrip("/")
    model = cfg.get("vision_ai_model") or ""
    key = cfg.get("vision_ai_key") or ""
    if not base or not model:
        raise RuntimeError("не задан адрес сервера или модель ИИ-зрения (Настройки → 👁️ ИИ-зрение)")
    if provider == "ollama":
        # нативный /api/chat: можно задать окно контекста (несколько фото не влезают в 4096 токенов по умолчанию)
        root = re.sub(r"/v1$", "", base)
        data = _post(f"{root}/api/chat", {
            "model": model, "stream": False, "format": "json",
            "options": {"temperature": 0.1, "num_ctx": 12288},
            "messages": [{"role": "user", "content": prompt, "images": images_b64}],
        }, {}, timeout)
        return str(((data or {}).get("message") or {}).get("content") or "")
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    content: list[dict] = [{"type": "text", "text": prompt}]
    content += [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b}"}} for b in images_b64]
    data = _post(url, {"model": model, "temperature": 0.1, "max_tokens": 900,
                       "messages": [{"role": "user", "content": content}]}, headers, timeout)
    try:
        return str(data["choices"][0]["message"]["content"] or "")
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"неожиданный ответ сервера: {str(data)[:200]}") from e


def build_prompt(brand: str, category: str) -> str:
    cat = category if category in GENERIC_CHECKS else "clothing"
    bc = BRAND_CHECKS.get(brand) or AUTH_TAG_HINTS.get(brand) or (SNEAKER_AUTH_HINT if cat == "footwear" else "")
    return PROMPT.format(
        brand=brand or "не указан (определи по логотипу, если виден)",
        category={"clothing": "одежда", "footwear": "обувь"}.get(cat, "одежда"),
        brand_checks=bc or "логотип, бирки, качество исполнения",
        generic="; ".join(GENERIC_CHECKS[cat]),
    )


def analyze_listing(listing: dict, cfg: dict | None = None, timeout: int = TIMEOUT_SEC) -> dict:
    """Скачивает фото, спрашивает vision-модель и возвращает нормализованный вердикт (или {'error': ...})."""
    cfg = cfg or settings.load_settings()
    urls = pick_photos(listing, int(cfg.get("vision_ai_photos", 4) or 4))
    if not urls:
        return {"error": "у лота нет фото", "ts": int(time.time())}
    b64s: list[str] = []
    for u in urls:
        resp = fetcher.fetch_binary(u, timeout=10)
        if resp is not None and resp.status_code == 200 and resp.content:
            b = _img_b64(resp.content)
            if b:
                b64s.append(b)
    if not b64s:
        return {"error": "не удалось скачать фото с площадки", "ts": int(time.time())}
    prompt = build_prompt(listing.get("brand") or "", listing.get("category") or "clothing")
    t0 = time.time()
    try:
        text = call_model(b64s, prompt, cfg, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return {"error": f"ИИ-зрение недоступно: {str(e)[:200]}", "ts": int(time.time())}
    raw = _extract_json(text)
    if raw is None:
        return {"error": f"модель ответила не JSON: {text[:160]}", "ts": int(time.time())}
    res = normalize_result(raw, str(cfg.get("vision_ai_model") or ""))
    res["photos"] = len(b64s)
    res["sec"] = round(time.time() - t0, 1)
    return res


def test_connection(cfg: dict | None = None) -> dict:
    """Проверка подключения: маленькая картинка + просьба ответить JSON."""
    cfg = cfg or settings.load_settings()
    im = Image.new("RGB", (64, 64), (240, 240, 240))
    buf = io.BytesIO()
    im.save(buf, "JPEG")
    t0 = time.time()
    try:
        text = call_model([base64.b64encode(buf.getvalue()).decode("ascii")],
                          'Это тест. Ответь строго JSON: {"ok": true, "what": "что на картинке"}', cfg, timeout=60)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}
    return {"ok": True, "sec": round(time.time() - t0, 1), "reply": text[:200], "model": cfg.get("vision_ai_model")}


# ---------------------------------------------------------------------------
# Фоновая очередь: после скана топ-кандидаты проверяются ИИ-зрением, не задерживая сам скан
# ---------------------------------------------------------------------------
_QUEUE: list[int] = []
_QLOCK = threading.Lock()
_WORKER: list[threading.Thread | None] = [None]
STATE = {"running": False, "done": 0, "errors": 0, "last_error": "", "current": None}


def enqueue(ids: list[int]) -> int:
    added = 0
    with _QLOCK:
        for i in ids:
            if i not in _QUEUE:
                _QUEUE.append(i)
                added += 1
        if added and (_WORKER[0] is None or not _WORKER[0].is_alive()):
            t = threading.Thread(target=_worker, name="vision-ai", daemon=True)
            _WORKER[0] = t
            t.start()
    return added


def _worker() -> None:
    from app import db

    STATE["running"] = True
    try:
        while True:
            with _QLOCK:
                if not _QUEUE:
                    return
                lid = _QUEUE.pop(0)
            STATE["current"] = lid
            cfg = settings.load_settings()
            if not configured(cfg):
                with _QLOCK:
                    _QUEUE.clear()
                return
            l = db.get_listing(lid)
            if not l:
                continue
            res = analyze_listing(l, cfg)
            if res.get("error"):
                STATE["errors"] += 1
                STATE["last_error"] = res["error"]
                if "недоступно" in res["error"]:
                    with _QLOCK:
                        _QUEUE.clear()  # сервер не отвечает — не мучаем остальные лоты
            else:
                STATE["done"] += 1
            if not (res.get("error") and ((l.get("vision") or {}).get("ai") or {}).get("verdict")):
                db.save_vision(lid, {"ai": res})
    finally:
        STATE["running"] = False
        STATE["current"] = None


def status() -> dict:
    with _QLOCK:
        pending = len(_QUEUE)
    return {**STATE, "pending": pending}


def auto_candidates(rows: list[dict], limit: int) -> list[int]:
    """Кого проверять автоматически: хайп-бренды и самая большая прибыль, ещё без вердикта ИИ-зрения."""
    def _has_ai(r: dict) -> bool:
        v = r.get("vision") or {}
        return bool((v.get("ai") or {}).get("verdict"))

    cand = [r for r in rows if r.get("id") and r.get("brand") and not _has_ai(r) and r.get("ai_verdict") != "replica"]
    cand.sort(key=lambda r: (0 if r.get("brand") in HIGH_FAKE_RISK_BRANDS else 1, -(r.get("est_profit") or 0)))
    return [int(r["id"]) for r in cand[:max(0, limit)]]
