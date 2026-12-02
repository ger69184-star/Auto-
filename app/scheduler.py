"""
Фоновый планировщик: периодически обходит все включённые фильтры (тихо, с задержками)
и при необходимости подмешивает демо-поток, имитирующий живое поступление лотов.
Запускается в lifespan приложения (см. app/main.py).
"""
import asyncio
import logging
from datetime import datetime, timezone

from app import db, settings
from app.avito import search_avito
from app.matcher import detect_brand, score_against_filter

log = logging.getLogger("scheduler")

STATE = {
    "last_scan_at": None,
    "last_found": 0,
    "last_demo_added": 0,
    "running": False,
}


def _store_filter_results(f: dict, items: list[dict]) -> int:
    stored = 0
    for raw in items:
        score, reasons, passed = score_against_filter(raw, f)
        raw["score"] = 0 if not passed else score
        raw["reasons"] = reasons
        raw["filter_id"] = f["id"]
        raw["brand"] = raw.get("brand") or detect_brand(
            f"{raw.get('title','')} {raw.get('description','')}"
        )
        db.upsert_listing(raw)
        stored += 1
    db.update_filter_run(f["id"], stored)
    return stored


async def scan_once() -> dict:
    """Один цикл: прогон всех включённых фильтров + опциональный демо-поток."""
    if STATE["running"]:
        return {"skipped": True}
    STATE["running"] = True
    try:
        s = settings.load_settings()
        found_total = 0
        filters_run = 0

        if s.get("auto_scan"):
            for f in db.list_filters(only_enabled=True):
                try:
                    items, warnings = await asyncio.to_thread(search_avito, f)
                except Exception as e:  # noqa: BLE001
                    items, warnings = [], [str(e)]
                if warnings:
                    log.warning("Фильтр «%s»: %s", f["name"], warnings[0])
                found_total += _store_filter_results(f, items)
                filters_run += 1
                # небольшая пауза между фильтрами, чтобы не «активить»
                await asyncio.sleep(1.0)

        demo_added = 0
        if s.get("demo_stream"):
            demo_added = await asyncio.to_thread(db.insert_demo_stream_listing)

        STATE["last_scan_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        STATE["last_found"] = found_total
        STATE["last_demo_added"] = demo_added
        return {
            "filters_run": filters_run,
            "found": found_total,
            "demo_added": demo_added,
            "scanned_at": STATE["last_scan_at"],
        }
    finally:
        STATE["running"] = False


async def _loop() -> None:
    # первый прогон сразу после старта, чтобы превью «ожило»
    try:
        await scan_once()
    except Exception as e:  # noqa: BLE001
        log.warning("первый скан не удался: %s", e)

    while True:
        s = settings.load_settings()
        interval = max(1, int(s.get("scan_interval_min", 5)))
        await asyncio.sleep(interval * 60)
        try:
            await scan_once()
        except Exception as e:  # noqa: BLE001
            log.warning("ошибка скана: %s", e)


def start() -> asyncio.Task:
    return asyncio.create_task(_loop())


def status() -> dict:
    return {
        "running": STATE["running"],
        "last_scan_at": STATE["last_scan_at"],
        "last_found": STATE["last_found"],
        "last_demo_added": STATE["last_demo_added"],
    }
