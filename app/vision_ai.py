"""
👁️ ИИ-зрение v4.3 — vision-модель смотрит на САМУ ВЕЩЬ (логотип, бирки, швы, фурнитуру), а не на описание.

Работает через:
  * Ollama на этом же ПК (бесплатно, офлайн, без блокировок): свой «🎯 Авто-Охотник» (кнопка в Настройках) или
    `ollama pull qwen3-vl:8b` → провайдер «ollama»;
  * любой OpenAI-совместимый сервер /v1/chat/completions (ProxyAPI.ru, OpenRouter, свой прокси) — нужен ключ.

Модели отправляются только фото (до 6 штук, уменьшенные до 896 px) + заголовок, бренд, тип и размер. Цена, описание
и продавец НЕ передаются — чтобы вердикт был чисто визуальным. v5.2: модель ещё проверяет достоверность объявления —
та ли вещь на фото, одна ли вещь на всех фото, не фото ли из интернета, какой размер на бирке. Ответ — строгий JSON:
вердикт original / replica / unclear, уверенность, что видно на фото, пункты проверки бренда и что запросить.
Результат кэшируется в базе (listings.vision_json) и учитывается 🤖 ИИ-антирепликой с большим весом.
"""
from __future__ import annotations

import base64
import io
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

PROMPT = """Ты — опытный эксперт по легит-чеку (проверке подлинности) брендовой одежды и обуви для ресейла и
по выявлению недостоверных объявлений. Тебе дают ТОЛЬКО фотографии из объявления (по порядку: фото 1, фото 2, …)
и то, что заявил продавец. Цена, описание и продавец намеренно скрыты — оценивай только то, что видно на фото.

Заявлено продавцом (это не доказательство — проверь по фото): «{title}»
Заявленный бренд: {brand}
Тип вещи: {category}{size_line}
Фото: {photo_hints}
Что проверить для этого бренда: {brand_checks}
Общие пункты: {generic}

Порядок работы:
1. Что за вещь на каждом фото? Одна ли это вещь на всех фото (цвет, модель, детали совпадают)? → same_item.
2. Совпадает ли вещь на фото с заявленной (тип, модель)? → item_match. Чей логотип/бирка видны? → brand_seen, brand_match.
3. Это снимки самого продавца (дом, вешалка, пол, рука, зеркало, разный свет) или фото из интернета/каталога
   (идеальный студийный фон, рендер, модель в студии, водяные знаки магазина, Poizon/1688)? → stock_photos.
4. Прочитай бирки и ярлыки: размер, артикул/style code, страна → size_on_tag, style_code, tags_seen.
5. Пройди пункты проверки бренда → checks, затем вердикт.
6. Состояние по фото от 1 до 10 и замеченные дефекты (пятна, потёртости, катышки, дыры) → condition_score, defects.

Правила:
- «replica» — только если на фото есть КОНКРЕТНЫЕ визуальные признаки подделки (кривой/неправильный логотип, ошибки на
  бирке, неправильная фурнитура, неверный шрифт). Назови их в red_flags. Уверенность выше 70 — только при двух и более признаках.
- «original» — только если крупно видны характерные детали оригинала (бирки, логотип, фурнитура) и нет признаков подделки.
- «unclear» — если ключевые детали не видны или фото мелкие. Это нормальный ответ, не угадывай.
- confidence — 0..100: выше 80 только когда бирка или логотип видны крупно и чётко. Не завышай.
- brand_match «no» — только если на фото явно ДРУГОЙ бренд или логотип не того бренда; не видно — «unknown».
- item_match «no» — только если на фото явно другая вещь (заявлена куртка — на фото кроссовки; другой цвет/модель).
- Неизвестное поле — null или «unknown». Пиши кратко и по-русски.

Ответь СТРОГО одним JSON-объектом без пояснений вокруг:
{{"verdict": "original|replica|unclear", "confidence": 0-100, "item": "что за вещь на фото (тип, цвет, модель если узнаёшь)",
"item_match": "yes|no|unknown", "same_item": "yes|no|unknown", "brand_visible": true/false, "brand_seen": "бренд на логотипе/бирке или null",
"brand_match": "yes|no|unknown", "stock_photos": true/false, "photos_real": "сколько фото похожи на снимки самого продавца (число)",
"tags_seen": ["какие бирки/ярлыки видны: ворот, состав, Certilogo, артикул на языке…"], "size_on_tag": "размер с бирки или null",
"style_code": "артикул с бирки или null",
"checks": [{{"point": "что проверял", "status": "ok|bad|unknown", "note": "что видно (номер фото)"}}],
"red_flags": ["..."], "green_flags": ["..."], "condition": "состояние по фото", "condition_score": 1-10,
"defects": ["..."], "ask_seller": ["какие фото запросить"]}}"""

REPAIR_PROMPT = """Твой прошлый ответ не был корректным JSON. Посмотри на фото ещё раз и верни ТОЛЬКО один JSON-объект
(без markdown, без пояснений) с полями: verdict (original|replica|unclear), confidence (0-100), item, item_match
(yes|no|unknown), same_item, brand_visible, brand_seen, brand_match (yes|no|unknown), stock_photos, red_flags, green_flags,
condition_score (1-10), defects, ask_seller. Заявленный бренд: {brand}. Заявлено: «{title}»."""


def configured(cfg: dict | None = None) -> bool:
    cfg = cfg or settings.load_settings()
    if not cfg.get("vision_ai_enabled"):
        return False
    if (cfg.get("vision_ai_provider") or "") == "builtin":
        from app import local_ai  # v5.8 🧠 встроенный ИИ: адрес и модель программа знает сама — лишь бы был скачан

        return local_ai.installed(cfg)
    return bool(cfg.get("vision_ai_base_url")) and bool(cfg.get("vision_ai_model"))


def _img_b64(data: bytes) -> str | None:
    try:
        im = Image.open(io.BytesIO(data))
        im.draft("RGB", (MAX_SIDE * 2, MAX_SIDE * 2))
        if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
            # v5.8: прозрачный фон (PNG/WEBP каталога) → белый; простой convert("RGB") делал его чёрным,
            # и модель видела «вещь на чёрном фоне» вместо студийного кадра
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.getchannel("A"))
            im = bg
        else:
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


def photo_plan(listing: dict, max_photos: int) -> list[tuple[str, str]]:
    """
    v5.2: какие фото отправить и с какой подсказкой: сначала крупные планы бирок (их нашёл локальный осмотр), потом
    первое фото (общий вид), детали, живые снимки, в конце студийные. Одинаковые снимки (pHash) и мелкие/размытые
    (если есть из чего выбрать) пропускаем. Возвращает [(url, «бирка крупно» / «общий вид» / …)].
    """
    _imgs = listing.get("images")
    imgs: list = _imgs if isinstance(_imgs, list) else []
    if not imgs and listing.get("image_url"):
        imgs = [listing["image_url"]]
    imgs = [u for u in imgs if str(u or "").startswith("http")]
    _vis = listing.get("vision")
    vis: dict = _vis if isinstance(_vis, dict) else {}
    _loc = vis.get("local")
    if not isinstance(_loc, dict):
        _loc = listing.get("vision_local")
    loc: dict = _loc if isinstance(_loc, dict) else {}
    _per, _hashes = loc.get("per_photo"), loc.get("hashes")
    per: list = _per if isinstance(_per, list) else []
    hashes: list = _hashes if isinstance(_hashes, list) else []
    if not (per and len(per) <= len(imgs)):
        per = []
    meta = [per[i] if i < len(per) and isinstance(per[i], dict) else {} for i in range(len(imgs))]

    def poor(i: int) -> bool:
        return bool(meta[i].get("blurry") or meta[i].get("lowres"))

    order: list[int] = []
    order += [i for i, p in enumerate(meta) if p.get("tag")]
    if imgs and 0 not in order:
        order.insert(min(1, len(order)), 0)
    order += [i for i, p in enumerate(meta) if p.get("detail") and i not in order]
    order += [i for i, p in enumerate(meta) if p.get("live") and not poor(i) and i not in order]
    order += [i for i in range(len(imgs)) if i not in order and not meta[i].get("studio") and not poor(i)]
    order += [i for i in range(len(imgs)) if i not in order]
    # дубли одного снимка не отправляем — место под другое фото
    seen_h: set = set()
    uniq: list[int] = []
    for i in order:
        h = hashes[i] if i < len(hashes) else None
        if h and h in seen_h:
            continue
        if h:
            seen_h.add(h)
        uniq.append(i)
    n = max(1, max_photos)
    good = [i for i in uniq if not poor(i)]
    chosen = (good + [i for i in uniq if poor(i)])[:n] if len(good) >= min(n, 2) else uniq[:n]
    chosen.sort(key=lambda i: uniq.index(i))

    def hint(i: int) -> str:
        p = meta[i]
        if p.get("tag"):
            return "крупно бирка/этикетка"
        if p.get("detail"):
            return "крупный план детали"
        if i == 0:
            return "первое фото объявления (общий вид)"
        if p.get("studio"):
            return "студийный/каталожный фон"
        if p.get("live"):
            return "живой снимок"
        return "фото объявления"

    return [(imgs[i], hint(i)) for i in chosen]


def pick_photos(listing: dict, max_photos: int) -> list[str]:
    return [u for u, _ in photo_plan(listing, max_photos)]


def _loads_loose(text: str) -> dict | None:
    """JSON с типичными огрехами моделей (v5.7: общий разборщик app.ai_json)."""
    from app import ai_json

    return ai_json.loads_loose(text)


def _extract_json(text: str) -> dict | None:
    from app import ai_json

    return ai_json.extract_json(text, want=("verdict", "confidence", "item", "checks"))


def normalize_result(raw: dict | None, model: str = "") -> dict:
    raw = raw if isinstance(raw, dict) else {}
    verdict = str(raw.get("verdict") or "unclear").strip().lower().replace("_", " ")
    if verdict not in VERDICTS:
        # v5.8: маленькие модели отвечают и по-русски, и «likely replica» / «не оригинал»
        verdict = {"fake": "replica", "реплика": "replica", "копия": "replica", "подделка": "replica",
                   "фейк": "replica", "не оригинал": "replica", "likely replica": "replica", "counterfeit": "replica",
                   "оригинал": "original", "authentic": "original", "legit": "original", "genuine": "original",
                   "likely original": "original", "скорее оригинал": "original", "неясно": "unclear",
                   "непонятно": "unclear", "не ясно": "unclear"}.get(verdict, "unclear")
    from app import ai_json

    # v5.7: «82%», 0.82, «8/10», «высокая» — раньше слова и дроби «из 10» превращались в 0
    conf = ai_json.confidence(raw.get("confidence"))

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
    def _yn(key: str) -> str:
        v = raw.get(key)
        if isinstance(v, bool):
            return "yes" if v else "no"
        v = str(v or "unknown").strip().lower()
        v = {"да": "yes", "нет": "no", "true": "yes", "false": "no"}.get(v, v)
        return v if v in ("yes", "no", "unknown") else "unknown"

    def _bool(key: str):
        v = raw.get(key)
        if isinstance(v, bool):
            return v
        v = str(v or "").strip().lower()
        return True if v in ("true", "yes", "да", "1") else (False if v in ("false", "no", "нет", "0") else None)

    def _str(key: str, n: int = 40) -> str:
        v = str(raw.get(key) or "").strip()
        return "" if v.lower() in ("null", "none", "unknown", "нет", "не видно", "-", "n/a") else v[:n]

    def _num(key: str, lo: int, hi: int):
        try:
            m = re.search(r"\d+(?:[.,]\d+)?", str(raw.get(key)))
            return max(lo, min(hi, int(round(float(m.group(0).replace(",", ".")))))) if m else None
        except (TypeError, ValueError):
            return None

    brand_seen = _str("brand_seen", 60)
    if brand_seen.lower() in ("no", "false", "не виден", "не видно", "нет логотипа"):
        brand_seen = ""
    return {
        "verdict": verdict,
        "confidence": conf,
        "item": str(raw.get("item") or "")[:160],
        "brand_visible": bool(_bool("brand_visible")),  # v5.7: строка "false" / «нет» — это НЕ True
        # v5.8: «нет» / false от модели — это «не тот бренд»; раньше всё, кроме yes/no, превращалось в unknown
        "brand_match": _yn("brand_match"),
        # v5.2: достоверность по фото — та ли вещь, одна ли вещь на всех фото, чужие/каталожные фото, бирки
        "brand_seen": brand_seen,
        "item_match": _yn("item_match"),
        "same_item": _yn("same_item"),
        "stock_photos": _bool("stock_photos"),
        "photos_real": _num("photos_real", 0, 20),
        "tags_seen": _list("tags_seen", 6),
        "size_on_tag": _str("size_on_tag", 20),
        "style_code": _str("style_code", 40),
        "condition_score": _num("condition_score", 1, 10),
        "defects": _list("defects", 5),
        "checks": checks[:10],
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


def call_model(images_b64: list[str], prompt: str, cfg: dict, timeout: int = TIMEOUT_SEC,
               closeups: set[int] | None = None) -> str:
    """
    Один запрос к vision-модели. closeups — индексы фото-крупных планов (бирки): для OpenAI-совместимых серверов они
    уходят с detail=high (мелкий текст бирок читается), остальные — detail=auto.
    """
    provider = cfg.get("vision_ai_provider") or "custom"
    base = str(cfg.get("vision_ai_base_url") or "").rstrip("/")
    model = cfg.get("vision_ai_model") or ""
    key = cfg.get("vision_ai_key") or ""
    system = ""
    if provider == "builtin":
        # v5.8 🧠 встроенный ИИ (llama.cpp из data\ai): сервер поднимается сам, знания «Авто-Охотника» — системной
        # подсказкой (сервер кэширует её между запросами); на процессоре модели нужно больше времени
        from app import hunt_ai, local_ai

        base = local_ai.ensure_running(cfg)
        model, key = local_ai.MODEL_ALIAS, ""
        system = hunt_ai.system_prompt()
        timeout = max(int(timeout), local_ai.min_timeout(cfg))
    if not base or not model:
        raise RuntimeError("не задан адрес сервера или модель ИИ-зрения (Настройки → 👁️ ИИ-зрение)")
    if provider == "ollama":
        # нативный /api/chat: можно задать окно контекста (несколько фото не влезают в 4096 токенов по умолчанию)
        root = re.sub(r"/v1$", "", base)
        from app.hunt_ai import HUNTER_NUM_CTX, is_hunter_model

        # v5.6: «Авто-Охотнику» (2B) хватает 12k — меньше ОЗУ на слабом ПК; знания у него уже в системной подсказке
        msg: dict = {"role": "user", "content": prompt}
        if images_b64:
            msg["images"] = images_b64
        data = _post(f"{root}/api/chat", {
            "model": model, "stream": False, "format": "json",
            "options": {"temperature": 0.1, "num_ctx": HUNTER_NUM_CTX if is_hunter_model(model) else 16384},
            "messages": [msg],
        }, {}, timeout)
        return str(((data or {}).get("message") or {}).get("content") or "")
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    content: list[dict] = [{"type": "text", "text": prompt}]
    closeups = closeups or set()
    content += [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b}",
                                                    "detail": "high" if i in closeups else "auto"}}
                for i, b in enumerate(images_b64)]
    messages: list[dict] = [{"role": "system", "content": system}] if system else []
    messages.append({"role": "user", "content": content if images_b64 else prompt})
    payload = {"model": model, "temperature": 0.1, "max_tokens": 1400, "messages": messages}
    if provider in ("proxyapi", "openrouter", "builtin"):
        payload["response_format"] = {"type": "json_object"}
    try:
        data = _post(url, payload, headers, timeout)
    except RuntimeError as e:
        if "response_format" not in payload or "HTTP 4" not in str(e):
            raise
        payload.pop("response_format")  # сервер/модель не поддерживает JSON-режим — повторяем без него
        data = _post(url, payload, headers, timeout)
    try:
        return str(data["choices"][0]["message"]["content"] or "")
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"неожиданный ответ сервера: {str(data)[:200]}") from e


def build_prompt(brand: str, category: str, title: str = "", size: str = "", hints: list[str] | None = None) -> str:
    cat = category if category in GENERIC_CHECKS else "clothing"
    bc = BRAND_CHECKS.get(brand) or AUTH_TAG_HINTS.get(brand) or (SNEAKER_AUTH_HINT if cat == "footwear" else "")
    hints = hints or []
    ph = "; ".join(f"фото {i + 1} — {h}" for i, h in enumerate(hints)) if hints else "по порядку объявления"
    return PROMPT.format(
        title=(title or "").strip()[:140] or "не указано",
        brand=brand or "не указан (определи по логотипу, если виден)",
        category={"clothing": "одежда", "footwear": "обувь"}.get(cat, "одежда"),
        size_line=f"\nЗаявленный размер: {size.strip()[:20]}" if (size or "").strip() else "",
        photo_hints=ph,
        brand_checks=bc or "логотип, бирки, качество исполнения",
        generic="; ".join(GENERIC_CHECKS[cat]),
    )


def _download(urls: list[str]) -> list[tuple[int, str]]:
    """Скачивает фото параллельно (по 10 с на фото) → [(индекс в urls, base64)] в исходном порядке."""
    from concurrent.futures import ThreadPoolExecutor

    def _one(u: str) -> str | None:
        resp = fetcher.fetch_binary(u, timeout=10)
        if resp is not None and resp.status_code == 200 and resp.content:
            return _img_b64(resp.content)
        return None

    if not urls:
        return []
    with ThreadPoolExecutor(max_workers=min(6, len(urls))) as ex:
        res = list(ex.map(_one, urls))
    return [(i, b) for i, b in enumerate(res) if b]


def _ask(b64s: list[str], hints: list[str], listing: dict, cfg: dict, timeout: int) -> tuple[dict | None, str]:
    """Запрос + одна попытка починить ответ, если модель вернула не JSON."""
    brand = listing.get("brand") or ""
    title = str(listing.get("title") or "")
    prompt = build_prompt(brand, listing.get("category") or "clothing", title, str(listing.get("size") or ""), hints)
    closeups = {i for i, h in enumerate(hints) if "бирк" in h or "крупный" in h}
    text = call_model(b64s, prompt, cfg, timeout=timeout, closeups=closeups)
    raw = _extract_json(text)
    if raw is None or not (raw.get("verdict") or raw.get("item")):
        text2 = call_model(b64s, REPAIR_PROMPT.format(brand=brand or "не указан", title=title[:120] or "не указано"),
                           cfg, timeout=timeout)
        raw2 = _extract_json(text2)
        if raw2 is not None:
            return raw2, text2
    return raw, text


def _merge_passes(first: dict, second: dict) -> dict:
    """Итог двух заходов: берём более определённый вердикт, флаги и бирки — объединяем."""
    def rank(r: dict) -> tuple:
        return (r.get("verdict") != "unclear", r.get("confidence") or 0)

    best, other = (second, first) if rank(second) > rank(first) else (first, second)
    out = dict(best)
    for k in ("red_flags", "green_flags", "tags_seen", "defects", "ask_seller"):
        merged = list(dict.fromkeys((best.get(k) or []) + (other.get(k) or [])))
        out[k] = merged[:6]
    for k in ("brand_seen", "size_on_tag", "style_code"):
        out[k] = best.get(k) or other.get(k) or ""
    for k in ("item_match", "same_item", "brand_match"):
        if best.get(k) == "unknown" and other.get(k) in ("yes", "no"):
            out[k] = other[k]
    if out.get("stock_photos") is None:
        out["stock_photos"] = other.get("stock_photos")
    out["brand_visible"] = bool(best.get("brand_visible") or other.get("brand_visible"))
    out["checks"] = (best.get("checks") or []) + [c for c in (other.get("checks") or [])
                                                  if c.get("point") not in {x.get("point") for x in best.get("checks") or []}]
    out["checks"] = out["checks"][:10]
    out["passes"] = 2
    return out


def analyze_listing(listing: dict, cfg: dict | None = None, timeout: int = TIMEOUT_SEC) -> dict:
    """
    Скачивает фото, спрашивает vision-модель и возвращает нормализованный вердикт (или {'error': ...}).
    v5.2: до 6 фото (бирки первыми, без дублей и размытых), подсказки «фото 2 — бирка крупно», починка не-JSON ответа,
    второй заход с оставшимися фото, если ключевые детали не видны (vision_ai_second_pass).
    """
    cfg = cfg or settings.load_settings()
    n = int(cfg.get("vision_ai_photos", 6) or 6)
    plan = photo_plan(listing, 12)
    if not plan:
        return {"error": "у лота нет фото", "ts": int(time.time())}
    first = plan[:n]
    got = _download([u for u, _ in first])
    if not got:
        return {"error": "не удалось скачать фото с площадки", "ts": int(time.time())}
    b64s = [b for _, b in got]
    hints = [first[i][1] for i, _ in got]
    model = str(cfg.get("vision_ai_model") or "")
    t0 = time.time()
    try:
        raw, text = _ask(b64s, hints, listing, cfg, timeout)
    except Exception as e:  # noqa: BLE001
        return {"error": f"ИИ-зрение недоступно: {str(e)[:200]}", "ts": int(time.time())}
    if raw is None:
        return {"error": f"модель ответила не JSON: {text[:160]}", "ts": int(time.time())}
    res = normalize_result(raw, model)
    res["photos"] = len(b64s)
    res["passes"] = 1
    rest = plan[n:]
    if (cfg.get("vision_ai_second_pass", True) and res["verdict"] == "unclear" and res["confidence"] < 60
            and len(rest) >= 2 and time.time() - t0 < timeout * 0.6):
        # второй заход: оставшиеся фото (+ первое для контекста) — часто там бирки и швы
        second = [plan[0]] + rest[:max(1, n - 1)]
        got2 = _download([u for u, _ in second])
        if len(got2) >= 2:
            try:
                raw2, _ = _ask([b for _, b in got2], [second[i][1] for i, _ in got2], listing, cfg, timeout)
            except Exception:  # noqa: BLE001
                raw2 = None
            if raw2 is not None:
                res = _merge_passes(res, normalize_result(raw2, model))
                res["photos"] = len(b64s) + len(got2) - 1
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
                    # v5.4.1: освобождаем слот под тем же замком — иначе лот, добавленный в момент выхода,
                    # «застревал» (enqueue видел ещё живой поток и не запускал новый)
                    _WORKER[0] = None
                    return
                lid = _QUEUE.pop(0)
            STATE["current"] = lid
            cfg = settings.load_settings()
            if not configured(cfg):
                with _QLOCK:
                    _QUEUE.clear()
                    _WORKER[0] = None
                return
            try:
                l = db.get_listing(lid)
                if not l:
                    continue
                res = analyze_listing(l, cfg)
            except Exception as e:  # noqa: BLE001 — один сбойный лот не должен останавливать очередь
                log.warning("ИИ-зрение: лот %s пропущен: %s", lid, e)
                STATE["errors"] += 1
                STATE["last_error"] = str(e)[:200]
                continue
            if res.get("error"):
                STATE["errors"] += 1
                STATE["last_error"] = res["error"]
                if "недоступно" in res["error"]:
                    with _QLOCK:
                        _QUEUE.clear()  # сервер не отвечает — не мучаем остальные лоты
            else:
                STATE["done"] += 1
            if not (res.get("error") and ((l.get("vision") or {}).get("ai") or {}).get("verdict")):
                try:
                    db.save_vision(lid, {"ai": res})
                except Exception as e:  # noqa: BLE001
                    log.warning("ИИ-зрение: не удалось сохранить результат лота %s: %s", lid, e)
    finally:
        STATE["running"] = False
        STATE["current"] = None


def auto_candidates(rows: list[dict], limit: int) -> list[int]:
    """Кого проверять автоматически: хайп-бренды и самая большая прибыль, ещё без вердикта ИИ-зрения."""
    def _has_ai(r: dict) -> bool:
        v = r.get("vision") or {}
        return bool((v.get("ai") or {}).get("verdict"))

    def _n_photos(r: dict) -> int:
        return len([u for u in (r.get("images") or []) if u]) or (1 if r.get("image_url") else 0)

    def _tags(r: dict) -> int:
        loc = (r.get("vision") or {}).get("local") or r.get("vision_local") or {}
        return int(loc.get("tags") or 0) + int(loc.get("details") or 0)

    # v5.2: недостоверные и лоты с одним фото не тратят запросы; среди хайп-брендов первыми — спорные
    # (вердикт «проверить») и те, где локальный осмотр нашёл крупные планы бирок (модели есть что читать)
    cand = [r for r in rows if r.get("id") and r.get("brand") and not _has_ai(r) and r.get("ai_verdict") != "replica"
            and not r.get("cred_reject") and _n_photos(r) >= 2]
    cand.sort(key=lambda r: (0 if r.get("brand") in HIGH_FAKE_RISK_BRANDS else 1,
                             0 if r.get("ai_verdict") == "check" else 1,
                             -min(2, _tags(r)), -(r.get("est_profit") or 0)))
    return [int(r["id"]) for r in cand[:max(0, limit)]]
