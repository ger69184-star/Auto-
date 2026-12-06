"""
Подбор дублей и похожих вещей по фотографии (64-битный DCT pHash)
без тяжёлых зависимостей scipy/PyWavelets — только Pillow + многопоточная догрузка.

v3.5: детектор каталожных фото (Poizon / 1688 / Weidian / сайт бренда): белый студийный фон —
по краям кадра почти все пиксели RGB > 245, а в центре есть объект. Без OpenCV, на Pillow.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
import io
import logging
import math

from PIL import Image

from app import fetcher

log = logging.getLogger("vision")

_N = 32
_K = 8
_COS = [
    [math.cos((2 * x + 1) * u * math.pi / (2 * _N)) for x in range(_N)]
    for u in range(_K)
]


def _compute_phash(img: Image.Image) -> str:
    """Классический 64-битный перцептивный хеш (32x32 LANCZOS -> 8x8 2D DCT -> медиана AC)."""
    g = img.convert("L").resize((_N, _N), Image.Resampling.LANCZOS)
    px = g.tobytes()

    tmp = [[0.0] * _K for _ in range(_N)]
    for y in range(_N):
        base = y * _N
        for v in range(_K):
            cv = _COS[v]
            s = 0.0
            for x in range(_N):
                s += px[base + x] * cv[x]
            tmp[y][v] = s

    dct: list[float] = []
    for u in range(_K):
        cu = _COS[u]
        for v in range(_K):
            s = 0.0
            for y in range(_N):
                s += tmp[y][v] * cu[y]
            dct.append(s)

    ac_sorted = sorted(dct[1:])
    # Медиана по 63 AC-коэффициентам (индекс 31)
    med = ac_sorted[len(ac_sorted) // 2]
    bits = 0
    for val in dct:
        bits = (bits << 1) | (1 if val > med else 0)
    return f"{bits:016x}"


def phash_bytes(data: bytes) -> str | None:
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
        return _compute_phash(img)
    except Exception as e:  # noqa: BLE001
        log.debug("phash_bytes: %s", e)
        return None


# --- Детектор каталожного фото (v4.0: рамка 10 px, белый ИЛИ однородный студийный серый > 65%) --------
WHITE_LEVEL = 242          # RGB > 242 по всем каналам = «студийный белый» (Weidian / 1688 / Poizon)
CATALOG_BORDER_MIN = 0.65  # доля фоновых пикселей в 10-пиксельной рамке, начиная с которой фото — каталожное
CATALOG_CENTER_MAX = 0.90  # в центре должен быть объект (иначе это просто пустая/засвеченная картинка)
FRAME_PX = 10
ANALYSIS_SIDE = 320
GRAY_MIN_L = 150           # студийный серый: светлый, почти без цвета и однородный
GRAY_MAX_SAT = 14
GRAY_MAX_STD = 9.0


def _analysis_image(img: Image.Image) -> Image.Image:
    im = img.convert("RGB")
    w, h = im.size
    k = ANALYSIS_SIDE / max(1, w, h)
    if k < 1:
        im = im.resize((max(24, int(w * k)), max(24, int(h * k))), Image.Resampling.BILINEAR)
    return im


def background_stats(img: Image.Image) -> dict:
    """
    Доли «фона» в 10-пиксельной рамке и в центре кадра.
    white — RGB > 242; gray — однородный светлый серый фон (низкая насыщенность, малый разброс яркости).
    """
    im = _analysis_image(img)
    w, h = im.size
    px = im.load()
    f = min(FRAME_PX, max(2, min(w, h) // 8))
    frame: list[tuple[int, int, int]] = []
    for y in range(h):
        if y < f or y >= h - f:
            frame.extend(px[x, y] for x in range(w))
        else:
            frame.extend(px[x, y] for x in range(f))
            frame.extend(px[x, y] for x in range(w - f, w))
    n = len(frame) or 1
    white = sum(1 for r, g, b in frame if r > WHITE_LEVEL and g > WHITE_LEVEL and b > WHITE_LEVEL)
    lum = sorted((r * 299 + g * 587 + b * 114) // 1000 for r, g, b in frame)
    med = lum[len(lum) // 2]
    near = [(r, g, b) for r, g, b in frame
            if abs((r * 299 + g * 587 + b * 114) // 1000 - med) <= 10 and max(r, g, b) - min(r, g, b) <= GRAY_MAX_SAT]
    gray_ratio = len(near) / n if med >= GRAY_MIN_L else 0.0
    if near:
        ls = [(r * 299 + g * 587 + b * 114) / 1000 for r, g, b in near]
        mean = sum(ls) / len(ls)
        std = math.sqrt(sum((v - mean) ** 2 for v in ls) / len(ls))
    else:
        std = 99.0
    # центр: доля пикселей, похожих на фон (белый или цвет рамки)
    c0x, c1x, c0y, c1y = int(w * 0.3), int(w * 0.7), int(h * 0.3), int(h * 0.7)
    ctotal = cbg = 0
    for y in range(c0y, c1y):
        for x in range(c0x, c1x):
            r, g, b = px[x, y]
            ctotal += 1
            l_ = (r * 299 + g * 587 + b * 114) // 1000
            if (r > WHITE_LEVEL and g > WHITE_LEVEL and b > WHITE_LEVEL) or (
                    abs(l_ - med) <= 10 and max(r, g, b) - min(r, g, b) <= GRAY_MAX_SAT and med >= GRAY_MIN_L):
                cbg += 1
    return {
        "white": round(white / n, 3),
        "gray": round(gray_ratio, 3) if std <= GRAY_MAX_STD else 0.0,
        "gray_std": round(std, 1),
        "center_bg": round(cbg / ctotal, 3) if ctotal else 1.0,
    }


def white_stats(img: Image.Image, size: int = 96, band: float = 0.08) -> tuple[float, float]:
    """Совместимость v3.5: (доля белых пикселей в рамке, доля фона в центре)."""
    st = background_stats(img)
    return st["white"], st["center_bg"]


def is_catalog_image(img: Image.Image) -> tuple[bool, float]:
    st = background_stats(img)
    border = max(st["white"], st["gray"])
    return (border > CATALOG_BORDER_MIN and st["center_bg"] <= CATALOG_CENTER_MAX), round(border, 3)


# --- v4.0: цветовая сигнатура для «Подбора по фото» ----------------------------------------
# 4 ахроматических корзины (чёрный / тёмно-серый / светло-серый / белый) + 12 оттенков × 2 насыщенности = 28
_HUE_NAMES = ("красный", "оранжевый", "жёлтый", "салатовый", "зелёный", "бирюзовый", "голубой", "синий",
              "синий", "фиолетовый", "розовый", "малиновый")
_ACHRO_NAMES = ("чёрный", "тёмно-серый", "светло-серый", "белый")
SIG_BINS = 28


def color_signature(img: Image.Image) -> list[float]:
    """Гистограмма цветов центральной части кадра (там, где вещь) — доли по 28 корзинам."""
    im = img.convert("RGB")
    w, h = im.size
    im = im.crop((int(w * 0.18), int(h * 0.12), int(w * 0.82), int(h * 0.92))).resize((48, 48), Image.Resampling.BILINEAR)
    hsv = im.convert("HSV")
    bins = [0.0] * SIG_BINS
    bg = [0.0] * SIG_BINS
    rgb = im.load()
    hp = hsv.load()
    for hh, ss, vv, r, g, b in ((*hp[x, y], *rgb[x, y]) for y in range(48) for x in range(48)):
        # студийный белый фон не должен «перевешивать» цвет вещи
        is_bg = r > WHITE_LEVEL and g > WHITE_LEVEL and b > WHITE_LEVEL
        if ss < 46 or vv < 46:
            k = 0 if vv < 64 else 1 if vv < 128 else 2 if vv < 215 else 3
        else:
            k = 4 + (int(hh / 256 * 12) % 12) * 2 + (1 if ss >= 128 else 0)
        (bg if is_bg else bins)[k] += 1
    total = sum(bins)
    if total < 48 * 48 * 0.15:  # почти всё — белый фон: берём как есть
        bins = [a + b for a, b in zip(bins, bg, strict=True)]
        total = sum(bins)
    return [x / total for x in bins] if total else bins


def sig_to_hex(sig: list[float]) -> str:
    return "".join(f"{min(255, int(round(x * 255))):02x}" for x in sig)


def sig_from_hex(hx: str) -> list[float] | None:
    if not hx or len(hx) != SIG_BINS * 2:
        return None
    try:
        vals = [int(hx[i:i + 2], 16) / 255 for i in range(0, len(hx), 2)]
    except ValueError:
        return None
    t = sum(vals)
    return [v / t for v in vals] if t else None


def color_names(sig: list[float] | None, top: int = 3) -> list[dict]:
    if not sig:
        return []
    named: dict[str, float] = {}
    for i, v in enumerate(sig):
        if i < 4:
            name = _ACHRO_NAMES[i]
        else:
            hue_i, sat_hi = (i - 4) // 2, (i - 4) % 2
            name = _HUE_NAMES[hue_i]
            if not sat_hi and hue_i in (0, 1, 2):
                name = "бежевый/коричневый"
            elif not sat_hi and hue_i in (3, 4):
                name = "хаки/оливковый"
        named[name] = named.get(name, 0.0) + v
    best = sorted(named.items(), key=lambda kv: -kv[1])
    return [{"name": n, "pct": int(round(v * 100))} for n, v in best[:top] if v >= 0.08]


def hist_intersection(a: list[float] | None, b: list[float] | None) -> float | None:
    if not a or not b or len(a) != len(b):
        return None
    return sum(min(x, y) for x, y in zip(a, b, strict=True))


def visual_similarity(ref_hash: str, ref_sig: list[float] | None, hash_: str, sig_hex: str) -> dict | None:
    """
    Комбинированное сходство 0..100: силуэт/композиция (pHash) + цвета вещи (гистограмма).
    «Тот же снимок» — pHash-расстояние ≤ 8 (украденное/повторное фото).
    """
    d = hamming(ref_hash, hash_) if ref_hash and hash_ else None
    hi = hist_intersection(ref_sig, sig_from_hex(sig_hex)) if ref_sig and sig_hex else None
    if d is None and hi is None:
        return None
    ph = max(0.0, (1 - d / 64.0 - 0.5) / 0.5) if d is not None else None
    if ph is not None and hi is not None:
        score = 0.62 * hi + 0.38 * ph
    else:
        score = hi if hi is not None else ph
    # «тот же снимок» — только если и цвета совпадают (pHash считается по яркости и не видит перекраску)
    same_shot = d is not None and d <= 8 and (hi is None or hi >= 0.55)
    if same_shot:
        score = max(score, 0.96 - d * 0.01)
    return {"score": int(round(score * 100)), "distance": d, "color_match": None if hi is None else int(round(hi * 100)),
            "same_shot": same_shot}


def analyze_image(img: Image.Image) -> dict:
    catalog, border = is_catalog_image(img)
    sig = color_signature(img)
    return {
        "image_hash": _compute_phash(img),
        "catalog_photo": 1 if catalog else 0,
        "white_border": border,
        "image_sig": sig_to_hex(sig),
        "colors": color_names(sig),
    }


def photo_check_bytes(data: bytes) -> dict | None:
    """pHash + каталожное фото + цветовая сигнатура по одной загрузке картинки."""
    try:
        img = Image.open(io.BytesIO(data))
        img.draft("RGB", (640, 640))
        img = img.convert("RGB")
    except Exception as e:  # noqa: BLE001
        log.debug("photo_check_bytes: %s", e)
        return None
    return analyze_image(img)


def photo_check_url(url: str, timeout: int = 8) -> dict | None:
    if not url or not url.startswith("http"):
        return None
    resp = fetcher.fetch_binary(url, timeout=timeout)
    if resp is None or resp.status_code != 200 or not resp.content:
        return None
    return photo_check_bytes(resp.content)


def check_items_inplace(
    items: list[dict],
    limit: int = 30,
    max_workers: int = 8,
    only_brands: set | None = None,
    priority_brands: set | None = None,
) -> int:
    """
    Ступень 3 конвейера: проверяет первое фото у лотов (до `limit` штук) и дописывает image_hash,
    catalog_photo и image_sig. only_brands — только эти бренды; priority_brands — эти бренды проверяются первыми
    (хайп, где каталожное фото = красный флаг), остальные — пока не исчерпан лимит.
    Возвращает число проверенных фото.
    """
    cand = [
        it for it in items
        if str(it.get("image_url") or "").startswith("http")
        and (it.get("catalog_photo") in (None, -1, "") or not it.get("image_hash") or not it.get("image_sig"))
        and (only_brands is None or (it.get("brand") or "") in only_brands)
    ]
    if priority_brands:
        cand.sort(key=lambda it: 0 if (it.get("brand") or "") in priority_brands else 1 if it.get("brand") else 2)
    todo = cand[: max(0, limit)]
    if not todo:
        return 0
    done = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        fut_map = {pool.submit(photo_check_url, str(it["image_url"]), 6): it for it in todo}
        for fut in as_completed(fut_map):
            it = fut_map[fut]
            try:
                res = fut.result()
            except Exception:
                continue
            if res:
                it["catalog_photo"] = res["catalog_photo"]
                it["image_hash"] = it.get("image_hash") or res["image_hash"]
                it["image_sig"] = res.get("image_sig") or it.get("image_sig") or ""
                done += 1
    return done


def collapse_photo_dupes(items: list[dict], max_distance: int = 4) -> tuple[list[dict], int]:
    """
    v4.0: одно и то же фото, залитое разными объявлениями/аккаунтами/городами в одном скане, — оставляем
    один (самый дешёвый) лот и пишем ему photo_dupes = сколько копий нашли. Остальные скрываются.
    """
    groups: list[list[dict]] = []
    for it in items:
        h = it.get("image_hash") or ""
        if not informative_hash(h):
            groups.append([it])
            continue
        for g in groups:
            gh = g[0].get("image_hash") or ""
            d = hamming(h, gh) if gh else None
            if d is not None and d <= max_distance and same_brand(it, g[0]):
                g.append(it)
                break
        else:
            groups.append([it])
    out: list[dict] = []
    hidden = 0
    for g in groups:
        if len(g) > DUPE_GROUP_MAX:
            # v4.5: одна «картинка» у 7+ лотов — заглушка площадки / сбой загрузки, а не перезалив: ничего не прячем
            out.extend(g)
            continue
        best = min(g, key=lambda x: (x.get("price") or 10**9))
        if len(g) > 1:
            best["photo_dupes"] = max(int(best.get("photo_dupes") or 0), len(g) - 1)
            hidden += len(g) - 1
        out.append(best)
    return out, hidden


DUPE_GROUP_MAX = 6


def informative_hash(h: str) -> bool:
    """
    v4.5: хеш годится для поиска дублей, только если в нём есть «рисунок» (8–56 единиц из 64). Однотонные
    картинки (заглушки, пустые превью, засвеченные фото) дают почти одинаковые хеши у совершенно разных вещей.
    """
    if not h:
        return False
    try:
        n = bin(int(h, 16)).count("1")
    except ValueError:
        return False
    return 8 <= n <= 56


def same_brand(a: dict, b: dict) -> bool:
    ba, bb = (a.get("brand") or "").strip().lower(), (b.get("brand") or "").strip().lower()
    return not ba or not bb or ba == bb


def phash_url(url: str, timeout: int = 8) -> str | None:
    if not url or not url.startswith("http"):
        return None
    resp = fetcher.fetch_binary(url, timeout=timeout)
    if resp is None or resp.status_code != 200 or not resp.content:
        return None
    return phash_bytes(resp.content)


def batch_photo_check(items: list[dict], max_workers: int = 8) -> dict[int, dict]:
    """
    Параллельно скачивает превью лотов без хеша (или без проверки каталожности)
    и возвращает {listing_id: {"image_hash": ..., "catalog_photo": 0|1, "white_border": ...}}.
    """
    todo = [
        (int(it["id"]), str(it["image_url"]))
        for it in items
        if (not it.get("image_hash") or it.get("catalog_photo") in (None, -1, ""))
        and str(it.get("image_url") or "").startswith("http")
    ]
    if not todo:
        return {}
    out: dict[int, dict] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        fut_map = {pool.submit(photo_check_url, url, 8): lid for lid, url in todo}
        for fut in as_completed(fut_map):
            lid = fut_map[fut]
            try:
                res = fut.result()
            except Exception:
                continue
            if res:
                out[lid] = res
    return out


def batch_compute_hashes(items: list[dict], max_workers: int = 8) -> dict[int, str]:
    """Совместимость: {listing_id: hash_str} для лотов без хеша."""
    no_hash = [it for it in items if not it.get("image_hash")]
    return {lid: r["image_hash"] for lid, r in batch_photo_check(no_hash, max_workers).items() if r.get("image_hash")}


def hamming(a: str, b: str) -> int | None:
    if not a or not b:
        return None
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except ValueError:
        if len(a) == len(b):
            return sum(x != y for x, y in zip(a, b, strict=True))
        return None


def similarity(a: str, b: str) -> float | None:
    d = hamming(a, b)
    if d is None:
        return None
    return round(max(0.0, 1 - d / 64.0) * 100, 1)
