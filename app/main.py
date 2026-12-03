"""
FastAPI-приложение Auto-Avito v3.0 — Multi-Marketplace:
  * параллельный скан Avito + Юла + Мешок (каждая площадка в своём потоке и со своим таймаутом);
  * режим «🔥 Весь жир» — только лоты с максимальной чистой маржой/ROI на всех площадках;
  * оценка стоимости с учётом линейки/коллаборации/материала, риск подделки, аукционы Мешка;
  * авто-оценка состояния, чистая маржа с пересылкой и уходом, прогноз срока продажи;
  * догрузка карточки (фото/описание) с любой площадки (/enrich), поиск дублей по фото;
  * ЧС спам-продавцов, журнал сканов и мгновенный сброс сессии (/api/scan/reset).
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
from app.avito import unlock_avito_interactive
from app.config import AVITO_BASE, BRAND_ALIASES, BRAND_EST_RESALE, SOURCES, known_brands, normalize_sources, source_from_url
from app.importer import fetch_item_any, import_text
from app.matcher import CONDITION_GRADES, detect_nuances
from app.models import (
    BlacklistSellerRequest,
    FilterCreate,
    FilterUpdate,
    ImportRequest,
    ListingUpdate,
    ScanManual,
    SessionResetRequest,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s", datefmt="%H:%M:%S")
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


app = FastAPI(title="Auto-Avito — комбайн ресейлера одежды и обуви", version="3.6.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

db.init_db()


def _comm() -> float:
    return float(settings.load_settings().get("commission_pct", 7.0))


# ---------------------------------------------------------------------------
# Health & справочники
# ---------------------------------------------------------------------------
@app.get("/api/health")
def health():
    return {"status": "ok", "version": "3.6.0"}


@app.get("/api/brands")
def brands():
    return {
        "brands": known_brands(),
        "est_resale": BRAND_EST_RESALE,
        "condition_grades": CONDITION_GRADES,
    }


@app.get("/api/feed-brands")
def feed_brands():
    return {"brands": db.distinct_feed_brands()}


@app.get("/api/sources")
def sources():
    enabled = normalize_sources(settings.load_settings().get("sources_enabled"))
    return [
        {"id": k, "label": v["label"], "emoji": v.get("emoji", ""), "enabled": k in enabled,
         "ship_cost": v.get("ship_cost", 0)}
        for k, v in SOURCES.items()
    ]


@app.get("/api/brand-aliases")
def brand_aliases():
    return {"aliases": BRAND_ALIASES}


# ---------------------------------------------------------------------------
# Сканирование Avito, сброс сессии и журнал
# ---------------------------------------------------------------------------
@app.post("/api/scan/manual")
async def scan_manual(payload: ScanManual):
    log.info(
        "Ручной скан [%s]: запрос=%r, тип=%s, регион=%s, стр=%s, площадки=%s",
        payload.mode, payload.query or "(топ-бренды)", payload.item_type, payload.region, payload.pages,
        ",".join(payload.sources) or "(из настроек)",
    )
    res = await scheduler.run_manual_scan(payload.model_dump())
    if not res.get("skipped"):
        log.info(
            "Скан завершён [%s]: сырых=%s, мусор=%s, годных=%s (новых=%s, одежда=%s, обувь=%s, 🔥=%s)",
            res.get("engine"), res.get("raw_found"), res.get("junk_filtered"),
            res.get("stored"), res.get("newly_added"), res.get("clothing_count"), res.get("footwear_count"),
            res.get("fat_count"),
        )
    return res


@app.post("/api/scan/now")
async def scan_now():
    log.info("Запуск скана по всем включённым фильтрам...")
    return await scheduler.scan_all_filters()


@app.post("/api/scan/reset")
async def scan_reset(payload: SessionResetRequest | None = None):
    clear = bool(payload.clear_cookies) if payload else False
    log.info("Сброс сессий сканера (clear_cookies=%s)...", clear)
    return await asyncio.to_thread(scheduler.force_reset, clear)


@app.get("/api/scan/status")
def scan_status():
    s = settings.load_settings()
    return {
        "auto_scan": s.get("auto_scan"),
        "scan_interval_min": s.get("scan_interval_min"),
        "engine_mode": s.get("engine_mode"),
        "has_cookies": fetcher.has_saved_cookies(),
        "has_curl_cffi": fetcher.HAS_CURL_CFFI,
        "enabled_filters": len(db.list_filters(only_enabled=True)),
        "sources_enabled": normalize_sources(s.get("sources_enabled")),
        **scheduler.status(),
    }


@app.get("/api/scan/logs")
def scan_logs(limit: int = 25):
    return db.list_scan_logs(limit=limit)


@app.post("/api/avito/unlock")
async def avito_unlock():
    log.info("Открываем окно браузера для подтверждения доступа к Avito...")
    return await asyncio.to_thread(unlock_avito_interactive, 120)


# ---------------------------------------------------------------------------
# Фильтры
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

    log.info("Запуск фильтра «%s» (%s)...", f["name"], f.get("sources") or "все площадки")
    try:
        res = await scheduler.run_single_filter_guarded(f)
        if res.get("skipped"):
            return {"filter": f["name"], **res}
    except asyncio.TimeoutError:
        res = {
            "items": [], "raw_found": 0, "junk_filtered": 0, "stored": 0, "newly_added": 0,
            "clothing_stored": 0, "footwear_stored": 0, "fat_count": 0, "engine": "timeout",
            "blocked": False, "by_source": {}, "sources": [],
            "warnings": [f"Фильтр не уложился в {scheduler.SCAN_TIMEOUT_SEC} с — попробуйте меньше страниц/площадок"],
        }
    warnings = res.get("warnings") or []

    await asyncio.to_thread(
        db.add_scan_log,
        {
            "mode": "filter",
            "query_label": f["name"],
            "engine": res.get("engine", ""),
            "raw_found": res.get("raw_found", 0),
            "junk_filtered": res.get("junk_filtered", 0),
            "stored": res.get("stored", 0),
            "clothing_count": res.get("clothing_stored", 0),
            "footwear_count": res.get("footwear_stored", 0),
            "fat_count": res.get("fat_count", 0),
            "sources": ",".join(res.get("sources") or []),
            "blocked": res.get("blocked", False),
            "warning_text": "; ".join(warnings),
        },
    )

    return {
        "filter": f["name"],
        "raw_found": res.get("raw_found", 0),
        "junk_filtered": res.get("junk_filtered", 0),
        "stored": res.get("stored", 0),
        "newly_added": res.get("newly_added", 0),
        "clothing_count": res.get("clothing_stored", 0),
        "footwear_count": res.get("footwear_stored", 0),
        "fat_count": res.get("fat_count", 0),
        "engine": res.get("engine", ""),
        "blocked": res.get("blocked", False),
        "by_source": res.get("by_source") or {},
        "sources": res.get("sources") or [],
        "replicas_filtered": res.get("replicas_filtered", 0),
        "relaxed": bool(res.get("relaxed")),
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Объявления (лоты), обогащение и ЧС продавцов
# ---------------------------------------------------------------------------
@app.get("/api/listings")
def get_listings(
    status: str | None = None,
    category: str | None = None,
    brand: str | None = None,
    min_condition: str | None = None,
    filter_id: int | None = None,
    only_delivery: bool = False,
    only_price_drop: bool = False,
    q: str | None = None,
    sort: str = "score",
    limit: int = 300,
    source: str | None = None,
    fat_only: bool = False,
    deal_type: str | None = None,
    hide_fakes: bool = False,
    ai: str | None = None,
):
    return db.list_listings(
        status=status,
        category=category,
        brand=brand,
        min_condition=min_condition,
        filter_id=filter_id,
        only_delivery=only_delivery,
        only_price_drop=only_price_drop,
        q=q,
        sort=sort,
        limit=limit,
        commission_pct=_comm(),
        source=source or None,
        fat_only=fat_only,
        deal_type=deal_type or None,
        hide_fakes=hide_fakes,
        ai_verdict=ai or None,
    )


@app.get("/api/listings/{lid}")
def read_listing(lid: int):
    l = db.get_listing(lid, commission_pct=_comm())
    if not l:
        raise HTTPException(404, "Лот не найден")
    return l


@app.patch("/api/listings/{lid}")
def patch_listing(lid: int, payload: ListingUpdate):
    ok = db.update_listing(lid, payload.model_dump(exclude_unset=True))
    if not ok:
        raise HTTPException(404, "Лот не найден")
    return db.get_listing(lid, commission_pct=_comm())


@app.post("/api/listings/{lid}/enrich")
async def enrich_listing(lid: int):
    """Подгружает полное описание, все фото бирок/швов, состояние и рейтинг продавца со страницы товара (Avito / Юла / Мешок)."""
    l = db.get_listing(lid, commission_pct=_comm())
    if not l:
        raise HTTPException(404, "Лот не найден")
    src = source_from_url(l.get("url") or "")
    if src not in SOURCES:
        raise HTTPException(400, "У лота нет прямой ссылки на Avito, Юлу или Мешок")
    label = SOURCES[src]["label"]

    try:
        full = await asyncio.to_thread(fetch_item_any, l["url"])
    except Exception as e:  # noqa: BLE001
        log.warning("Догрузка %s: %s", label, e)
        full = None
    if not full:
        raise HTTPException(502, f"Не удалось загрузить страницу объявления с площадки {label} (возможно, снято или капча)")

    updates = {
        "description": full.get("description") or l.get("description") or "",
        "params": full.get("params") or l.get("params") or "",
        "size": full.get("size") or l.get("size") or "",
        "brand": full.get("brand") or l.get("brand") or "",
        "seller": full.get("seller") or l.get("seller") or "",
        "seller_rating": full.get("seller_rating") or l.get("seller_rating") or "",
        "has_delivery": bool(full.get("has_delivery") or l.get("has_delivery")),
        "nuances": full.get("nuances") or l.get("nuances") or [],
    }
    # v3.6: по полному описанию заново ищем нюансы (раньше оставались нюансы из короткого сниппета выдачи)
    if full.get("description"):
        updates["nuances"] = detect_nuances(l.get("title") or "", updates["description"])
    if full.get("deal_type"):
        updates["deal_type"] = full["deal_type"]
    if full.get("bids") is not None:
        updates["bids"] = int(full.get("bids") or 0)
    if full.get("location") and not l.get("location"):
        updates["location"] = full["location"]
    if full.get("images") and len(full["images"]) >= len(l.get("images") or []):
        updates["images"] = full["images"]
        updates["image_url"] = full["images"][0]
    if full.get("price"):
        if l.get("price") and full["price"] != l["price"]:
            updates["prev_price"] = l["price"]
        updates["price"] = full["price"]
    # v3.5: возраст аккаунта / отзывы продавца + проверка главного фото на «каталожность»
    if full.get("seller_since"):
        updates["seller_since"] = full["seller_since"]
    if full.get("seller_reviews") is not None:
        updates["seller_reviews"] = int(full["seller_reviews"])
    main_img = updates.get("image_url") or l.get("image_url") or ""
    if main_img.startswith("http"):
        res = await asyncio.to_thread(vision.photo_check_url, main_img, 8)
        if res:
            updates["image_hash"] = res["image_hash"]
            updates["catalog_photo"] = res["catalog_photo"]

    db.update_listing(lid, updates)
    # v3.6: состояние и ИИ-вердикт пересчитываются при гидратации по полному описанию, фото и данным продавца
    return db.get_listing(lid, commission_pct=_comm())


@app.post("/api/listings/{lid}/photo-check")
async def photo_check_listing(lid: int):
    """v3.5: проверка главного фото — студийный белый фон (Poizon/1688/Weidian) или домашнее фото."""
    l = db.get_listing(lid, commission_pct=_comm())
    if not l:
        raise HTTPException(404, "Лот не найден")
    img = l.get("image_url") or ""
    if not img.startswith("http"):
        raise HTTPException(400, "У лота нет фото для проверки")
    res = await asyncio.to_thread(vision.photo_check_url, img, 8)
    if not res:
        raise HTTPException(502, "Не удалось загрузить фото (площадка не отдала картинку)")
    db.update_listing(lid, {"image_hash": res["image_hash"], "catalog_photo": res["catalog_photo"]})
    out = db.get_listing(lid, commission_pct=_comm()) or {}
    out["photo_check"] = res
    return out


@app.delete("/api/listings/{lid}")
def remove_listing(lid: int):
    db.delete_listing(lid)
    return {"ok": True}


@app.delete("/api/listings")
def clear_listings(status: str | None = None):
    deleted = db.clear_listings(status=status)
    return {"deleted": deleted}


@app.post("/api/blacklist-seller")
def blacklist_seller(payload: BlacklistSellerRequest):
    seller = payload.seller.strip()
    if not seller:
        raise HTTPException(400, "Имя продавца пустое")
    s = settings.load_settings()
    bl = s.get("blocked_sellers") or []
    if seller not in bl:
        bl.append(seller)
        settings.save_settings({"blocked_sellers": bl})
    removed = db.delete_listings_by_seller(seller)
    return {"ok": True, "seller": seller, "removed_listings": removed}


@app.post("/api/import")
async def do_import(payload: ImportRequest):
    inserted, warnings = await asyncio.to_thread(import_text, payload.text, payload.urls)
    return {"inserted": inserted, "warnings": warnings}


@app.get("/api/stats")
def stats():
    return db.get_stats(commission_pct=_comm())


@app.get("/api/export/listings.csv")
def export_csv():
    csv_text = db.export_listings_csv(commission_pct=_comm())
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=auto_resale_listings.csv"},
    )


# ---------------------------------------------------------------------------
# Настройки и проверка прокси
# ---------------------------------------------------------------------------
@app.get("/api/settings")
def get_settings():
    return settings.load_settings()


@app.post("/api/settings")
def post_settings(payload: dict):
    before = settings.load_settings()
    saved = settings.save_settings(payload)
    keys = ("commission_pct", "fat_min_profit", "fat_min_roi", "ship_cost_avito", "ship_cost_youla", "ship_cost_meshok",
            "pvz_cost", "packaging_cost", "season_enabled", "replica_ai_enabled", "replica_ai_strictness")
    if any(before.get(k) != saved.get(k) for k in keys):
        # Пороги «Весь жир» / комиссия / пересылка изменились -> пересчитываем сохранённые оценки
        db.recompute_assessments(float(saved.get("commission_pct", 7.0)))
    return saved


@app.post("/api/recompute-assessments")
def recompute_assessments():
    return {"updated": db.recompute_assessments(_comm())}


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
# Поиск похожих вещей по фото (параллельный pHash)
# ---------------------------------------------------------------------------
def _find_matches_by_hash(
    ref: str,
    threshold: int = 12,
    filter_id: int | None = None,
    exclude_id: int | None = None,
    limit: int = 500,
):
    comm = _comm()
    items = db.list_listings(filter_id=filter_id, limit=limit, commission_pct=comm)
    checked = vision.batch_photo_check(items, max_workers=8)
    newly_hashed = {lid: r["image_hash"] for lid, r in checked.items()}
    for lid, r in checked.items():
        db.update_listing(lid, {"image_hash": r["image_hash"], "catalog_photo": r["catalog_photo"]})

    matches = []
    scanned = 0
    for l in items:
        if exclude_id is not None and l["id"] == exclude_id:
            continue
        img_u = l.get("image_url") or ""
        if not img_u.startswith("http") and not l.get("image_hash"):
            continue
        scanned += 1
        h = l.get("image_hash") or newly_hashed.get(l["id"], "")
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
    matches.sort(key=lambda x: (x["distance"], x["listing"].get("price") or 999999))
    return scanned, matches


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
            400, "Не удалось прочитать фото: загрузите файл, вставьте скриншот (Ctrl+V) или укажите ссылку."
        )

    scanned, matches = await asyncio.to_thread(_find_matches_by_hash, ref, threshold, filter_id, None, limit)
    return {
        "ref_hash": ref,
        "scanned": scanned,
        "count": len(matches),
        "threshold": threshold,
        "matches": matches,
    }


@app.post("/api/listings/{lid}/similar-photos")
async def similar_photos_for_listing(lid: int, threshold: int = 12):
    l = db.get_listing(lid, commission_pct=_comm())
    if not l:
        raise HTTPException(404, "Лот не найден")
    ref = l.get("image_hash") or ""
    if not ref and l.get("image_url"):
        ref = await asyncio.to_thread(vision.phash_url, l["image_url"]) or ""
        if ref:
            db.update_listing(lid, {"image_hash": ref})
    if not ref:
        raise HTTPException(400, "У этого объявления нет доступного фото для сравнения")

    scanned, matches = await asyncio.to_thread(_find_matches_by_hash, ref, threshold, None, lid, 500)
    return {
        "ref_hash": ref,
        "scanned": scanned,
        "count": len(matches),
        "threshold": threshold,
        "matches": matches,
    }


@app.post("/api/recompute-hashes")
async def recompute_hashes(limit: int = 300):
    def _work():
        items = db.list_listings(limit=limit, commission_pct=_comm())
        computed = vision.batch_photo_check(items, max_workers=8)
        for lid, r in computed.items():
            db.update_listing(lid, {"image_hash": r["image_hash"], "catalog_photo": r["catalog_photo"]})
        return {"done": len(computed), "remaining": db.count_listings_without_hash()}

    return await asyncio.to_thread(_work)


# ---------------------------------------------------------------------------
# Раздача фронтенда
# ---------------------------------------------------------------------------
if FRONTEND_DIR.exists():
    @app.get("/")
    def index():
        return FileResponse(FRONTEND_DIR / "index.html")

    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="static")
