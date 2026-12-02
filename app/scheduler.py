"""
Фоновый планировщик сканирования включённых фильтров.
По умолчанию авто-скан ВЫКЛЮЧЕН — никаких самопроизвольных запросов и WARNING при старте.
Когда пользователь запускает скан вручную или включает авто-скан в настройках,
планировщик аккуратно обходит фильтры по очереди.
"""
import asyncio
import logging
from datetime import datetime, timezone

from app import db, settings
from app.avito import scan_avito_pipeline, search_avito
from app.matcher import score_against_filter

log = logging.getLogger("scheduler")

STATE = {
    "running": False,
    "last_scan_at": None,
    "last_found": 0,
    "last_raw": 0,
    "last_junk": 0,
    "last_clothing": 0,
    "last_footwear": 0,
    "last_engine": "",
    "last_blocked": False,
    "last_warnings": [],
}


def _now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def store_items_for_filter(items: list[dict], f: dict | None = None) -> tuple[int, int, int]:
    """
    Оценивает и сохраняет объявления в БД.
    Возвращает (stored_count, clothing_stored, footwear_stored).
    """
    stored = 0
    c_cnt = 0
    fw_cnt = 0
    fid = f["id"] if f and f.get("id") else None

    for raw in items:
        score, reasons, passed = score_against_filter(raw, f)
        if not passed:
            continue
        raw["score"] = score
        raw["reasons"] = reasons
        raw["filter_id"] = fid
        db.upsert_listing(raw)
        stored += 1
        if raw.get("category") == "clothing":
            c_cnt += 1
        elif raw.get("category") == "footwear":
            fw_cnt += 1

    if fid is not None:
        db.update_filter_run(fid, stored)

    return stored, c_cnt, fw_cnt


async def run_manual_scan(params: dict) -> dict:
    """Ручной скан по параметрам из панели сканирования."""
    if STATE["running"]:
        return {"skipped": True, "message": "Сканирование уже выполняется, подождите пару секунд."}

    STATE["running"] = True
    try:
        res = await asyncio.to_thread(
            scan_avito_pipeline,
            query=params.get("query", ""),
            include_keywords="",
            exclude_keywords=params.get("exclude_keywords", ""),
            item_type=params.get("item_type", "both"),
            region=params.get("region", "all"),
            pages=params.get("pages", 1),
            sort_avito=params.get("sort_avito", "date"),
        )

        virtual_filter = {
            "id": None,
            "brands": params.get("query", ""),
            "exclude_keywords": params.get("exclude_keywords", ""),
            "item_type": params.get("item_type", "both"),
            "min_price": params.get("min_price"),
            "max_price": params.get("max_price"),
            "size": params.get("size", ""),
            "condition": "any",
        }
        stored, c_cnt, fw_cnt = await asyncio.to_thread(store_items_for_filter, res["items"], virtual_filter)
        filtered_by_conds = max(0, len(res["items"]) - stored)
        total_junk = res["junk_filtered"] + filtered_by_conds

        STATE.update({
            "last_scan_at": _now_str(),
            "last_found": stored,
            "last_raw": res["raw_found"],
            "last_junk": total_junk,
            "last_clothing": c_cnt,
            "last_footwear": fw_cnt,
            "last_engine": res["engine"],
            "last_blocked": res["blocked"],
            "last_warnings": res["warnings"],
        })
        return {
            "skipped": False,
            "raw_found": res["raw_found"],
            "junk_filtered": total_junk,
            "stored": stored,
            "clothing_count": c_cnt,
            "footwear_count": fw_cnt,
            "engine": res["engine"],
            "blocked": res["blocked"],
            "warnings": res["warnings"],
            "scanned_at": STATE["last_scan_at"],
        }
    finally:
        STATE["running"] = False


async def scan_all_filters() -> dict:
    """Прогон всех включённых фильтров (вручную кнопкой «Запустить все» или по расписанию)."""
    if STATE["running"]:
        return {"skipped": True, "message": "Сканирование уже выполняется"}

    enabled = db.list_filters(only_enabled=True)
    if not enabled:
        return {
            "skipped": False,
            "filters_run": 0,
            "raw_found": 0,
            "junk_filtered": 0,
            "stored": 0,
            "clothing_count": 0,
            "footwear_count": 0,
            "blocked": False,
            "warnings": ["Нет включённых фильтров. Создайте фильтр или используйте ручной скан."],
        }

    STATE["running"] = True
    try:
        total_raw = 0
        total_junk = 0
        total_stored = 0
        total_c = 0
        total_fw = 0
        all_warnings: list[str] = []
        blocked_any = False
        engine = "chrome_tls"

        for idx, f in enumerate(enabled):
            items, warns, meta = await asyncio.to_thread(search_avito, f)
            engine = meta.get("engine", engine)
            total_raw += meta.get("raw_found", 0)
            st, c_cnt, fw_cnt = await asyncio.to_thread(store_items_for_filter, items, f)
            total_junk += meta.get("junk_filtered", 0) + max(0, len(items) - st)
            total_stored += st
            total_c += c_cnt
            total_fw += fw_cnt
            for w in warns:
                if w not in all_warnings:
                    all_warnings.append(w)
            if meta.get("blocked"):
                blocked_any = True
                break
            if idx + 1 < len(enabled):
                await asyncio.sleep(1.5)

        STATE.update({
            "last_scan_at": _now_str(),
            "last_found": total_stored,
            "last_raw": total_raw,
            "last_junk": total_junk,
            "last_clothing": total_c,
            "last_footwear": total_fw,
            "last_engine": engine,
            "last_blocked": blocked_any,
            "last_warnings": all_warnings,
        })
        return {
            "skipped": False,
            "filters_run": len(enabled),
            "raw_found": total_raw,
            "junk_filtered": total_junk,
            "stored": total_stored,
            "clothing_count": total_c,
            "footwear_count": total_fw,
            "engine": engine,
            "blocked": blocked_any,
            "warnings": all_warnings,
            "scanned_at": STATE["last_scan_at"],
        }
    finally:
        STATE["running"] = False


async def _loop() -> None:
    """Фоновый цикл: спит и запускается ТОЛЬКО если пользователь явно включил auto_scan."""
    while True:
        await asyncio.sleep(30)
        cfg = settings.load_settings()
        if not cfg.get("auto_scan"):
            continue
        interval_sec = max(120, int(cfg.get("scan_interval_min", 15)) * 60)
        # Проверяем, прошло ли достаточно времени с последнего запуска
        last_ts = getattr(_loop, "_last_auto_ts", 0.0)
        now_ts = asyncio.get_running_loop().time()
        if now_ts - last_ts < interval_sec:
            continue
        _loop._last_auto_ts = now_ts  # type: ignore[attr-defined]
        try:
            await scan_all_filters()
        except Exception as e:  # noqa: BLE001
            log.info("Авто-скан пропущен: %s", e)


def start() -> asyncio.Task:
    return asyncio.create_task(_loop())


def status() -> dict:
    return dict(STATE)
