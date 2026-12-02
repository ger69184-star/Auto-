"""
Подбор по фото через перцептивный хеш (pHash).

Почему pHash, а не тяжёлые нейросети (CLIP и т.п.):
  * не требует скачивания моделей (офлайн, легко),
  * отлично ловит ОДИНАКОВЫЕ / почти одинаковые фото вещи (кейс перекупа:
    найти тот же предмет, выставленный подешевле/в другом городе),
  * быстро и дёшево по ресурсам.

Хеш — это битовая строка; «расстояние Хэмминга» между двумя хешами =
число различающихся бит. 0 — одинаковые фото, ~64 — совсем разные.
Порог ~12 даёт хороший баланс «похоже».
"""
import io
import logging

from PIL import Image
import imagehash

from app import fetcher

log = logging.getLogger("vision")


def phash_bytes(data: bytes) -> str | None:
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
        return str(imagehash.phash(img))
    except Exception as e:  # noqa: BLE001
        log.warning("phash_bytes не удался: %s", e)
        return None


def phash_url(url: str, timeout: int = 15) -> str | None:
    try:
        resp = fetcher.fetch(url, timeout=timeout)
        if resp is None or resp.status_code != 200:
            return None
        return phash_bytes(resp.content)
    except Exception as e:  # noqa: BLE001
        log.warning("phash_url не удался %s: %s", url, e)
        return None


def phash_file(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            return phash_bytes(f.read())
    except Exception as e:  # noqa: BLE001
        log.warning("phash_file не удался: %s", e)
        return None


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
    """Возвращает процент похожести (0–100) или None."""
    d = hamming(a, b)
    if d is None:
        return None
    return round(max(0.0, 1 - d / 64.0) * 100, 1)


def make_sample_image(seed: int) -> bytes:
    """
    Детерминированно генерирует PNG-картинку по seed (для демо/превью).
    Позволяет тестировать поиск по фото полностью офлайн: один и тот же seed
    даёт одинаковое изображение и, значит, одинаковый перцептивный хеш.
    """
    import io
    import random

    from PIL import Image, ImageDraw

    rnd = random.Random(seed)
    base = (rnd.randint(0, 255), rnd.randint(0, 255), rnd.randint(0, 255))
    img = Image.new("RGB", (200, 200), base)
    d = ImageDraw.Draw(img)
    for _ in range(6):
        x, y = rnd.randint(20, 160), rnd.randint(20, 160)
        d.ellipse([x, y, x + 30, y + 30], fill=(rnd.randint(0, 255),) * 3)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()
