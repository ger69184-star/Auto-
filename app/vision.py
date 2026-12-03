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


# --- Детектор каталожного фото ---------------------------------------------------------
WHITE_LEVEL = 245          # RGB > 245 по всем каналам = «студийный белый»
CATALOG_BORDER_MIN = 0.86  # доля белых пикселей в рамке кадра, начиная с которой фото — каталожное
CATALOG_CENTER_MAX = 0.93  # в центре должен быть объект (иначе это просто пустая/засвеченная картинка)


def white_stats(img: Image.Image, size: int = 96, band: float = 0.08) -> tuple[float, float]:
    """(доля белых пикселей в рамке кадра, доля белых пикселей в центре)."""
    im = img.convert("RGB").resize((size, size), Image.Resampling.BILINEAR)
    px = im.load()
    b = max(2, int(size * band))
    border_total = border_white = center_total = center_white = 0
    c0, c1 = int(size * 0.3), int(size * 0.7)
    for y in range(size):
        for x in range(size):
            r, g, bl = px[x, y]
            white = r > WHITE_LEVEL and g > WHITE_LEVEL and bl > WHITE_LEVEL
            if x < b or y < b or x >= size - b or y >= size - b:
                border_total += 1
                border_white += white
            elif c0 <= x < c1 and c0 <= y < c1:
                center_total += 1
                center_white += white
    return (border_white / border_total if border_total else 0.0,
            center_white / center_total if center_total else 0.0)


def is_catalog_image(img: Image.Image) -> tuple[bool, float]:
    border, center = white_stats(img)
    return (border >= CATALOG_BORDER_MIN and center <= CATALOG_CENTER_MAX), round(border, 3)


def photo_check_bytes(data: bytes) -> dict | None:
    """pHash + признак каталожного фото по одной загрузке картинки."""
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception as e:  # noqa: BLE001
        log.debug("photo_check_bytes: %s", e)
        return None
    catalog, border = is_catalog_image(img)
    return {"image_hash": _compute_phash(img), "catalog_photo": 1 if catalog else 0, "white_border": border}


def photo_check_url(url: str, timeout: int = 8) -> dict | None:
    if not url or not url.startswith("http"):
        return None
    resp = fetcher.fetch_binary(url, timeout=timeout)
    if resp is None or resp.status_code != 200 or not resp.content:
        return None
    return photo_check_bytes(resp.content)


def check_items_inplace(items: list[dict], limit: int = 30, max_workers: int = 8, only_brands: set | None = None) -> int:
    """
    Проверяет первое фото у лотов (до `limit` штук) и дописывает в них image_hash и catalog_photo.
    only_brands — проверять только эти бренды (хайп-бренды, где каталожное фото = красный флаг).
    Возвращает число проверенных фото.
    """
    todo = [
        it for it in items
        if str(it.get("image_url") or "").startswith("http")
        and it.get("catalog_photo") in (None, -1, "")
        and (only_brands is None or (it.get("brand") or "") in only_brands)
    ][: max(0, limit)]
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
                done += 1
    return done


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
