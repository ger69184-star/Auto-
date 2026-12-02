"""
FastAPI-приложение: API + отдача фронтенда.
Запуск:  python run.py   (или uvicorn app.main:app --reload --port 8000)
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from app import db, fetcher, scheduler, settings, vision
from app.avito import check_avito, search_avito
from app.config import BRAND_ALIASES, known_brands
from app.importer import import_text
from app.matcher import detect_brand, score_against_filter
from app.models import FilterCreate, FilterUpdate, ImportRequest, ListingUpdate

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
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


app = FastAPI(title="Auto-Avito — трекер выгодных лотов", version="0.3.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

db.init_db()


# ---------------------------------------------------------------------------
# Health / meta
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
# Filters (алерты)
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
    """Запускает парсинг Avito по фильтру (в отдельном потоке, чтобы не блокировать API)."""
    f = db.get_filter(fid)
    if not f:
        raise HTTPException(404, "Фильтр не найден")

    items, warnings = await asyncio.to_thread(search_avito, f)

    stored = 0
    for raw in items:
        score, reasons, passed = score_against_filter(raw, f)
        raw["score"] = 0 if not passed else score
        raw["reasons"] = reasons
        raw["filter_id"] = fid
        raw["brand"] = raw.get("brand") or detect_brand(
            f"{raw.get('title','')} {raw.get('description','')}"
        )
        db.upsert_listing(raw)
        stored += 1

    db.update_filter_run(fid, stored)

    return {
        "found": len(items),
        "stored": stored,
        "filter": f["name"],
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Listings (лоты)
# ---------------------------------------------------------------------------
@app.get("/api/listings")
def get_listings(
    status: str | None = None,
    filter_id: int | None = None,
    q: str | None = None,
    sort: str = "score",
    limit: int = 300,
):
    return db.list_listings(status=status, filter_id=filter_id, q=q, sort=sort, limit=limit)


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


@app.post("/api/import")
def do_import(payload: ImportRequest):
    inserted, warnings = import_text(payload.text, payload.urls)
    return {"inserted": inserted, "warnings": warnings}


@app.post("/api/seed-demo")
def seed_demo():
    count = db.seed_demo()
    return {"inserted": count}


@app.get("/api/stats")
def stats():
    return db.get_stats()


# ---------------------------------------------------------------------------
# Auto-scan (живой режим)
# ---------------------------------------------------------------------------
@app.post("/api/scan/now")
async def scan_now():
    """Немедленный прогон всех включённых фильтров + демо-поток (если включён)."""
    result = await scheduler.scan_once()
    if result.get("skipped"):
        return {"skipped": True, "message": "Сканирование уже выполняется"}
    # подсветим новые поступления
    try:
        new_count = len(db.list_listings(since=scheduler.STATE["last_scan_at"]))
    except Exception:  # noqa: BLE001
        new_count = None
    return {**result, "new_in_feed": new_count}


@app.get("/api/scan/status")
def scan_status():
    s = settings.load_settings()
    return {
        "auto_scan": s.get("auto_scan"),
        "scan_interval_min": s.get("scan_interval_min"),
        "demo_stream": s.get("demo_stream"),
        "enabled_filters": len(db.list_filters(only_enabled=True)),
        "avito_reachable": check_avito(),
        **scheduler.status(),
    }


@app.get("/api/export/listings.csv")
def export_csv():
    csv_text = db.export_listings_csv()
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=listings.csv"},
    )


# ---------------------------------------------------------------------------
# Settings (без регистрации — локальный JSON)
# ---------------------------------------------------------------------------
@app.get("/api/settings")
def get_settings():
    return settings.load_settings()


@app.post("/api/settings")
def post_settings(payload: dict):
    return settings.save_settings(payload)


@app.post("/api/test-proxies")
def test_proxies():
    import requests as _req

    s = settings.load_settings()
    results = []
    for p in s.get("proxies") or []:
        try:
            r = _req.get(
                "https://www.avito.ru/", proxies={"http": p, "https": p},
                timeout=12, headers=fetcher.random_headers(),
            )
            results.append({"proxy": p, "status": r.status_code, "ok": r.status_code == 200})
        except Exception as e:  # noqa: BLE001
            results.append({"proxy": p, "ok": False, "error": str(e)[:150]})
    return {"results": results}


# ---------------------------------------------------------------------------
# Photo search (подбор по фото через perceptual hash)
# ---------------------------------------------------------------------------
@app.post("/api/photo-search")
async def photo_search(
    request: Request,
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
        ref = vision.phash_url(image_url.strip())

    if not ref:
        raise HTTPException(
            400, "Не удалось получить эталонный хеш: загрузите фото или дайте ссылку на изображение."
        )

    base = str(request.base_url).rstrip("/")

    items = db.list_listings(filter_id=filter_id, limit=limit)
    matches = []
    scanned = 0
    for l in items:
        if not l.get("image_url"):
            continue
        scanned += 1
        h = l.get("image_hash") or ""
        if not h:
            abs_url = l["image_url"] if l["image_url"].startswith("http") else base + l["image_url"]
            h = vision.phash_url(abs_url)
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
    return {
        "ref_hash": ref,
        "scanned": scanned,
        "count": len(matches),
        "threshold": threshold,
        "matches": matches,
    }


@app.get("/sample/{seed}")
def sample_image(seed: int):
    """Детерминированное демо-фото по seed (для теста поиска по фото в превью)."""
    data = vision.make_sample_image(int(seed))
    return Response(content=data, media_type="image/png")


@app.post("/api/recompute-hashes")
def recompute_hashes(limit: int = 300):
    items = db.list_listings(limit=limit)
    done = 0
    for l in items:
        if l.get("image_hash") or not l.get("image_url"):
            continue
        h = vision.phash_url(l["image_url"])
        if h:
            db.update_listing(l["id"], {"image_hash": h})
            done += 1
    return {"done": done, "remaining": db.count_listings_without_hash()}


# ---------------------------------------------------------------------------
# Фронтенд (отдаём статику)
# ---------------------------------------------------------------------------
if FRONTEND_DIR.exists():
    @app.get("/")
    def index():
        return FileResponse(FRONTEND_DIR / "index.html")

    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=False)
