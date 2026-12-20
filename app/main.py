"""
FastAPI-приложение Auto-Avito v5.2 Smart Hunter — Multi-Marketplace (антифейк-конвейер, траст продавца, снайпер, Telegram):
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

import app as app_meta
from app import __version__, blacklist, catalog, db, hunt_time, privacy, fetcher, guest_engine, hunt_ai, hunter, local_ai, ollama_setup, photo_match, scheduler, search_modes, settings, telegram, vision, vision_ai, vision_local
from app.avito import unlock_avito_interactive
from app.config import AVITO_BASE, BRAND_EST_RESALE, SOURCES, known_brands, normalize_sources, source_from_url
from app.importer import fetch_item_any, import_text
from app.matcher import CONDITION_GRADES, detect_nuances, is_local_listing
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
privacy.install_log_redaction()  # v5.10 🛡️ токены, ключи и пароли прокси не попадают в журнал
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
log = logging.getLogger("app")

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = scheduler.start()
    # v4.5: пересобрать группы «одно фото» по новым правилам — лоты, которые 4.0–4.4 ошибочно спрятали, вернутся
    try:
        n = await asyncio.to_thread(db.purge_part_listings)
        if n:
            log.info("Удалено из базы деталей/не-одежды (бирки, патчи, бегунки, носки…): %d", n)
    except Exception as e:  # noqa: BLE001
        log.info("Очистка деталей при запуске пропущена: %s", e)
    try:
        await asyncio.to_thread(db.refresh_photo_dupes)
    except Exception as e:  # noqa: BLE001
        log.info("Пересчёт дублей фото при запуске пропущен: %s", e)
    yield
    # v5.8 🧠 встроенный ИИ живёт вместе с программой: закрыли программу — освобождаем память
    await asyncio.to_thread(local_ai.stop_server)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(title="Auto-Avito — комбайн ресейлера одежды и обуви", version=__version__, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    # v5.7: интерфейс открывается с того же адреса, что и API, — CORS нужен только для локальных инструментов.
    # Раньше стояло «*»: любой открытый сайт мог дёргать API программы (читать настройки с токеном Telegram,
    # удалять лоты). Теперь чужие сайты получают отказ браузера.
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$",
    allow_methods=["*"],
    allow_headers=["*"],
)
# v5.10 🛡️ снаружи всего: чужой Host (DNS rebinding) и запросы с чужих сайтов (CSRF) отсекаются до обработчиков
app.add_middleware(privacy.SecurityMiddleware)

db.init_db()


def _comm() -> float:
    return float(settings.load_settings().get("commission_pct", 7.0))


# ---------------------------------------------------------------------------
# Health & справочники
# ---------------------------------------------------------------------------
@app.get("/api/health")
def health():
    return {"status": "ok", "version": __version__}


@app.get("/api/about")
def about():
    """
    v5.7 «ℹ️ О программе»: версия, автор, официальный репозиторий (ветка main), лицензия, режимы поиска.
    v5.8: скачивание ZIP и update.bat — из рабочей ветки (download_branch).
    """
    return {
        "name": app_meta.APP_NAME,
        "version": __version__,
        "telegram": app_meta.TELEGRAM,
        "telegram_url": app_meta.TELEGRAM_URL,
        "repo_url": app_meta.REPO_URL,
        "repo_branch": app_meta.REPO_BRANCH,
        "repo_branch_url": app_meta.REPO_BRANCH_URL,
        "repo_zip_url": app_meta.REPO_ZIP_URL,
        "download_branch": app_meta.DOWNLOAD_BRANCH,
        "download_branch_url": app_meta.DOWNLOAD_BRANCH_URL,
        "license": app_meta.LICENSE_NAME,
        # v5.10 💛 поддержать разработчика — карта ЮMoney (номер карты для перевода публичный, как и Telegram)
        "support": {"card": app_meta.SUPPORT_CARD, "bank": app_meta.SUPPORT_BANK,
                    "card_display": " ".join(app_meta.SUPPORT_CARD[i:i + 4] for i in range(0, len(app_meta.SUPPORT_CARD), 4))},
        "hunt_duration": hunt_time.describe(settings.load_settings()),
        "search_mode": settings.load_settings().get("search_mode", search_modes.DEFAULT_MODE),
        "search_modes": search_modes.public_list(),
        "catalog": catalog.stats(),
    }


@app.get("/api/catalog/suggest")
def catalog_suggest(q: str = "", limit: int = 12):
    """v5.9 📚 Подсказки поиска из большой базы: бренды и модели (латиница/кириллица) с ценой б/у."""
    return {"items": catalog.suggest(q[:80], max(1, min(30, int(limit or 12))))}


@app.get("/api/catalog/brand")
def catalog_brand(name: str = ""):
    """v5.9 📚 Карточка бренда: русские написания, цена б/у, сегмент, модели и признаки оригинала."""
    card = catalog.brand_card(name[:80])
    if not card:
        raise HTTPException(404, "Бренда нет в справочнике")
    return card


@app.get("/api/catalog/stats")
def catalog_stats():
    return catalog.stats()


@app.get("/api/search_modes")
def search_modes_list():
    return {
        "current": settings.load_settings().get("search_mode", search_modes.DEFAULT_MODE),
        "modes": search_modes.public_list(),
    }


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


# ---------------------------------------------------------------------------
# Сканирование Avito, сброс сессии и журнал
# ---------------------------------------------------------------------------
@app.post("/api/scan/manual")
async def scan_manual(payload: ScanManual):
    log.info(
        "Ручной скан [%s, поиск %s]: запрос=%r, тип=%s, виды=%s, регион=%s, стр=%s, площадки=%s",
        payload.mode, payload.search_mode or "из настроек", payload.query or "(топ-бренды)", payload.item_type, ",".join(payload.kinds) or "-",
        payload.region, payload.pages,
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


@app.post("/api/scan/blind")
async def scan_blind():
    """v5.3 👁 Слепая охота: широкие запросы без бренда → vision-модель → «👁 Находка ИИ» в ленте."""
    log.info("Слепая охота: запуск")
    res = await scheduler.run_blind_hunt()
    if not res.get("skipped") and not res.get("error"):
        log.info("Слепая охота: сырых=%s, кандидатов=%s, спрошено ИИ=%s, ДА=%s, в ленту=%s", res.get("raw_found"),
                 res.get("candidates"), res.get("asked"), res.get("yes"), res.get("stored"))
    return res


@app.get("/api/sniper/phase")
def sniper_phase():
    """v5.3 🔥 пик-тайм: текущая фаза снайпера и диапазон интервала."""
    from app import peak_time

    cfg = settings.load_settings()
    ph = peak_time.phase(cfg)
    return {"phase": ph, "label": peak_time.PHASE_LABELS.get(ph, ""), "peak": peak_time.is_peak(),
            "peak_mode": bool(cfg.get("sniper_peak_mode", True))}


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
        "guest": guest_engine.status(),  # v4.2: гостевые профили, предохранитель, очередь повторов, ночной режим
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
    except asyncio.TimeoutError:  # noqa: UP041 — на Python 3.10 это другой класс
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
            "hunter_stats": hunter.stats_text(),  # v5.0: 🎯 сработавшие триггеры Smart Hunter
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
    size: str | None = None,
    favorite: bool = False,
    trust: str | None = None,
    hunter: str | None = None,
    cred: str | None = None,
    kind: str | None = None,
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
        size=size or None,
        favorite=favorite,
        trust=trust or None,
        hunter=hunter or None,
        cred=cred or None,
        kind=kind or None,
    )


@app.get("/api/query/parse")
def parse_query_api(q: str = "", kinds: str = ""):
    """v5.4 🔎: как программа поняла запрос — бренд (с исправлением опечаток), модель, вид вещи."""
    from app import query_intent

    return query_intent.describe(q, kinds)


@app.get("/api/kinds")
def kinds_api():
    from app.config import ITEM_KINDS

    return [{"id": k, "label": v[0], "emoji": v[1], "words": list(v[2])} for k, v in ITEM_KINDS.items()]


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
    # v4.0: ID/профиль продавца → траст-скор (ступень 2)
    for k in ("seller_id", "seller_url", "seller_active_ads", "seller_new_ads", "seller_household"):
        if full.get(k) not in (None, "", -1):
            updates[k] = full[k]
    if full.get("seller_url") and src == "avito":
        try:
            from app.avito import fetch_avito_seller_profile

            prof = await asyncio.to_thread(fetch_avito_seller_profile, full["seller_url"])
            for k in ("seller_active_ads", "seller_new_ads", "seller_household", "seller_since", "seller_reviews"):
                if prof.get(k) not in (None, "", -1) and updates.get(k) in (None, "", -1):
                    updates[k] = prof[k]
        except Exception as e:  # noqa: BLE001
            log.info("Профиль продавца: %s", e)
    updates["deep_fetched"] = 1
    main_img = updates.get("image_url") or l.get("image_url") or ""
    if main_img.startswith("http"):
        res = await asyncio.to_thread(vision.photo_check_url, main_img, 8)
        if res:
            updates["image_hash"] = res["image_hash"]
            updates["catalog_photo"] = res["catalog_photo"]
            updates["image_sig"] = res.get("image_sig") or ""

    db.update_listing(lid, updates)
    if updates.get("image_hash"):
        await asyncio.to_thread(db.refresh_photo_dupes)
    # v3.6: состояние и ИИ-вердикт пересчитываются при гидратации по полному описанию, фото и данным продавца
    return db.get_listing(lid, commission_pct=_comm())


@app.post("/api/listings/{lid}/photo-check")
async def photo_check_listing(lid: int):
    """
    v3.5: проверка главного фото — студийный белый фон (Poizon/1688/Weidian) или домашнее фото.
    v4.3: 👁️ плюс локальный осмотр ВСЕХ фото лота (бирки крупно, живые/каталожные, коллаж, чужие снимки).
    """
    l = db.get_listing(lid, commission_pct=_comm())
    if not l:
        raise HTTPException(404, "Лот не найден")
    img = l.get("image_url") or ""
    if not img.startswith("http"):
        raise HTTPException(400, "У лота нет фото для проверки")
    res = await asyncio.to_thread(vision.photo_check_url, img, 8)
    if not res:
        raise HTTPException(502, "Не удалось загрузить фото (площадка не отдала картинку)")
    db.update_listing(lid, {"image_hash": res["image_hash"], "catalog_photo": res["catalog_photo"],
                            "image_sig": res.get("image_sig") or ""})
    await asyncio.to_thread(db.refresh_photo_dupes)
    try:
        known = await asyncio.to_thread(db.known_photo_hashes)
        loc = await asyncio.to_thread(vision_local.inspect_listing, l, 8, known)
        if loc.get("photos"):
            db.save_vision(lid, {"local": loc})
    except Exception as e:  # noqa: BLE001
        logging.getLogger("main").info("осмотр фото: %s", e)
    out = db.get_listing(lid, commission_pct=_comm()) or {}
    out["photo_check"] = {k: v for k, v in res.items() if k != "image_sig"}
    return out


@app.post("/api/listings/{lid}/vision-ai")
async def vision_ai_listing(lid: int):
    """v4.3: 👁️ ИИ-зрение — vision-модель смотрит на фото вещи (логотип, бирки, швы) и выносит вердикт."""
    l = db.get_listing(lid, commission_pct=_comm())
    if not l:
        raise HTTPException(404, "Лот не найден")
    cfg = settings.load_settings()
    if cfg.get("vision_ai_provider") != "builtin" and (not cfg.get("vision_ai_base_url") or not cfg.get("vision_ai_model")):
        raise HTTPException(400, "ИИ-зрение не настроено: Настройки → 👁️ ИИ-зрение (встроенный ИИ, Ollama или облако)")
    res = await asyncio.to_thread(vision_ai.analyze_listing, l, cfg)
    if not (res.get("error") and ((l.get("vision") or {}).get("ai") or {}).get("verdict")):
        db.save_vision(lid, {"ai": res})  # ошибка не затирает прошлый успешный вердикт
    if res.get("error"):
        raise HTTPException(502, res["error"])
    return db.get_listing(lid, commission_pct=_comm())


@app.post("/api/vision-ai/test")
async def vision_ai_test(payload: dict | None = None):
    """Проверка подключения к vision-модели (можно передать несохранённые поля из формы настроек)."""
    cfg = settings.load_settings()
    payload = privacy.restore_secrets(payload or {}, cfg)
    for k in ("vision_ai_provider", "vision_ai_base_url", "vision_ai_model", "vision_ai_key"):
        if payload and payload.get(k) is not None:
            cfg[k] = payload[k]
    return await asyncio.to_thread(vision_ai.test_connection, cfg)


@app.post("/api/listings/{lid}/hunt-ai")
async def hunt_ai_listing(lid: int):
    """
    v5.6 🎯 Авто-Охотник: модель смотрит фото → программа ищет цену (розница и б/у) и бренд в интернете + похожие
    лоты в базе → модель выносит вердикт «брать / смотреть / мимо» с ценой перепродажи. Без модели — только цифры.
    """
    l = db.get_listing(lid, commission_pct=_comm())
    if not l:
        raise HTTPException(404, "Лот не найден")
    cfg = settings.load_settings()
    # v5.8: встроенный ИИ на процессоре думает дольше (запуск + 2 запроса к модели) — даём ему 8 минут.
    # v5.10: модель 4B на процессоре — до 9 мин на запрос: лимит считается от её таймаута, а не фиксированные 8 мин
    limit = 240
    if cfg.get("vision_ai_provider") == "builtin":
        limit = max(480, 2 * local_ai.min_timeout(cfg) + 180)
    try:
        res = await asyncio.wait_for(asyncio.to_thread(hunt_ai.investigate, l, cfg), timeout=limit)
    except asyncio.TimeoutError:  # noqa: UP041 — на Python 3.10 это другой класс
        raise HTTPException(504, f"ИИ-охотник не уложился в {limit // 60} минут — модель перегружена, "
                                 "попробуйте ещё раз") from None
    db.save_vision(lid, {"hunt": res})
    return db.get_listing(lid, commission_pct=_comm())


@app.get("/api/listings/{lid}/similar")
def similar_for_listing(lid: int, limit: int = 12):
    """v5.6 🧩 Похожие лоты из базы (тот же бренд и вид вещи): где этот лот по цене среди них."""
    l = db.get_listing(lid, commission_pct=_comm())
    if not l:
        raise HTTPException(404, "Лот не найден")
    rows = db.similar_listings(l.get("brand") or "", l.get("category") or "", l.get("kind") or "", exclude_id=lid,
                               limit=max(1, min(40, int(limit))))
    prices = sorted(int(r["price"]) for r in rows if r.get("price"))
    price = int(l.get("price") or 0)
    cheaper = sum(1 for p in prices if price and p < price)
    return {"brand": l.get("brand") or "", "kind": l.get("kind") or "", "items": rows, "n": len(rows),
            "median": prices[len(prices) // 2] if prices else None, "min": prices[0] if prices else None,
            "cheaper_than_pct": int(round(100 * (len(prices) - cheaper) / len(prices))) if (prices and price) else None}


@app.get("/api/hunt-ai/lookup")
async def hunt_ai_lookup(q: str = ""):
    """v5.6 🔎 Пробить цену: бренд/вещь → розница и б/у из интернета, пара строк о бренде, похожие лоты в базе."""
    res = await asyncio.to_thread(hunt_ai.lookup, q)
    if not res.get("ok"):
        raise HTTPException(400, res.get("error") or "Пустой запрос")
    return res


@app.get("/api/vision-ai/ollama")
async def vision_ai_ollama_status():
    """v5.5 📥 Статус Ollama и моделей для ИИ-зрения/«Слепой охоты» + прогресс скачивания."""
    return await asyncio.to_thread(ollama_setup.status)


@app.post("/api/vision-ai/ollama/pull")
def vision_ai_ollama_pull(payload: dict | None = None):
    """v5.5 📥 Скачать vision-модель в Ollama (фоном) и включить ИИ-зрение на ней."""
    payload = payload or {}
    res = ollama_setup.start_pull(str(payload.get("model") or ""), apply=payload.get("apply", True) is not False)
    if not res.get("ok"):
        raise HTTPException(409 if "Уже идёт" in res.get("error", "") else 400, res.get("error"))
    return res


@app.post("/api/vision-ai/ollama/install")
def vision_ai_ollama_install(payload: dict | None = None):
    """v5.5 📥 Windows: скачать и тихо установить Ollama, затем скачать модель."""
    payload = payload or {}
    res = ollama_setup.start_install(str(payload.get("model") or ""), apply=payload.get("apply", True) is not False)
    if not res.get("ok"):
        raise HTTPException(409 if "Уже идёт" in res.get("error", "") else 400, res.get("error"))
    return res


@app.post("/api/vision-ai/ollama/start")
def vision_ai_ollama_start():
    """v5.5 ▶ Запустить сервер Ollama, если программа установлена, но не запущена."""
    res = ollama_setup.start_server_job()
    if not res.get("ok"):
        raise HTTPException(409, res.get("error"))
    return res


@app.post("/api/vision-ai/ollama/use")
def vision_ai_ollama_use(payload: dict | None = None):
    """v5.5 Включить ИИ-зрение на уже скачанной модели Ollama."""
    model = str((payload or {}).get("model") or "").strip().lower()
    if not ollama_setup.valid_model(model):
        raise HTTPException(400, "Не указана модель")
    ollama_setup.apply_model(model)
    return {"ok": True, "model": model}


@app.post("/api/vision-ai/ollama/cancel")
def vision_ai_ollama_cancel():
    return ollama_setup.cancel()


@app.get("/api/vision-ai/local")
async def vision_ai_local_status():
    """v5.8 🧠 Встроенный ИИ (без Ollama): скачан ли движок и модель, работает ли сервер, прогресс скачивания."""
    return await asyncio.to_thread(local_ai.status)


@app.post("/api/vision-ai/local/install")
def vision_ai_local_install(payload: dict | None = None):
    """v5.8 📥 Скачать встроенный ИИ (движок llama.cpp + Qwen3-VL-2B ~1,6 ГБ или 4B ~3 ГБ) фоном и включить ИИ-зрение."""
    payload = payload or {}
    backend = payload.get("backend")
    model = payload.get("model")
    res = local_ai.start_install(apply=payload.get("apply", True) is not False,
                                 backend=str(backend) if backend is not None else None,
                                 model=str(model) if model is not None else None)
    if not res.get("ok"):
        raise HTTPException(409 if "Уже идёт" in res.get("error", "") else 400, res.get("error"))
    return res


@app.post("/api/vision-ai/local/start")
def vision_ai_local_start():
    res = local_ai.start_server_job()
    if not res.get("ok"):
        raise HTTPException(409, res.get("error"))
    return res


@app.post("/api/vision-ai/local/stop")
def vision_ai_local_stop():
    return local_ai.stop_server()


@app.post("/api/vision-ai/local/use")
def vision_ai_local_use():
    """✅ Включить ИИ-зрение на встроенном ИИ (если он уже скачан)."""
    if not local_ai.installed(settings.load_settings()):
        raise HTTPException(400, "Встроенный ИИ ещё не скачан — нажмите «📥 Скачать встроенный ИИ»")
    local_ai.apply_settings()
    return {"ok": True, "model": local_ai.MODEL_ALIAS}


@app.post("/api/vision-ai/local/cancel")
def vision_ai_local_cancel():
    return local_ai.cancel()


@app.post("/api/vision-ai/local/remove")
def vision_ai_local_remove():
    """🗑 Удалить файлы встроенного ИИ (освободить ~1,6 ГБ)."""
    res = local_ai.remove()
    if not res.get("ok"):
        raise HTTPException(409, res.get("error"))
    return res


@app.get("/api/settings/presets")
def settings_presets():
    """v4.3: профили скорости/безопасности сбора и пресеты ИИ-зрения."""
    return {"speed": settings.SPEED_PROFILES, "speed_keys": list(settings.SPEED_KEYS),
            "default_speed": settings.DEFAULT_SPEED_PROFILE, "vision": settings.VISION_PRESETS}


@app.delete("/api/listings/{lid}")
def remove_listing(lid: int):
    db.delete_listing(lid)
    return {"ok": True}


@app.delete("/api/listings")
def clear_listings(status: str | None = None, keep_saved: bool = True):
    """v4.1: ⭐ «На выкуп» и лоты со статусами Закуп / Слежу / Оригинал / Продано по умолчанию не удаляются."""
    deleted = db.clear_listings(status=status, keep_saved=keep_saved)
    return {"deleted": deleted, "kept": db.count_saved_listings()}


@app.post("/api/blacklist-seller")
def blacklist_seller(payload: BlacklistSellerRequest):
    """v4.0 «🚫 В бан»: продавец (ID + ник + площадка) → data/blacklist.json; его лоты больше не показываются."""
    seller, seller_id, source = payload.seller.strip(), payload.seller_id.strip(), payload.source.strip()
    if payload.listing_id is not None:
        l = db.get_listing(payload.listing_id, commission_pct=_comm())
        if not l:
            raise HTTPException(404, "Лот не найден")
        seller = seller or (l.get("seller") or "").strip()
        seller_id = seller_id or (l.get("seller_id") or "").strip()
        source = source or (l.get("source") or "")
    if not seller and not seller_id:
        raise HTTPException(400, "У лота не указан продавец — забанить некого (нажмите «Догрузить», чтобы узнать продавца)")
    entry = blacklist.add(seller=seller, seller_id=seller_id, source=source, reason=payload.reason)
    removed = db.delete_listings_by_seller(seller, seller_id) if payload.delete_listings else 0
    return {"ok": True, "seller": seller, "seller_id": seller_id, "entry": entry, "removed_listings": removed}


@app.get("/api/blacklist")
def get_blacklist():
    return {"sellers": blacklist.list_entries(), "path": str(blacklist.path())}


@app.delete("/api/blacklist")
def unban_seller(key: str):
    if not blacklist.remove(key):
        raise HTTPException(404, "Такого продавца нет в бане")
    return {"ok": True}


# ---------------------------------------------------------------------------
# v4.0: ⭐ Избранное / На выкуп + калькулятор бюджета
# ---------------------------------------------------------------------------
@app.post("/api/listings/{lid}/favorite")
def toggle_favorite(lid: int, favorite: bool | None = None):
    l = db.get_listing(lid, commission_pct=_comm())
    if not l:
        raise HTTPException(404, "Лот не найден")
    val = (not l.get("favorite")) if favorite is None else bool(favorite)
    db.update_listing(lid, {"favorite": val})
    return db.get_listing(lid, commission_pct=_comm())


def cart_summary(items: list[dict], cfg: dict, budget: int | None = None) -> dict:
    """
    Корзина «На выкуп»: цена + доставка до ПВЗ (+ упаковка для перепродажи) по каждой вещи против бюджета.
    Если всё не влезает — подбираем, что купить в первую очередь (лучшая прибыль на вложенный рубль).
    """
    pvz = int(cfg.get("pvz_cost", 180) or 0)
    pack = int(cfg.get("packaging_cost", 30) or 0)
    budget = int(cfg.get("buy_budget", 5000) or 0) if budget is None else int(budget)
    rows = []
    for it in items:
        price = int(it.get("price") or 0)
        # v4.1: лот в «моём городе» (Настройки → my_city) — забираю сам, доставка до ПВЗ = 0 ₽
        local = bool(it.get("local_pickup")) or is_local_listing(it.get("location") or "", cfg.get("my_city") or "")
        delivery = 0 if local else pvz
        cost = price + delivery + pack
        rows.append({"id": it["id"], "title": it.get("title"), "price": price, "delivery": delivery, "packaging": pack,
                     "cost": cost, "profit": it.get("est_profit"), "roi": it.get("est_roi"),
                     "source": it.get("source"), "status": it.get("status"), "local": local})
    items_sum = sum(r["price"] for r in rows)
    total = sum(r["cost"] for r in rows)
    profit = sum(int(r["profit"] or 0) for r in rows)
    # что влезает в бюджет: жадно по прибыли на рубль вложений
    order = sorted(rows, key=lambda r: -((r["profit"] or 0) / r["cost"] if r["cost"] else 0))
    fit, spent = [], 0
    for r in order:
        if spent + r["cost"] <= budget:
            fit.append(r["id"])
            spent += r["cost"]
    return {
        "count": len(rows), "items_sum": items_sum, "delivery_sum": sum(r["delivery"] for r in rows),
        "packaging_sum": pack * len(rows), "local_count": sum(1 for r in rows if r["local"]),
        "total": total, "budget": budget, "left": budget - total, "over": max(0, total - budget),
        "expected_profit": profit, "expected_revenue": total + profit, "pvz_cost": pvz, "packaging_cost": pack,
        "fit_ids": fit, "fit_total": spent,
        "fit_profit": sum(int(r["profit"] or 0) for r in rows if r["id"] in fit), "rows": rows,
    }


@app.get("/api/cart")
def get_cart(budget: int | None = None):
    cfg = settings.load_settings()
    items = db.list_listings(favorite=True, sort="fav", limit=500, commission_pct=_comm())
    return {"items": items, "summary": cart_summary(items, cfg, budget)}


# ---------------------------------------------------------------------------
# v4.0: Telegram, снайпер, размеры
# ---------------------------------------------------------------------------
@app.post("/api/telegram/test")
async def telegram_test(payload: dict | None = None):
    cfg = settings.load_settings()
    if payload:
        payload = privacy.restore_secrets(payload, cfg)
        cfg = {**cfg, **{k: v for k, v in payload.items() if k in ("tg_token", "tg_chat_id", "tg_min_profit")}}
    res = await asyncio.to_thread(telegram.send_test, cfg)
    if not res.get("ok"):
        raise HTTPException(400, f"Telegram: {res.get('description') or 'ошибка'}")
    return {"ok": True}


@app.post("/api/telegram/send/{lid}")
async def telegram_send(lid: int):
    l = db.get_listing(lid, commission_pct=_comm())
    if not l:
        raise HTTPException(404, "Лот не найден")
    res = await asyncio.to_thread(telegram.send_item, l, settings.load_settings())
    if not res.get("ok"):
        raise HTTPException(400, f"Telegram: {res.get('description') or 'ошибка'}")
    db.mark_notified([lid])
    return {"ok": True}


@app.post("/api/sniper/run")
async def sniper_run():
    return await scheduler.run_sniper_once()


@app.get("/api/sizes")
def size_options():
    from app.sizes import FEED_SIZE_OPTIONS

    s = settings.load_settings()
    return {**FEED_SIZE_OPTIONS, "my_size": s.get("my_size") or "", "my_shoe_size": s.get("my_shoe_size") or ""}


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
    # v5.10 🛡️ токен Telegram, ключ ИИ и пароли прокси — замаскированы («••••ab12»), наружу целиком не уходят
    return privacy.public_settings(settings.load_settings())


@app.post("/api/settings")
def post_settings(payload: dict):
    before = settings.load_settings()
    saved = settings.save_settings(privacy.restore_secrets(payload, before))
    keys = ("commission_pct", "fat_min_profit", "fat_min_roi", "ship_cost_avito", "ship_cost_youla", "ship_cost_meshok",
            "pvz_cost", "packaging_cost", "season_enabled", "replica_ai_enabled", "replica_ai_strictness")
    if any(before.get(k) != saved.get(k) for k in keys):
        # Пороги «Весь жир» / комиссия / пересылка изменились -> пересчитываем сохранённые оценки
        db.recompute_assessments(float(saved.get("commission_pct", 7.0)))
    return privacy.public_settings(saved)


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
                results.append({"proxy": privacy.mask_proxy(p), "status": code, "ok": ok})
            except Exception as e:  # noqa: BLE001 — v5.10 🛡️ пароль прокси не уходит в ответ и текст ошибки
                results.append({"proxy": privacy.mask_proxy(p), "ok": False, "error": privacy.redact(str(e))[:140]})
        return {"results": results}

    return await asyncio.to_thread(_check_all)


# ---------------------------------------------------------------------------
# Подбор по фото (v4.0: app/photo_match — форма + цвет + тот же снимок)
# ---------------------------------------------------------------------------
def _public_http_url(u: str) -> bool:
    """v5.7: ссылка на фото — только http(s) на публичный хост (без localhost / 192.168… / 10… / file://)."""
    import ipaddress
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(u)
    except ValueError:
        return False
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if parts.scheme not in ("http", "https") or not host:
        return False
    if host == "localhost" or host.endswith((".localhost", ".local", ".lan", ".internal", ".home")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # обычное доменное имя; v5.8: и проверяем, куда оно указывает — «localtest.me» / «x.nip.io» ведут на
        # 127.0.0.1 и в домашнюю сеть (там сам API программы и встроенный ИИ на 127.0.0.1)
        return "." in host and _resolves_public(host)
    return ip.is_global


def _resolves_public(host: str) -> bool:
    """Все адреса домена — публичные. Домен не резолвится — пропускаем (скачивание всё равно не удастся)."""
    import ipaddress
    import socket

    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        return True
    for info in infos:
        try:
            if not ipaddress.ip_address(str(info[4][0]).split("%", 1)[0]).is_global:
                return False
        except ValueError:
            return False
    return True


async def _ref_from_request(file: UploadFile | None, image_url: str) -> tuple[dict | None, str]:
    if file and file.filename:
        data = await file.read()
        if not data:
            return None, "Файл пустой"
        if len(data) > 15 * 1024 * 1024:
            return None, "Файл больше 15 МБ — сожмите фото или сделайте скриншот"
        ref = await asyncio.to_thread(vision.photo_check_bytes, data)
        return ref, "" if ref else "Не удалось прочитать изображение (поддерживаются JPG, PNG, WEBP)"
    u = (image_url or "").strip()
    if u:
        if not await asyncio.to_thread(_public_http_url, u):
            return None, "Нужна публичная ссылка на фото: http(s)://… (не localhost и не адрес домашней сети)"
        ref = await asyncio.to_thread(vision.photo_check_url, u, 10)
        return ref, "" if ref else ("Не удалось скачать фото по ссылке (площадка не отдала картинку). "
                                    "Сохраните фото и загрузите файлом или вставьте скриншот Ctrl+V.")
    return None, "Загрузите фото, вставьте скриншот (Ctrl+V) или укажите ссылку на картинку"


@app.post("/api/photo-search")
async def photo_search(
    file: UploadFile | None = File(None),
    image_url: str = Form(""),
    threshold: int = Form(12),
    filter_id: Optional[int] = Form(None),
    limit: int = Form(500),
    hint: str = Form(""),
    min_score: int = Form(45),
):
    """
    v4.0 «Подбор по фото»: анализ снимка (каталожный фон, цвета) + похожие лоты в базе (форма и цвет) +
    угаданные бренд/тип и запросы для скана площадок + ссылки Google Lens / Яндекс.
    Ошибки всегда приходят JSON-ом с понятным текстом (detail) — UI показывает их и ссылки на Lens/Яндекс.
    """
    ref, err = await _ref_from_request(file, image_url)
    if not ref:
        raise HTTPException(400, err)
    res = await asyncio.to_thread(photo_match.match, ref, image_url.strip(), hint, None, max(20, min(95, min_score)))
    res["threshold"] = threshold
    return res


@app.post("/api/listings/{lid}/similar-photos")
async def similar_photos_for_listing(lid: int, threshold: int = 12, min_score: int = 45):
    """«🔍 Пробить фото» с карточки: похожие/те же снимки в базе + ссылки Lens/Яндекс по фото лота."""
    l = db.get_listing(lid, commission_pct=_comm())
    if not l:
        raise HTTPException(404, "Лот не найден")
    rows = {r["id"]: r for r in db.visual_candidates()}
    row = rows.get(lid) or {}
    ref = {"image_hash": l.get("image_hash") or "", "image_sig": row.get("image_sig") or "",
           "catalog_photo": l.get("catalog_photo")}
    if (not ref["image_hash"] or not ref["image_sig"]) and str(l.get("image_url") or "").startswith("http"):
        chk = await asyncio.to_thread(vision.photo_check_url, l["image_url"], 8)
        if chk:
            ref = chk
            db.update_listing(lid, {"image_hash": chk["image_hash"], "catalog_photo": chk["catalog_photo"],
                                    "image_sig": chk.get("image_sig") or ""})
    if not ref.get("image_hash") and not ref.get("image_sig"):
        return {"ref_hash": "", "scanned": 0, "count": 0, "matches": [], "same_shot": 0, "threshold": threshold,
                "lens": photo_match.lens_links(l.get("image_url") or ""), "guess": {}, "queries": [],
                "warnings": ["Фото лота не удалось скачать — проверьте его через Google Lens / Яндекс по кнопкам ниже."],
                "ref": {}}
    # подсказка из самого лота: бренд + тип вещи (или короткий заголовок) — чтобы были запросы для скана площадок
    hint = " ".join(x for x in (l.get("brand") or "", photo_match.kind_of(l.get("title") or "") or "") if x).strip()
    if not hint:
        hint = " ".join((l.get("title") or "").split()[:4])
    res = await asyncio.to_thread(photo_match.match, ref, l.get("image_url") or "", hint, lid, max(20, min(95, min_score)), False)
    res["threshold"] = threshold
    return res


@app.post("/api/recompute-hashes")
async def recompute_hashes(limit: int = 300):
    def _work():
        items = db.list_listings(limit=limit, commission_pct=_comm())
        computed = vision.batch_photo_check(items, max_workers=8)
        for lid, r in computed.items():
            db.update_listing(lid, {"image_hash": r["image_hash"], "catalog_photo": r["catalog_photo"],
                                    "image_sig": r.get("image_sig") or ""})
        dupes = db.refresh_photo_dupes()
        return {"done": len(computed), "remaining": db.count_listings_without_hash(), "dupes": dupes}

    return await asyncio.to_thread(_work)


# ---------------------------------------------------------------------------
# Раздача фронтенда
# ---------------------------------------------------------------------------
if FRONTEND_DIR.exists():
    @app.get("/")
    def index():
        return FileResponse(FRONTEND_DIR / "index.html")

    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="static")
