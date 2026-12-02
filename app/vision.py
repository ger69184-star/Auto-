"""
Подбор по фото через перцептивный хеш (pHash).
Находит одинаковые или почти одинаковые фотографии вещей среди собранных объявлений Avito
(например, одна и та же вещь дешевле у другого продавца или в другом городе).
"""
import io
import logging

import imagehash
from PIL import Image

from app import fetcher

log = logging.getLogger("vision")


def phash_bytes(data: bytes) -> str | None:
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
        return str(imagehash.phash(img))
    except Exception as e:  # noqa: BLE001
        log.debug("phash_bytes не удался: %s", e)
        return None


def phash_url(url: str, timeout: int = 12) -> str | None:
    if not url or not url.startswith("http"):
        return None
    resp = fetcher.fetch_binary(url, timeout=timeout)
    if resp is None or resp.status_code != 200 or not resp.content:
        return None
    return phash_bytes(resp.content)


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
