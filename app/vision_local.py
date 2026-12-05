"""
👁️ Зрение v4.3 — локальный осмотр ВСЕХ фото лота (Pillow + numpy, без внешних сервисов).

Раньше проверялось только первое фото и только «белый фон или нет». Теперь по каждому снимку (до 6 штук):
  * студийный/каталожный кадр (Poizon / 1688 / сайт бренда) против живого фото в квартире;
  * крупный план бирки/этикетки (светлый прямоугольник с мелким тёмным текстом) и крупные планы деталей
    (фактура ткани, швы, фурнитура заполняют кадр);
  * человек в кадре (модель на каталожном фото / примерка);
  * коллаж из нескольких фото (стиль магазинов и байеров);
  * размер и резкость (мелкие или размытые фото, где ничего не разглядеть);
  * один и тот же интерьер на разных фото → вещь снята самим продавцом;
  * повтор снимков внутри лота и «чужие» фото — тот же снимок у другого продавца в базе.

Итог — словарь `local`, который 🤖 ИИ-антиреплика превращает в «визуальные» улики (они весят больше текста).
"""
from __future__ import annotations

import io
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

try:
    import numpy as np

    AVAILABLE = True
except ImportError:  # numpy не установлен (старый update.bat) — осмотр фото просто выключается
    np = None  # type: ignore[assignment]
    AVAILABLE = False
from PIL import Image

from app import fetcher, vision

log = logging.getLogger("vision_local")

VERSION = 1
MAX_PHOTOS = 6
SIDE = 384


def _prep(img: Image.Image) -> Image.Image:
    im = img.convert("RGB")
    w, h = im.size
    k = SIDE / max(1, w, h)
    if k < 1:
        im = im.resize((max(32, int(w * k)), max(32, int(h * k))), Image.Resampling.BILINEAR)
    return im


def _border_mask(h: int, w: int, frac: float = 0.10) -> np.ndarray:
    f = max(4, int(min(h, w) * frac))
    m = np.zeros((h, w), dtype=bool)
    m[:f, :] = True
    m[-f:, :] = True
    m[:, :f] = True
    m[:, -f:] = True
    return m


def _bg_signature(rgb: np.ndarray, mask: np.ndarray) -> list[float]:
    """Грубая гистограмма цветов фона (рамки): 4×4×4 = 64 корзины — для сравнения «одна и та же обстановка»."""
    px = rgb[mask]
    if px.size == 0:
        return []
    q = (px // 64).astype(np.int32)
    idx = q[:, 0] * 16 + q[:, 1] * 4 + q[:, 2]
    hist = np.bincount(idx, minlength=64).astype(np.float64)
    s = hist.sum()
    return (hist / s).round(4).tolist() if s else []


def _collage(gray: np.ndarray) -> bool:
    """Коллаж: внутри кадра есть ровная однотонная полоса во всю ширину/высоту, а по обе стороны — содержимое."""
    h, w = gray.shape
    for arr, n in ((gray, h), (gray.T, w)):
        std = arr.std(axis=1)
        flat = std < 3.0
        busy = std > 18.0
        lo, hi = int(n * 0.2), int(n * 0.8)
        for i in range(lo, hi):
            if flat[i] and busy[max(0, i - int(n * 0.15)):i].any() and busy[i + 1:i + 1 + int(n * 0.15)].any():
                # полоса должна быть не шире 6 % кадра и разделять два «занятых» блока
                run = 1
                while i + run < hi and flat[i + run]:
                    run += 1
                if run <= max(2, int(n * 0.06)):
                    above = busy[:i].mean() if i else 0
                    below = busy[i + run:].mean() if i + run < n else 0
                    if above > 0.35 and below > 0.35:
                        return True
    return False


def _tag_like(gray: np.ndarray, sat: np.ndarray, edges: np.ndarray) -> bool:
    h, w = gray.shape
    light = (gray > 175) & (sat < 45)
    frac = float(light.mean())
    if frac < 0.08 or frac > 0.85:
        return False
    rows = np.where(light.mean(axis=1) > 0.25)[0]
    cols = np.where(light.mean(axis=0) > 0.25)[0]
    if len(rows) < h * 0.15 or len(cols) < w * 0.12:
        return False
    y0, y1, x0, x1 = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
    box_g = gray[y0:y1, x0:x1]
    box_l = light[y0:y1, x0:x1]
    if box_l.mean() < 0.75:  # ярлык — сплошной светлый прямоугольник, а не узор/блики на светлой вещи
        return False
    if (y1 - y0) > h * 0.85 and (x1 - x0) > w * 0.85:  # светлое во весь кадр — это светлая вещь/фон, а не бирка
        return False
    text = float((box_g < 125).mean())
    eb = edges[max(0, y0):min(edges.shape[0], y1), max(0, x0):min(edges.shape[1], x1)]
    edge_box = float(eb.mean()) if eb.size else 0.0
    return 0.01 <= text <= 0.30 and edge_box >= 0.05


def inspect_image(img: Image.Image, orig_size: tuple[int, int] | None = None) -> dict:
    im = _prep(img)
    rgb = np.asarray(im, dtype=np.int32)
    h, w, _ = rgb.shape
    gray = (rgb[..., 0] * 299 + rgb[..., 1] * 587 + rgb[..., 2] * 114) / 1000.0
    mx = rgb.max(axis=2)
    mn = rgb.min(axis=2)
    sat = (mx - mn).astype(np.float32)

    # контуры (градиент яркости)
    gx = np.abs(np.diff(gray, axis=1))[:-1, :]
    gy = np.abs(np.diff(gray, axis=0))[:, :-1]
    edges = (gx > 22) | (gy > 22)
    eh, ew = edges.shape
    border = _border_mask(eh, ew)
    c0y, c1y, c0x, c1x = int(eh * 0.25), int(eh * 0.75), int(ew * 0.25), int(ew * 0.75)
    edge_border = float(edges[border].mean())
    edge_center = float(edges[c0y:c1y, c0x:c1x].mean())

    bmask = _border_mask(h, w)
    border_px = rgb[bmask].astype(np.float32)
    border_color_std = float(border_px.std(axis=0).mean()) if border_px.size else 0.0

    catalog, white_border = vision.is_catalog_image(im)
    studio = bool(catalog)
    live = (not studio) and (edge_border > 0.05 or border_color_std > 26)

    # резкость: дисперсия лапласиана
    g = gray
    lap = 4 * g[1:-1, 1:-1] - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
    sharp = float(lap.var())

    # бирка/этикетка крупным планом: светлое бесцветное «пятно» (ярлык) заметного размера, внутри — мелкий тёмный текст
    tag_like = (not studio) and _tag_like(gray, sat, edges)
    # крупный план детали: объект заполняет кадр, много фактуры и по краям, и в центре (нет «пустого» фона)
    detail = (not studio) and edge_center >= 0.16 and edge_border >= 0.10 and not tag_like

    # кожа (человек в кадре): YCbCr-диапазон
    r, gg, b = rgb[..., 0].astype(np.float32), rgb[..., 1].astype(np.float32), rgb[..., 2].astype(np.float32)
    y = 0.299 * r + 0.587 * gg + 0.114 * b
    cb = 128 - 0.168736 * r - 0.331264 * gg + 0.5 * b
    cr = 128 + 0.5 * r - 0.418688 * gg - 0.081312 * b
    skin = float(((cr > 138) & (cr < 172) & (cb > 82) & (cb < 128) & (y > 70)).mean())
    person = 0.10 < skin < 0.45  # больше — это ткань телесного цвета, а не человек

    ow, oh = orig_size or img.size
    return {
        "studio": studio,
        "white_border": white_border,
        "live": bool(live),
        "tag": bool(tag_like),
        "detail": bool(detail),
        "person": bool(person),
        "collage": _collage(gray),
        "sharp": int(sharp),
        "blurry": (not studio) and sharp < 25,  # гладкий студийный фон — не «размытость»
        "lowres": max(ow, oh) < 420,
        "w": int(ow),
        "h": int(oh),
        "edge_border": round(edge_border, 3),
        "edge_center": round(edge_center, 3),
        "skin": round(skin, 3),
        "hash": vision._compute_phash(im),
        "bg": _bg_signature(rgb, bmask),
    }


def inspect_bytes(data: bytes) -> dict | None:
    if not AVAILABLE:
        return None
    try:
        img = Image.open(io.BytesIO(data))
        size = img.size
        img.draft("RGB", (SIDE * 2, SIDE * 2))
        img = img.convert("RGB")
    except Exception as e:  # noqa: BLE001
        log.debug("inspect_bytes: %s", e)
        return None
    return inspect_image(img, size)


def _download(url: str, timeout: int = 8) -> bytes | None:
    if not url or not str(url).startswith("http"):
        return None
    resp = fetcher.fetch_binary(url, timeout=timeout)
    if resp is None or resp.status_code != 200 or not resp.content:
        return None
    return resp.content


def _hist_inter(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return float(sum(min(x, y) for x, y in zip(a, b, strict=True)))


def _near(a: str, b: str, max_dist: int) -> bool:
    d = vision.hamming(a, b)
    return d is not None and d <= max_dist


def summarize(per: list[dict], foreign: list[dict] | None = None) -> dict:
    """Сводка по всем фото лота → признаки для ИИ-антиреплики."""
    n = len(per)
    out: dict = {"v": VERSION, "photos": n, "ts": int(time.time())}
    if not n:
        return out
    studio = sum(1 for p in per if p["studio"])
    live = sum(1 for p in per if p["live"])
    # уникальные снимки (одно и то же фото, залитое дважды, не считаем)
    uniq: list[dict] = []
    for p in per:
        if not any(_near(p["hash"], u["hash"], 5) for u in uniq):
            uniq.append(p)
    lives = [p for p in uniq if p["live"] and p.get("bg")]
    consistency = None
    if len(lives) >= 2:
        pairs = [(a, b) for i, a in enumerate(lives) for b in lives[i + 1:]]
        consistency = int(round(100 * sum(_hist_inter(a["bg"], b["bg"]) for a, b in pairs) / len(pairs)))
    out.update({
        "unique": len(uniq),
        "studio": studio,
        "live": live,
        "tags": sum(1 for p in uniq if p["tag"]),
        "details": sum(1 for p in uniq if p["detail"]),
        "people": sum(1 for p in uniq if p["person"]),
        "people_studio": sum(1 for p in uniq if p["person"] and p["studio"]),
        "collage": sum(1 for p in uniq if p["collage"]),
        "lowres": sum(1 for p in uniq if p["lowres"]),
        "blurry": sum(1 for p in uniq if p["blurry"]),
        "consistency": consistency,
        "same_setting": consistency is not None and consistency >= 55,
        "foreign": (foreign or [])[:3],
        "per_photo": [{k: p[k] for k in ("studio", "live", "tag", "detail", "person", "collage", "blurry", "lowres", "w", "h")}
                      for p in per],
        "hashes": [p["hash"] for p in per],
    })
    out["notes"] = notes(out)
    return out


def notes(loc: dict) -> list[str]:
    """Человеческие пояснения к осмотру (для карточки лота)."""
    n = int(loc.get("photos") or 0)
    if not n:
        return ["фото не удалось загрузить"]
    res: list[str] = [f"осмотрено фото: {n} (уникальных {loc.get('unique', n)})"]
    if loc.get("studio"):
        res.append(f"студийных/каталожных: {loc['studio']}")
    if loc.get("live"):
        res.append(f"живых (квартира, улица): {loc['live']}" + (" — одна обстановка" if loc.get("same_setting") else ""))
    if loc.get("tags"):
        res.append(f"крупный план бирки/этикетки: {loc['tags']}")
    if loc.get("details"):
        res.append(f"крупные планы деталей: {loc['details']}")
    if loc.get("people_studio"):
        res.append("модель на студийном фото (как в каталоге)")
    if loc.get("collage"):
        res.append("коллаж из нескольких фото")
    if loc.get("lowres") or loc.get("blurry"):
        res.append(f"мелких/размытых: {max(int(loc.get('lowres') or 0), int(loc.get('blurry') or 0))}")
    for f in loc.get("foreign") or []:
        res.append(f"тот же снимок у другого продавца: «{str(f.get('title') or '')[:40]}»")
    return res


def inspect_urls(urls: list[str], limit: int = MAX_PHOTOS, max_workers: int = 6, timeout: int = 8) -> list[dict]:
    """Скачивает и осматривает до `limit` фото (порядок как в объявлении)."""
    urls = [u for u in (urls or []) if str(u or "").startswith("http")]
    seen: set[str] = set()
    todo = []
    for u in urls:
        if u not in seen:
            seen.add(u)
            todo.append(u)
        if len(todo) >= limit:
            break
    if not todo:
        return []
    res: dict[int, dict] = {}
    with ThreadPoolExecutor(max_workers=min(max_workers, len(todo))) as pool:
        futs = {pool.submit(_download, u, timeout): i for i, u in enumerate(todo)}
        for fu in as_completed(futs):
            i = futs[fu]
            try:
                data = fu.result()
            except Exception:  # noqa: BLE001
                data = None
            if data:
                r = inspect_bytes(data)
                if r:
                    r["url"] = todo[i]
                    res[i] = r
    return [res[i] for i in sorted(res)]


def inspect_listing(listing: dict, limit: int = MAX_PHOTOS, known_hashes: list[tuple] | None = None) -> dict:
    """
    Полный локальный осмотр лота. known_hashes — [(id, hash, seller_key, title, "source:external_id")] из базы
    для поиска «чужих» фото.
    """
    if not AVAILABLE:
        return {}
    imgs = listing.get("images") if isinstance(listing.get("images"), list) else []
    if not imgs and listing.get("image_url"):
        imgs = [listing["image_url"]]
    per = inspect_urls(imgs, limit=limit)
    foreign: list[dict] = []
    if per and known_hashes:
        my_id = listing.get("id") or listing.get("listing_id")
        my_ext = f"{listing.get('source') or 'avito'}:{listing.get('external_id') or ''}"
        my_seller = seller_key(listing)
        for p in per:
            for row in known_hashes:
                lid, h, skey, title = row[:4]
                ext = row[4] if len(row) > 4 else ""
                if lid == my_id or not h or (ext and ext == my_ext):
                    continue
                if my_seller and skey and skey == my_seller:
                    continue  # тот же продавец перезалил свой лот — это не кража фото
                d = vision.hamming(p["hash"], h)
                if d is not None and d <= 4:
                    foreign.append({"id": lid, "title": title, "distance": d})
                    break
    return summarize(per, foreign)


def seller_key(listing: dict) -> str:
    return str(listing.get("seller_id") or listing.get("seller_url") or listing.get("seller") or "").strip().lower()


def batch_inspect(items: list[dict], limit_items: int = 8, photos: int = 5, budget_sec: float = 18.0,
                  known_hashes: list[tuple] | None = None) -> int:
    """Осматривает фото у первых `limit_items` лотов параллельно (бюджет времени), пишет it['vision_local']."""
    todo = [it for it in items if not (isinstance(it.get("vision_local"), dict) and it["vision_local"].get("photos"))][:limit_items]
    if not todo or not AVAILABLE:
        return 0
    started = time.time()
    done = 0
    pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="eye")
    try:
        futs = {pool.submit(inspect_listing, it, photos, known_hashes): it for it in todo}
        for fu in as_completed(futs, timeout=max(1.0, budget_sec)):
            it = futs[fu]
            try:
                loc = fu.result()
            except Exception as e:  # noqa: BLE001
                log.debug("осмотр фото: %s", e)
                continue
            if loc.get("photos"):
                it["vision_local"] = loc
                done += 1
            if time.time() - started > budget_sec:
                break
    except Exception as e:  # noqa: BLE001 — TimeoutError из as_completed
        log.debug("осмотр фото: бюджет исчерпан (%s)", e)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return done
