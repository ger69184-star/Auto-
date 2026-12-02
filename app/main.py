"""
FastAPI-приложение Auto-Avito: API сканера + раздача веб-интерфейса.
Никаких демо-заглушек — работа напрямую с объявлениями Avito.
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from app import db, fetcher, scheduler, settings, vision
from app.avito import search_avito, unlock_avito_interactive
from app.config import AVITO_BASE, BRAND_ALIASES, known_brands
from app.importer import import_text
from app.models import FilterCreate, FilterUpdate, ImportRequest, ListingUpdate, ScanManual

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s", datefmt="%H:%M:%S")
# Убираем лишний шум в консоли от частых служебных запросов
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
log = logging.getLogger("app")

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = scheduler.start()
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(title="Auto-Avito — сканер выгодных вещей и обуви", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

db.init_db()


# ---------------------------------------------------------------------------
# Health & справочники
# ---------------------------------------------------------------------------
@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/brands")
def brands():
    return {"brands": known_brands()}


@app.get("/api/brand-aliases")
def brand_aliases():
    return {"aliases": BRAND_ALIASES}


# ---------------------------------------------------------------------------
# Ручной и автоматический скан Avito
# ---------------------------------------------------------------------------
@app.post("/api/scan/manual")
async def scan_manual(payload: ScanManual):
    """Ручной скан Avito прямо из верхней панели (одежда + обувь + анти-мусор)."""
    log.info(
        "Ручной скан: запрос=%r, тип=%s, регион=%s, стр=%s",
        payload.query or "(топ-бренды)", payload.item_type, payload.region, payload.pages,
    )
    res = await scheduler.run_manual_scan(payload.model_dump())
    if not res.get("skipped"):
        log.info(
            "Итог скана [%s]: сырых=%s, отсеяно мусора=%s, сохранено=%s (одежда=%s, обувь=%s)",
            res.get("engine"), res.get("raw_found"), res.get("junk_filtered"),
            res.get("stored"), res.get("clothing_count"), res.get("footwear_count"),
        )
    return res


@app.post("/api/scan/now")
async def scan_now():
    """Немедленный прогон всех включённых фильтров."""
    log.info("Запуск сканирования по всем включённым фильтрам...")
    return await scheduler.scan_all_filters()


@app.get("/api/scan/status")
def scan_status():
    """Возвращает локальный статус сканера БЕЗ сетевых запросов к Avito."""
    s = settings.load_settings()
    return {
        "auto_scan": s.get("auto_scan"),
        "scan_interval_min": s.get("scan_interval_min"),
        "engine_mode": s.get("engine_mode"),
        "has_cookies": fetcher.has_saved_cookies(),
        "has_curl_cffi": fetcher.HAS_CURL_CFFI,
        "enabled_filters": len(db.list_filters(only_enabled=True)),
        **scheduler.status(),
    }


@app.post("/api/avito/unlock")
async def avito_unlock():
    """Открывает локальный браузер Edge/Chrome для разового прохождения капчи и сохранения кук."""
    log.info("Открываем окно браузера для подтверждения доступа к Avito...")
    return await asyncio.to_thread(unlock_avito_interactive, 120)


# ---------------------------------------------------------------------------
# Фильтры (сохранённые поиски)
# ---------------------------------------------------------------------------
@app.get("/api/filters")
def get_filters(enabled: bool = False):
    return db.list_filters(only_enabled=enabled)


@app.post("/api/filters", status_code=201)
def create_filter(payload: FilterCreate):
    fid = db.insert_filter(payload.model_dump())
    return db.get_filter(fid)


@app.get("/api/filters/{fid}")
def read_filter(fid: int):
    f = db.get_filter(fid)
    if not f:
        raise HTTPException(404, "Фильтр не найден")
    return f


@app.put("/api/filters/{fid}")
def edit_filter(fid: int, payload: FilterUpdate):
    if not db.update_filter(fid, payload.model_dump(exclude_unset=True)):
        raise HTTPException(404, "Фильтр не найден")
    return db.get_filter(fid)


@app.delete("/api/filters/{fid}")
def remove_filter(fid: int):
    db.delete_filter(fid)
    return {"ok": True}


@app.post("/api/filters/{fid}/run")
async def run_filter(fid: int):
    f = db.get_filter(fid)
    if not f:
        raise HTTPException(404, "Фильтр не найден")

    log.info("Запуск фильтра «%s»...", f["name"])
    items, warnings, meta = await asyncio.to_thread(search_avito, f)
    stored, c_cnt, fw_cnt = await asyncio.to_thread(scheduler.store_items_for_filter, items, f)
    total_junk = meta.get("junk_filtered", 0) + max(0, len(items) - stored)

    return {
        "filter": f["name"],
        "raw_found": meta.get("raw_found", 0),
        "junk_filtered": total_junk,
        "stored": stored,
        "clothing_count": c_cnt,
        "footwear_count": fw_cnt,
        "engine": meta.get("engine", ""),
        "blocked": meta.get("blocked", False),
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Объявления (лоты)
# ---------------------------------------------------------------------------
@app.get("/api/listings")
def get_listings(
    status: str | None = None,
    category: str | None = None,
    filter_id: int | None = None,
    q: str | None = None,
    sort: str = "score",
    limit: int = 300,
):
    return db.list_listings(
        status=status, category=category, filter_id=filter_id, q=q, sort=sort, limit=limit
    )


@app.get("/api/listings/{lid}")
def read_listing(lid: int):
    l = db.get_listing(lid)
    if not l:
        raise HTTPException(404, "Лот не найден")
    return l


@app.patch("/api/listings/{lid}")
def patch_listing(lid: int, payload: ListingUpdate):
    ok = db.update_listing(lid, payload.model_dump(exclude_unset=True))
    if not ok:
        raise HTTPException(404, "Лот не найден")
    return db.get_listing(lid)


@app.delete("/api/listings/{lid}")
def remove_listing(lid: int):
    db.delete_listing(lid)
    return {"ok": True}


@app.delete("/api/listings")
def clear_listings(status: str | None = None):
    deleted = db.clear_listings(status=status)
    return {"deleted": deleted}


@app.post("/api/import")
async def do_import(payload: ImportRequest):
    inserted, warnings = await asyncio.to_thread(import_text, payload.text, payload.urls)
    return {"inserted": inserted, "warnings": warnings}


@app.get("/api/stats")
def stats():
    return db.get_stats()


@app.get("/api/export/listings.csv")
def export_csv():
    csv_text = db.export_listings_csv()
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=avito_listings.csv"},
    )


# ---------------------------------------------------------------------------
# Настройки и проверка прокси
# ---------------------------------------------------------------------------
@app.get("/api/settings")
def get_settings():
    return settings.load_settings()


@app.post("/api/settings")
def post_settings(payload: dict):
    return settings.save_settings(payload)


@app.post("/api/test-proxies")
async def test_proxies():
    def _check_all():
        s = settings.load_settings()
        results = []
        for p in s.get("proxies") or []:
            try:
                if fetcher.HAS_CURL_CFFI:
                    r = fetcher.cffi_requests.get(
                        AVITO_BASE + "/",
                        proxies={"http": p, "https": p},
                        headers=fetcher.chrome_headers(),
                        timeout=12,
                        impersonate="chrome",
                    )
                else:
                    import requests as _req
                    r = _req.get(
                        AVITO_BASE + "/",
                        proxies={"http": p, "https": p},
                        headers=fetcher.chrome_headers(),
                        timeout=12,
                    )
                code = int(r.status_code)
                ok = code == 200 and not fetcher.is_blocked_html(r.text or "")
                results.append({"proxy": p, "status": code, "ok": ok})
            except Exception as e:  # noqa: BLE001
                results.append({"proxy": p, "ok": False, "error": str(e)[:140]})
        return {"results": results}

    return await asyncio.to_thread(_check_all)


# ---------------------------------------------------------------------------
# Поиск дублей / похожих вещей по фото (pHash)
# ---------------------------------------------------------------------------
@app.post("/api/photo-search")
async def photo_search(
    file: UploadFile | None = File(None),
    image_url: str = Form(""),
    threshold: int = Form(12),
    filter_id: Optional[int] = Form(None),
    limit: int = Form(500),
):
    ref = None
    if file and file.filename:
        data = await file.read()
        ref = vision.phash_bytes(data)
    elif image_url.strip():
        ref = await asyncio.to_thread(vision.phash_url, image_url.strip())

    if not ref:
        raise HTTPException(
            400, "Не удалось прочитать эталонное фото: загрузите картинку или укажите прямую ссылку."
        )

    def _match_items():
        items = db.list_listings(filter_id=filter_id, limit=limit)
        matches = []
        scanned = 0
        for l in items:
            img_u = l.get("image_url") or ""
            if not img_u.startswith("http"):
                continue
            scanned += 1
            h = l.get("image_hash") or ""
            if not h:
                h = vision.phash_url(img_u) or ""
                if h:
                    db.update_listing(l["id"], {"image_hash": h})
            if not h:
                continue
            d = vision.hamming(ref, h)
            if d is None or d > threshold:
                continue
            matches.append({
                "distance": d,
                "similarity": vision.similarity(ref, h),
                "listing": l,
            })
        matches.sort(key=lambda x: x["distance"])
        return scanned, matches

    scanned, matches = await asyncio.to_thread(_match_items)
    return {
        "ref_hash": ref,
        "scanned": scanned,
        "count": len(matches),
        "threshold": threshold,
        "matches": matches,
    }


@app.post("/api/recompute-hashes")
async def recompute_hashes(limit: int = 200):
    def _work():
        items = db.list_listings(limit=limit)
        done = 0
        for l in items:
            img_u = l.get("image_url") or ""
            if l.get("image_hash") or not img_u.startswith("http"):
                continue
            h = vision.phash_url(img_u)
            if h:
                db.update_listing(l["id"], {"image_hash": h})
                done += 1
        return {"done": done, "remaining": db.count_listings_without_hash()}

    return await asyncio.to_thread(_work)


# ---------------------------------------------------------------------------
# Раздача фронтенда
# ---------------------------------------------------------------------------
if FRONTEND_DIR.exists():
    @app.get("/")
    def index():
        return FileResponse(FRONTEND_DIR / "index.html")

    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="static")
