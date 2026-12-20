"""
v5.6 · 🎯 Авто-Охотник — свой маленький ИИ программы с интернетом.

Модель: «auto-hunter» = qwen3-vl:2b-instruct (~1,9 ГБ, видит фото, работает даже на слабом ПК без видеокарты)
+ встроенные знания программы (системная подсказка, «зашивается» в модель через Ollama /api/create):
архивные и люксовые бренды, цены перепродажи, народные названия («кофта с компасом»), признаки оригинала,
масс-маркет, который не нужен. Скачивается кнопкой в программе (ollama_setup).

Интернет: модель сама в сеть не ходит — ходит программа по её просьбе (инструменты):
  * web_search  — поиск DuckDuckGo (запасной — Bing) без ключей и регистрации;
  * price_lookup — розничные цены и цены б/у по сниппетам выдачи (₽), медиана и источники;
  * brand_info   — пара строк о бренде из выдачи;
  * similar_local — похожие лоты из локальной базы (тот же бренд + вид вещи): медиана, минимум, примеры.
Конвейер «расследования» лота: 1) модель смотрит фото → бренд / вещь / стиль / поисковый запрос;
2) программа ищет по запросу модели в интернете и в базе; 3) модель (без фото, быстро) взвешивает справку →
вердикт «брать / смотреть / мимо», розница, цена перепродажи, итог. Если модель недоступна или ответила мусором —
цены считаются без неё (медианы), а не выдумываются.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import statistics
import threading
import time
from collections import OrderedDict
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

from app.common import all_prices_in_text, clean_text, make_soup

log = logging.getLogger("hunt_ai")

HUNTER_MODEL = "auto-hunter"
HUNTER_BASE = "qwen3-vl:2b-instruct"  # instruct, а не «2b» (это thinking-вариант: долго рассуждает на слабом ПК)
HUNTER_SIZE_GB = 1.9
HUNTER_PARAMS = {"temperature": 0.1, "top_p": 0.8, "num_ctx": 12288, "repeat_penalty": 1.05}
HUNTER_NUM_CTX = 12288  # 6 фото × ~780 токенов + подсказка + знания; 16k на 2B только съедает ОЗУ

WEB_TIMEOUT = 8
WEB_CACHE_TTL = 12 * 3600
WEB_CACHE_MAX = 400
PRICE_MIN, PRICE_MAX = 300, 3_000_000
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36")

_CACHE: OrderedDict[str, tuple[float, object]] = OrderedDict()
_CACHE_LOCK = threading.Lock()

# Народные названия, по которым незнающие продавцы описывают брендовые вещи
FOLK_HINTS = (
    ("кофта/куртка с компасом, патч на рукаве", "Stone Island"),
    ("кофта с очками (линзы на капюшоне)", "C.P. Company"),
    ("куртка с птичкой (скелет археоптерикса)", "Arc'teryx"),
    ("кофта с обезьяной / акулой на капюшоне", "BAPE"),
    ("кроссовки/ботинки с раздвоенным мыском (таби), 4 стежка на спине", "Maison Margiela"),
    ("массивные кроссовки «как у Рика», геобаскеты, длинные язычки", "Rick Owens"),
    ("худи/лонгслив с крыльями, кресты", "Chrome Hearts / Enfants Riches Deprimes"),
    ("сердечко с глазами на футболке", "Comme des Garcons PLAY"),
    ("плиссе «гармошкой» по всей вещи", "Homme Plisse Issey Miyake"),
    ("шнурок-гусеница, многослойный авангард, асимметрия", "Yohji Yamamoto / Ann Demeulemeester"),
)
MASS_MARKET = ("Zara", "H&M", "Bershka", "Pull&Bear", "Stradivarius", "Gloria Jeans", "Befree", "Ostin", "Uniqlo",
               "Reserved", "Mango", "Colin's", "Sela", "Shein", "Kari", "Demix", "Termit", "Outventure")


# ---------------------------------------------------------------------------
# Знания модели
# ---------------------------------------------------------------------------
def _top_brands(limit: int = 110) -> list[tuple[str, int]]:
    """Архивный пул программы + самые дорогие на перепродаже бренды (из базы цен программы)."""
    from app.config import ARCHIVE_LUX_QUERIES, BRAND_EST_RESALE
    from app.matcher import detect_brand

    out: dict[str, int] = {}
    for q in ARCHIVE_LUX_QUERIES:
        b = detect_brand(q) or q
        if b in BRAND_EST_RESALE:
            out[b] = int(BRAND_EST_RESALE[b])
    for b, v in sorted(BRAND_EST_RESALE.items(), key=lambda kv: -int(kv[1] or 0)):
        if len(out) >= limit:
            break
        if b not in out and int(v or 0) >= 9000:
            out[b] = int(v)
    return sorted(out.items(), key=lambda kv: -kv[1])


def _k(v: int) -> str:
    return f"~{round(v / 1000):d} тыс." if v >= 1000 else f"~{v}"


def knowledge_text(limit: int = 110) -> str:
    """Компактная справка: бренды с типичной ценой б/у, народные названия, признаки оригинала, масс-маркет."""
    from app.vision_ai import BRAND_CHECKS

    brands = "; ".join(f"{b} {_k(v)}" for b, v in _top_brands(limit))
    folk = "; ".join(f"«{a}» = {b}" for a, b in FOLK_HINTS)
    checks = "; ".join(f"{b}: {t}" for b, t in list(BRAND_CHECKS.items())[:14])
    try:  # v5.9 📚 большая база: самые ценные модели с ценой б/у (по их силуэту/названию модель узнаёт находку)
        from app import catalog

        models = catalog.prompt_digest(1800 if limit >= 100 else 700)
    except Exception:  # noqa: BLE001
        models = ""
    return (
        f"ЦЕННЫЕ БРЕНДЫ (типичная цена б/у на Авито, ₽): {brands}.\n"
        + (f"ЦЕННЫЕ МОДЕЛИ (б/у, ₽): {models}.\n" if models else "")
        + f"НАРОДНЫЕ НАЗВАНИЯ: {folk}.\n"
        f"ПРИЗНАКИ ОРИГИНАЛА: {checks}.\n"
        f"МАСС-МАРКЕТ (не находка): {', '.join(MASS_MARKET)}, noname с рынка."
    )


# v5.9 🧠 как думать: короткие правила и примеры — маленькой модели они заметно повышают точность
REASONING_RULES = (
    "КАК РЕШАТЬ: 1) бренд — только если видишь логотип/бирку/фирменную деталь или он есть в названии; догадку по "
    "крою пиши с уверенностью ниже 50. 2) Цена б/у — из справки (база программы, интернет, справочник модели), "
    "а не из памяти; без данных честно ставь 0. 3) Брать — только если перепродажа минус 10% комиссии заметно выше "
    "цены лота (выгода от 2000 ₽ и от 50% цены). 4) Признаки подделки: кривой шрифт, дешёвая фурнитура, нет бирок "
    "состава, цена в разы ниже рынка у нового товара, «под оригинал», «люкс копия» — это мимо. 5) Масс-маркет и "
    "noname — мимо, даже если похоже на дизайнерскую вещь.\n"
    "ПРИМЕРЫ: «Куртка Stone Island, патч с компасом, 4500 ₽» + б/у ~15 тыс. → брать (выгода ~9 тыс.). "
    "«Rick Owens Geobasket, 70000 ₽» + б/у 35–90 тыс. → смотреть (цена рыночная). «Кроссовки Balenciaga Triple S "
    "новые, 3990 ₽» → мимо (новая вещь люкса за 4 тыс. — почти наверняка реплика). «Худи Zara oversize, 500 ₽» → мимо "
    "(масс-маркет)."
)


def system_prompt() -> str:
    return (
        "Ты — «Авто-Охотник», ИИ программы для охоты на брендовую одежду и обувь на Авито, Юле и Мешке. "
        "Ты ищешь недооценённые вещи: дизайнерский архив, люкс и редкий стритвир, которые продавец отдаёт дёшево, "
        "часто не зная бренда. Смотришь на крой, ткань, фурнитуру, бирки, логотипы, силуэт.\n"
        "ПРАВИЛА: отвечай только на русском и только JSON без пояснений вокруг. Не выдумывай: не уверен — так и "
        "скажи (низкая уверенность, ответ НЕТ). Масс-маркет и реплики — не находка. Цены — в рублях, целыми числами. "
        "Справку из интернета и из базы программы считай важнее своей памяти, но проверяй здравым смыслом.\n"
        + REASONING_RULES + "\n"
        + knowledge_text()
    )


def model_signature() -> str:
    """Отпечаток «знаний»: поменялась подсказка/база брендов → модель пересоздаётся (без повторного скачивания)."""
    raw = json.dumps([HUNTER_BASE, HUNTER_PARAMS, system_prompt()], ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def create_payload() -> dict:
    """Тело POST /api/create (Ollama ≥ 0.5: model + from + system + parameters)."""
    return {"model": HUNTER_MODEL, "from": HUNTER_BASE, "system": system_prompt(), "parameters": dict(HUNTER_PARAMS),
            "stream": True}


def is_hunter_model(name: str) -> bool:
    n = (name or "").strip().lower()
    return n == HUNTER_MODEL or n.startswith(HUNTER_MODEL + ":")


def prompt_knowledge(cfg: dict) -> str:
    """
    Для чужих моделей (облако, qwen3-vl:8b) знания программы добавляем в сам запрос. У «Авто-Охотника» они уже есть:
    в Ollama — внутри модели, у встроенного ИИ (v5.8) — в системной подсказке каждого запроса.
    """
    provider = cfg.get("vision_ai_provider") or ""
    if provider == "builtin":
        return ""
    if provider == "ollama" and is_hunter_model(str(cfg.get("vision_ai_model") or "")):
        return ""
    return "\nСПРАВКА ПРОГРАММЫ:\n" + REASONING_RULES + "\n" + knowledge_text(45) + "\n"


# ---------------------------------------------------------------------------
# Интернет-инструменты
# ---------------------------------------------------------------------------
def _cache_get(key: str):
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and time.time() - hit[0] < WEB_CACHE_TTL:
            _CACHE.move_to_end(key)
            return hit[1]
    return None


def _cache_put(key: str, value) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = (time.time(), value)
        while len(_CACHE) > WEB_CACHE_MAX:
            _CACHE.popitem(last=False)


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _http(url: str, data: dict | None = None, timeout: int = WEB_TIMEOUT) -> str:
    """GET/POST поисковика с Chrome-TLS (curl_cffi), иначе requests. Возвращает HTML или ''."""
    from app import fetcher

    headers = {"User-Agent": USER_AGENT, "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.6",
               "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
    try:
        if fetcher.HAS_CURL_CFFI:
            req = fetcher.cffi_requests
            r = (req.post(url, data=data, headers=headers, timeout=timeout, impersonate="chrome") if data is not None
                 else req.get(url, headers=headers, timeout=timeout, impersonate="chrome"))
        else:
            import requests

            r = (requests.post(url, data=data, headers=headers, timeout=timeout) if data is not None
                 else requests.get(url, headers=headers, timeout=timeout))
        if int(r.status_code) != 200:
            return ""
        return r.text or ""
    except Exception as e:  # noqa: BLE001
        log.debug("web %s: %s", url[:60], e)
        return ""


def _ddg_url(href: str) -> str:
    """Ссылка-редирект DuckDuckGo (//duckduckgo.com/l/?uddg=…) → настоящий адрес."""
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    try:
        u = urlparse(href)
        if "duckduckgo.com" in u.netloc and u.path.startswith("/l/"):
            real = parse_qs(u.query).get("uddg", [""])[0]
            return unquote(real) if real else ""
    except ValueError:
        return ""
    return href


def parse_ddg(html: str, limit: int = 8) -> list[dict]:
    soup = make_soup(html)
    out: list[dict] = []
    for res in soup.select(".result, .web-result"):
        a = res.select_one("a.result__a") or res.select_one("h2 a")
        if a is None:
            continue
        url = _ddg_url(str(a.get("href") or ""))
        if not url or "duckduckgo.com/y.js" in url or "ad_provider" in url:
            continue  # реклама
        sn = res.select_one(".result__snippet")
        out.append({"title": clean_text(a)[:160], "snippet": clean_text(sn)[:400], "url": url})
        if len(out) >= limit:
            break
    return out


def parse_bing(html: str, limit: int = 8) -> list[dict]:
    soup = make_soup(html)
    out: list[dict] = []
    for li in soup.select("li.b_algo"):
        a = li.select_one("h2 a")
        if a is None or not str(a.get("href") or "").startswith("http"):
            continue
        sn = li.select_one(".b_caption p") or li.select_one("p")
        out.append({"title": clean_text(a)[:160], "snippet": clean_text(sn)[:400], "url": str(a.get("href"))})
        if len(out) >= limit:
            break
    return out


def web_search(query: str, limit: int = 8) -> list[dict]:
    """Поиск в интернете → [{title, snippet, url}] (кэш 12 ч). Пустой список — интернет/поисковик недоступен."""
    q = re.sub(r"\s+", " ", (query or "").strip())[:160]
    if not q:
        return []
    key = f"s:{q.lower()}:{limit}"
    hit = _cache_get(key)
    if hit is not None:
        return list(hit)  # type: ignore[arg-type]
    res = parse_ddg(_http("https://html.duckduckgo.com/html/", data={"q": q, "kl": "ru-ru"}), limit)
    if not res:
        res = parse_bing(_http(f"https://www.bing.com/search?q={quote_plus(q)}&setlang=ru&cc=RU"), limit)
    if res:
        _cache_put(key, res)
    return res


_USED_RX = re.compile(r"б/у|б\.у\.|бу\b|авито|avito|юла|youla|мешок|meshok|ношен|second|секонд|с рук", re.I)
# площадки б/у: их цены — всегда «б/у», даже если в сниппете «доставка по России» / «в наличии»
_USED_HOSTS = ("avito.ru", "youla.ru", "meshok.net", "vinted.", "grailed.com", "vestiairecollective", "2nd-street",
               "mercari", "ebay.", "olx.")
_SHOP_RX = re.compile(r"интернет-магазин|официальн|бутик|farfetch|lamoda|tsum|цум|ssense|mytheresa|brandshop|"
                      r"sneakerhead|street-beat|купить в москве|в наличии|доставка по", re.I)


def _plausible(prices: list[int]) -> list[int]:
    return [p for p in prices if PRICE_MIN <= p <= PRICE_MAX]


def _median(vals: list[int]) -> int | None:
    vals = sorted(v for v in vals if v)
    if not vals:
        return None
    if len(vals) >= 5:  # срезаем крайние (аксессуары, комплекты, опечатки)
        cut = max(1, len(vals) // 6)
        vals = vals[cut:-cut]
    return int(round(statistics.median(vals)))


def price_lookup(brand: str, what: str = "") -> dict:
    """
    Цены из интернета по сниппетам выдачи: розница (магазины) и б/у (Авито/Юла/секонд).
    → {retail, resale, retail_n, resale_n, sources[{title,url,price}], query}
    """
    brand = (brand or "").strip()
    what = (what or "").strip()
    out: dict = {"retail": None, "resale": None, "retail_n": 0, "resale_n": 0, "sources": [], "query": ""}
    if not brand:
        return out
    base = f"{brand} {what}".strip()
    out["query"] = base
    retail: list[int] = []
    resale: list[int] = []
    seen: set[str] = set()
    for q, kind in ((f"{base} цена оригинал", "retail"), (f"{base} б/у авито", "resale")):
        for r in web_search(q, 8):
            if r["url"] in seen:
                continue
            seen.add(r["url"])
            text = f"{r['title']} {r['snippet']}"
            ps = _plausible(all_prices_in_text(text))
            if not ps:
                continue
            host = urlparse(r["url"]).netloc.lower()
            market = any(m in host for m in _USED_HOSTS)
            used = market or bool(_USED_RX.search(text + " " + r["url"]))
            shop = not market and bool(_SHOP_RX.search(text + " " + r["url"]))
            p = ps[0]
            if used and not shop:
                resale.append(p)
                tag = "б/у"
            elif shop or kind == "retail":
                retail.append(p)
                tag = "магазин"
            else:
                resale.append(p)
                tag = "б/у"
            if len(out["sources"]) < 8:
                out["sources"].append({"title": r["title"][:90], "url": r["url"], "price": p, "kind": tag})
    out["retail"], out["retail_n"] = _median(retail), len(retail)
    out["resale"], out["resale_n"] = _median(resale), len(resale)
    return out


def brand_info(brand: str) -> str:
    """1–2 предложения о бренде из выдачи (Википедия/журналы) или ''."""
    if not brand:
        return ""
    for r in web_search(f"{brand} бренд одежды история дизайнер", 5):
        sn = (r.get("snippet") or "").strip()
        if len(sn) >= 60:
            parts = re.split(r"(?<=[.!?])\s+", sn)
            return " ".join(parts[:2])[:300]
    return ""


def similar_local(item: dict, limit: int = 6) -> dict:
    """Похожие лоты из базы программы: тот же бренд + вид вещи (или категория). → {n, median, min, examples}."""
    from app import db

    brand = (item.get("brand") or "").strip()
    if not brand:
        return {"n": 0, "median": None, "min": None, "examples": []}
    try:
        rows = db.similar_listings(brand, item.get("category") or "", item.get("kind") or "",
                                   exclude_id=item.get("id"), exclude_key=_key(item), limit=40)
    except Exception as e:  # noqa: BLE001
        log.debug("similar_local: %s", e)
        rows = []
    prices = [int(r["price"]) for r in rows if r.get("price")]
    return {"n": len(rows), "median": _median(prices), "min": min(prices) if prices else None,
            "examples": [{k: r.get(k) for k in ("id", "title", "price", "url", "source")} for r in rows[:limit]]}


def _key(item: dict) -> str:
    return f"{item.get('source') or 'avito'}:{item.get('external_id') or item.get('url') or ''}"


# ---------------------------------------------------------------------------
# Расследование лота
# ---------------------------------------------------------------------------
LOOK_PROMPT = (
    "Посмотри на фото вещи из объявления. Определи бренд (по логотипам, биркам, фурнитуре, крою), что это за вещь "
    "и линейку/модель, если узнаёшь. Оцени, стоит ли её брать перекупщику: архив/люкс/редкий стритвир — да, "
    "масс-маркет/реплика/неясно — нет.\n"
    "Сначала прочитай текст на бирках и логотипах (он важнее силуэта), потом сравни с моделями из справки. "
    "Не видишь бренда — brand пусто и answer НЕТ; не выдумывай модель, если не узнал её.\n"
    'Верни ТОЛЬКО JSON: {"answer": "ДА" или "НЕТ", "brand": "бренд или пусто", "item": "что за вещь, 1–4 слова", '
    '"model": "линейка/модель или пусто", "style": "стиль 2–5 слов", "confidence": 0-100, '
    '"search_query": "запрос для поиска цены в интернете (бренд + модель/вещь)", "tells": "по каким деталям понял"}'
)
DECIDE_PROMPT = (
    "Лот: «{title}», цена {price} ₽, площадка {source}.{brand_line}\n"
    "СПРАВКА ИЗ ИНТЕРНЕТА И БАЗЫ ПРОГРАММЫ:\n{dossier}\n"
    "Оцени сделку для перепродажи: сравни цену лота с ценой б/у из справки (медиана похожих лотов и б/у из "
    "интернета точнее справочника, справочник точнее догадки), вычти 10% комиссии, проверь признаки реплики. "
    "Верни ТОЛЬКО JSON: {{\"verdict\": \"брать\" / \"смотреть\" / \"мимо\", "
    "\"retail_rub\": розничная цена новой или 0, \"resale_rub\": реальная цена продажи б/у на Авито или 0, "
    "\"summary\": \"итог 1–2 предложения\", \"risks\": \"главный риск или пусто\"}}"
)
VERDICTS = ("брать", "смотреть", "мимо")


def _json_obj(text: str, want: tuple[str, ...] = ()) -> dict | None:
    """v5.7: общий разборщик (think-теги, ```json, висячие запятые, несколько объектов, оборванный ответ)."""
    from app import ai_json

    return ai_json.extract_json(text or "", want=want)


def _int(v) -> int:
    """Цена от модели → рубли: «15 000 ₽», «~15k», «12–18 тыс» (v5.7: раньше всё это давало 0)."""
    from app import ai_json

    return ai_json.rub(v)


# «бренды», которые маленькая модель пишет вместо пустой строки — по ним нельзя искать в интернете
_NO_BRAND_RX = re.compile(r"^\W*$|(?<![\wа-яё])(?:нет|не|неизвестн\w*|неясн\w*|непонятн\w*|без|unknown|none|null|"
                          r"n/?a|no\s+(?:brand|name|logo)|noname|ноунейм|generic)(?![\wа-яё])|^\W*(?:бренд|brand|марка)\W*$", re.I)


def _brand_or_empty(v) -> str:
    b = str(v or "").strip()[:60]
    return "" if _NO_BRAND_RX.search(b) else b


def parse_look(text: str) -> dict:
    from app import ai_json

    d = _json_obj(text, want=("answer", "brand", "search_query")) or {}
    raw_ans = d.get("answer")
    ans = str(raw_ans or "").strip().lower()
    yes = raw_ans if isinstance(raw_ans, bool) else (bool(re.match(r"^\W*(?:да|yes)(?![а-яa-z])", ans)) or ans == "true")
    conf = ai_json.confidence(d.get("confidence"), default=60 if yes else 0)
    return {
        "yes": yes,
        "brand": _brand_or_empty(d.get("brand")),
        "item": str(d.get("item") or "").strip()[:60],
        "model": str(d.get("model") or "").strip()[:60],
        "style": str(d.get("style") or "").strip()[:80],
        "confidence": conf,
        "search_query": str(d.get("search_query") or "").strip()[:120],
        "tells": str(d.get("tells") or "").strip()[:200],
    }


def parse_decision(text: str) -> dict:
    d = _json_obj(text, want=("verdict", "retail_rub", "resale_rub")) or {}
    v = str(d.get("verdict") or "").strip().lower()
    verdict = next((x for x in VERDICTS if v.startswith(x[:4])), "")
    return {"verdict": verdict, "retail": _int(d.get("retail_rub")), "resale": _int(d.get("resale_rub")),
            "summary": str(d.get("summary") or "").strip()[:300], "risks": str(d.get("risks") or "").strip()[:200]}


def _what(item: dict, look: dict | None = None) -> str:
    from app import query_intent

    look = look or {}
    if look.get("model"):
        return look["model"]
    if look.get("item"):
        return look["item"]
    kind = item.get("kind") or ""
    lab = query_intent.kind_label(kind) if kind else ""
    return re.sub(r"^\W+", "", lab).split(" / ")[0] if lab else ""


def dossier_text(web: dict, comps: dict, info: str, catalog_line: str = "") -> str:
    lines = []
    if info:
        lines.append(f"О бренде: {info}")
    if catalog_line:
        lines.append(f"Справочник программы: {catalog_line}")
    if web.get("retail"):
        lines.append(f"Розница в интернете: медиана {web['retail']} ₽ (по {web['retail_n']} ценам)")
    if web.get("resale"):
        lines.append(f"Б/у в интернете: медиана {web['resale']} ₽ (по {web['resale_n']} ценам)")
    for s in (web.get("sources") or [])[:4]:
        lines.append(f"- {s['kind']}: {s['price']} ₽ — {s['title']}")
    if comps.get("n"):
        lines.append(f"Похожие лоты в базе программы: {comps['n']} шт., медиана {comps['median']} ₽, "
                     f"самый дешёвый {comps['min']} ₽")
    return "\n".join(lines) or "интернет и база ничего не дали"


def catalog_price(item: dict, brand: str) -> tuple[int, str]:
    """v5.9 📚 Цена б/у по справочнику: модель из названия/описания → её коридор, иначе ничего (бренд — ниже)."""
    try:
        from app import catalog

        text = f"{item.get('title') or ''} {item.get('model_hint') or ''} {str(item.get('description') or '')[:400]}"
        lo, hi, what = catalog.price_band(brand, text)
        canon = catalog.resolve_brand(brand) if brand else ""
    except Exception:  # noqa: BLE001
        return 0, ""
    if not lo or not hi or not what or what == canon:
        return 0, ""  # узнали только бренд — для него есть BRAND_EST_RESALE
    return catalog.band_mid(lo, hi), f"справочник: {what} б/у {lo}–{hi} ₽"


def fallback_prices(item: dict, web: dict, comps: dict, brand: str) -> tuple[int | None, int | None, str]:
    """Без модели: перепродажа = похожие в базе → б/у из интернета → модель из справочника → оценка бренда."""
    from app.config import BRAND_EST_RESALE

    resale, src = None, ""
    if comps.get("n", 0) >= 3 and comps.get("median"):
        resale, src = comps["median"], f"медиана {comps['n']} похожих лотов в базе"
    elif web.get("resale"):
        resale, src = web["resale"], f"медиана {web['resale_n']} цен б/у из интернета"
    else:
        cp, csrc = catalog_price(item, brand)
        if cp:
            resale, src = cp, csrc
        elif brand and BRAND_EST_RESALE.get(brand):
            resale, src = int(BRAND_EST_RESALE[brand]), "средняя цена бренда в программе"
    return web.get("retail"), resale, src


def catalog_line(brand: str, item: dict, look: dict | None = None) -> str:
    """Строка справочника для досье: сегмент, цена б/у бренда/модели, ценные модели, признаки оригинала."""
    look = look or {}
    try:
        from app import catalog

        text = f"{item.get('title') or ''} {look.get('model') or ''} {look.get('item') or ''}"
        return catalog.knowledge_line(brand, text, models=4)
    except Exception:  # noqa: BLE001
        return ""


def research(item: dict, look: dict | None = None, use_web: bool = True) -> dict:
    """Интернет + база по бренду лота (или догадке модели). Без модели — только данные."""
    from app.matcher import detect_brand

    look = look or {}
    guess = look.get("brand") or ""
    brand = (item.get("brand") or "").strip() or detect_brand(guess) or guess
    if not brand:
        try:  # v5.9 📚 бренд по однозначной модели («Geobasket», «Nuptse») в названии или догадке модели
            from app import catalog

            brand = catalog.infer_brand(f"{item.get('title') or ''} {look.get('model') or ''}")
        except Exception:  # noqa: BLE001
            brand = ""
    what = _what(item, look)
    q_brand, q_what = brand, what
    if look.get("search_query") and brand and brand.lower() in look["search_query"].lower():
        q_what = re.sub(re.escape(brand), "", look["search_query"], flags=re.I).strip() or what
    web = price_lookup(q_brand, q_what) if (use_web and brand) else {"retail": None, "resale": None, "retail_n": 0,
                                                                     "resale_n": 0, "sources": [], "query": ""}
    info = brand_info(brand) if (use_web and brand) else ""
    comps = similar_local({**item, "brand": brand})
    return {"brand": brand, "what": what, "web": web, "info": info, "comps": comps,
            "catalog": catalog_line(brand, item, look) if brand else ""}


def decide(item: dict, rs: dict, cfg: dict, timeout: int = 60) -> dict:
    """Шаг 3: модель взвешивает справку (без фото — быстро). Ошибка/мусор → решение по цифрам."""
    from app import vision_ai

    price = int(item.get("price") or 0)
    retail, resale, src = fallback_prices({**item, "model_hint": rs.get("what") or ""}, rs["web"], rs["comps"],
                                          rs["brand"])
    dec = {"verdict": "", "retail": retail or 0, "resale": resale or 0, "summary": "", "risks": "", "by": "цифры"}
    if vision_ai.configured(cfg):
        prompt = DECIDE_PROMPT.format(
            title=str(item.get("title") or "")[:120], price=price or "?", source=item.get("source") or "avito",
            brand_line=f" Бренд: {rs['brand']}." if rs.get("brand") else "",
            dossier=dossier_text(rs["web"], rs["comps"], rs.get("info") or "", rs.get("catalog") or ""),
        ) + prompt_knowledge(cfg)
        try:
            md = parse_decision(vision_ai.call_model([], prompt, cfg, timeout=timeout))
            if md["verdict"]:
                dec.update({k: v for k, v in md.items() if v}, by="ИИ")
        except Exception as e:  # noqa: BLE001
            dec["error"] = str(e)[:160]
    # здравый смысл поверх ответа маленькой модели: перепродажа из данных, если модель назвала нереальное
    if resale and dec["resale"] and not (0.33 * resale <= dec["resale"] <= 3 * resale):
        dec["resale"], dec["by"] = resale, dec["by"] + " (цена поправлена по данным)"
    if not dec["resale"] and resale:
        dec["resale"] = resale
    if retail and dec["retail"] and not (0.33 * retail <= dec["retail"] <= 3 * retail):
        dec["retail"] = retail  # v5.7: розница модели тоже сверяется с найденной
    if not resale and dec["resale"]:
        # v5.7: цену б/у назвала только модель, данных нет — не верим числам выше розницы ×1.5
        if dec["retail"] and dec["resale"] > dec["retail"] * 1.5:
            dec["resale"], dec["by"] = int(dec["retail"] * 0.6), dec["by"] + " (б/у дороже розницы — поправлено)"
    try:
        keep = 1 - max(0.0, min(50.0, float(cfg.get("commission_pct", 10)))) / 100
    except (TypeError, ValueError):
        keep = 0.9
    profit = int(dec["resale"] * keep - price) if (dec["resale"] and price) else None
    if dec["verdict"] == "брать" and profit is not None and profit <= 0:
        # маленькая модель «загорелась», а цифры против — не «брать» в минус
        dec["verdict"], dec["by"] = "смотреть", dec["by"] + " (по цифрам выгоды нет)"
    if dec["verdict"] == "брать" and not resale and dec["by"].startswith("ИИ"):
        # v5.7: «брать» без единой цены из интернета/базы — догадка маленькой модели, а не сделка
        dec["verdict"], dec["by"] = "смотреть", dec["by"] + " (цена не подтверждена данными)"
        dec["unverified"] = True
    if not dec["verdict"]:
        dec["verdict"] = ("брать" if profit and profit >= max(2000, price * 0.5) else
                          "смотреть" if profit and profit > 0 else "мимо" if profit is not None else "смотреть")
    if not dec["summary"]:
        dec["summary"] = (f"Перепродажа ~{dec['resale']} ₽ ({src})" if dec["resale"] else
                          "Недостаточно данных о цене — проверьте вручную")
    dec["profit"] = profit
    dec["price_source"] = src
    return dec


def investigate(item: dict, cfg: dict, photos: int = 3, use_web: bool | None = None, timeout: int = 90) -> dict:
    """
    Полное расследование лота: фото → догадка модели → интернет + база → вердикт.
    → {look, brand, what, web, info, comps, decision, sources, elapsed_sec, error?}
    """
    from app import vision_ai

    t0 = time.time()
    use_web = bool(cfg.get("hunt_ai_web", True)) if use_web is None else use_web
    look: dict = {}
    err = ""
    try:  # v5.7: те же правила выбора фото, что у vision-проверки (бирки крупно, общий вид, без дублей)
        imgs = [u for u, _h in vision_ai.photo_plan(item, max(1, photos))]
    except Exception:  # noqa: BLE001
        imgs = []
    if not imgs:
        imgs = [u for u in (item.get("images") or []) if u][: max(1, photos)]
    if vision_ai.configured(cfg) and imgs:
        try:
            b64 = [b for _i, b in vision_ai._download(imgs)]
            if b64:
                title = str(item.get("title") or "")[:120]
                prompt = LOOK_PROMPT + (f"\nНазвание объявления: «{title}»" if title else "") + prompt_knowledge(cfg)
                look = parse_look(vision_ai.call_model(b64, prompt, cfg, timeout=timeout))
            else:
                err = "фото не загрузились"
        except Exception as e:  # noqa: BLE001
            err = str(e)[:160]
    elif not vision_ai.configured(cfg):
        err = "ИИ-зрение не включено — смотрю только интернет и базу"
    rs = research(item, look, use_web=use_web)
    dec = decide(item, rs, cfg)
    if err and not dec.get("error"):
        dec["error"] = err
    sources = [s["url"] for s in (rs["web"].get("sources") or [])][:6]
    return {"look": look, "brand": rs["brand"], "what": rs["what"], "web": rs["web"], "info": rs["info"],
            "comps": rs["comps"], "catalog": rs.get("catalog") or "", "decision": dec, "sources": sources, "error": err,
            "elapsed_sec": round(time.time() - t0, 1), "at": time.strftime("%Y-%m-%d %H:%M")}


def lookup(query: str, cfg: dict | None = None) -> dict:
    """🔎 «Пробить цену»: бренд/вещь текстом → розница и б/у из интернета + похожие в базе + краткий итог."""
    from app import query_intent
    from app.matcher import detect_brand

    q = re.sub(r"\s+", " ", (query or "").strip())[:120]
    if not q:
        return {"ok": False, "error": "Введите бренд и вещь, например «Stone Island куртка»"}
    from app import catalog

    brand = detect_brand(q)
    if not brand:
        hit = catalog.find_models(q, limit=1)  # v5.9 📚 «геобаскеты» → Rick Owens Geobasket
        if hit:
            brand = hit[0][0]
            q_full = f"{brand} {hit[0][1].name}"
            q = q if brand.lower() in q.lower() else q_full
    what = re.sub(re.escape(brand), "", q, flags=re.I).strip() if brand else ""
    if brand:
        for al in sorted({a for a in _aliases_for(brand)}, key=len, reverse=True):
            what = re.sub(r"(?i)(?<![\wа-яё])" + re.escape(al) + r"(?![\wа-яё])", "", what).strip()
    kind = query_intent.detect_kind(q)
    item = {"brand": brand or q, "kind": kind, "category": "footwear" if kind == "footwear" else "",
            "title": q, "price": 0}
    web = price_lookup(brand or q, what)
    info = brand_info(brand) if brand else ""
    comps = similar_local(item)
    _, resale, src = fallback_prices(item, web, comps, brand)
    card = catalog.brand_card(brand) if brand else None
    band = catalog.price_band(brand, q) if brand else (0, 0, "")
    return {"ok": True, "query": q, "brand": brand, "what": what, "kind": kind, "web": web, "info": info,
            "comps": comps, "resale": resale, "resale_source": src,
            "catalog": ({"segment": card["segment"], "band": [band[0], band[1]], "band_of": band[2],
                         "tells": card["tells"],
                         "models": [m["name"] for m in card["models"]][:12]} if card else None),
            "internet": bool(web.get("sources")) or bool(info)}


def _aliases_for(brand: str) -> list[str]:
    from app.config import BRAND_ALIASES

    return [a for a, b in BRAND_ALIASES.items() if b == brand and len(a) >= 3]


def short_label(res: dict) -> str:
    """Строка для бейджа/Telegram: «брать · перепродажа ~25 000 ₽ · +12 000 ₽»."""
    dec = res.get("decision") or {}
    parts = [dec.get("verdict") or ""]
    if dec.get("resale"):
        parts.append(f"перепродажа ~{int(dec['resale']):,} ₽".replace(",", " "))
    if dec.get("profit") is not None and dec.get("profit"):
        parts.append(f"{'+' if dec['profit'] > 0 else ''}{int(dec['profit']):,} ₽".replace(",", " "))
    return " · ".join(p for p in parts if p)


def modelfile() -> str:
    """Тот же «Авто-Охотник» текстом Modelfile — для Ollama старше 0.5 (без полей from/system в /api/create)."""
    params = "\n".join(f"PARAMETER {k} {v}" for k, v in HUNTER_PARAMS.items())
    system = system_prompt().replace('"""', "''")
    return f'FROM {HUNTER_BASE}\nSYSTEM """{system}"""\n{params}\n'
