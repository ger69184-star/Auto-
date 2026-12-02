"""
Подбор дублей и похожих вещей по фотографии (64-битный DCT pHash)
без тяжёлых зависимостей scipy/PyWavelets — только Pillow + многопоточная догрузка.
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


def phash_url(url: str, timeout: int = 8) -> str | None:
    if not url or not url.startswith("http"):
        return None
    resp = fetcher.fetch_binary(url, timeout=timeout)
    if resp is None or resp.status_code != 200 or not resp.content:
        return None
    return phash_bytes(resp.content)


def batch_compute_hashes(items: list[dict], max_workers: int = 8) -> dict[int, str]:
    """
    Параллельно скачивает превью и считает pHash для объявлений без хеша.
    Возвращает словарь {listing_id: hash_str}.
    """
    todo = [
        (int(it["id"]), str(it["image_url"]))
        for it in items
        if not it.get("image_hash") and str(it.get("image_url") or "").startswith("http")
    ]
    if not todo:
        return {}

    computed: dict[int, str] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        fut_map = {pool.submit(phash_url, url, 8): lid for lid, url in todo}
        for fut in as_completed(fut_map):
            lid = fut_map[fut]
            try:
                h = fut.result()
                if h:
                    computed[lid] = h
            except Exception:
                continue
    return computed


def hamming(a: str, b: str) -> int | None:
    if not a or not b:
        return None
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except ValueError:
        if len(a) == len(b):
            return sum(x != y for x, y in zip(a, b))
        return None


def similarity(a: str, b: str) -> float | None:
    d = hamming(a, b)
    if d is None:
        return None
    return round(max(0.0, 1 - d / 64.0) * 100, 1)
