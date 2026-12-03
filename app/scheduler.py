"""
Координатор ручного и фонового сканирования с жёсткой защитой от зависаний,
живым прогрессом по шагам и записью истории сканов в SQLite.
"""
import asyncio
import logging
import time
from datetime import datetime, timezone

from app import db, settings
from app.avito import reset_all_engines, scan_avito_pipeline, search_avito
from app.matcher import score_against_filter

log = logging.getLogger("scheduler")

STATE = {
    "running": False,
    "started_ts": 0.0,
    "progress_step": 0,
    "progress_total": 0,
    "progress_pct": 0,
    "progress_label": "",
    "last_scan_at": None,
    "last_found": 0,
    "last_new": 0,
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


def _set_progress(step: int, total: int, label: str) -> None:
    pct = round(step / total * 100) if total > 0 else 0
    STATE["progress_step"] = step
    STATE["progress_total"] = total
    STATE["progress_pct"] = min(99, max(5, pct))
    STATE["progress_label"] = label


def _check_stuck_running() -> bool:
    """Автоматически снимает флаг running, если предыдущая задача зависла дольше 170 сек."""
    if STATE["running"] and STATE.get("started_ts"):
        if time.time() - float(STATE["started_ts"]) > 170.0:
            log.warning("Предыдущий скан превысил лимит времени — сбрасываем блокировку.")
            STATE["running"] = False
            reset_all_engines(clear_cookies=False)
            return False
    return bool(STATE["running"])


def force_reset(clear_cookies: bool = False) -> dict:
    """Ручной сброс состояния сканера и перезапуск сетевых/браузерных сессий."""
    STATE["running"] = False
    STATE["progress_pct"] = 0
    STATE["progress_label"] = "Сессия обновлена"
    res = reset_all_engines(clear_cookies=clear_cookies)
    return {"ok": True, **res}


def store_items_for_filter(items: list[dict], f: dict | None = None) -> tuple[int, int, int, int]:
    """
    Оценивает и сохраняет объявления в БД.
    Возвращает (stored_count, newly_inserted, clothing_stored, footwear_stored).
    """
    stored = 0
    newly_inserted = 0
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
        _, is_new = db.upsert_listing(raw)
        stored += 1
        if is_new:
            newly_inserted += 1
        if raw.get("category") == "clothing":
            c_cnt += 1
        elif raw.get("category") == "footwear":
            fw_cnt += 1

    if fid is not None:
        db.update_filter_run(fid, stored)

    return stored, newly_inserted, c_cnt, fw_cnt


async def run_manual_scan(params: dict) -> dict:
    if _check_stuck_running():
        return {"skipped": True, "message": "Сканирование уже выполняется, подождите пару секунд."}

    STATE["running"] = True
    STATE["started_ts"] = time.time()
    _set_progress(0, 1, "Подготовка запроса к Avito…")
    try:
        res = await asyncio.wait_for(
            asyncio.to_thread(
                scan_avito_pipeline,
                query=params.get("query", ""),
                include_keywords="",
                exclude_keywords=params.get("exclude_keywords", ""),
                item_type=params.get("item_type", "both"),
                region=params.get("region", "all"),
                pages=params.get("pages", 1),
                sort_avito=params.get("sort_avito", "date"),
                min_price=params.get("min_price"),
                max_price=params.get("max_price"),
                only_delivery=bool(params.get("only_delivery", False)),
                expand_cyrillic=params.get("expand_cyrillic"),
                on_progress=_set_progress,
            ),
            timeout=160.0,
        )

        STATE["progress_label"] = "Оценка состояния, маржи и сохранение в базу…"
        virtual_filter = {
            "id": None,
            "brands": params.get("query", ""),
            "exclude_keywords": params.get("exclude_keywords", ""),
            "item_type": params.get("item_type", "both"),
            "min_price": params.get("min_price"),
            "max_price": params.get("max_price"),
            "size": params.get("size", ""),
            "only_delivery": bool(params.get("only_delivery", False)),
            "condition": params.get("condition") or "any",
        }
        stored, newly_added, c_cnt, fw_cnt = await asyncio.to_thread(
            store_items_for_filter, res["items"], virtual_filter
        )
        filtered_by_conds = max(0, len(res["items"]) - stored)
        total_junk = res["junk_filtered"] + filtered_by_conds

        STATE.update({
            "progress_pct": 100,
            "progress_label": "Готово",
            "last_scan_at": _now_str(),
            "last_found": stored,
            "last_new": newly_added,
            "last_raw": res["raw_found"],
            "last_junk": total_junk,
            "last_clothing": c_cnt,
            "last_footwear": fw_cnt,
            "last_engine": res["engine"],
            "last_blocked": res["blocked"],
            "last_warnings": res["warnings"],
        })

        await asyncio.to_thread(
            db.add_scan_log,
            {
                "mode": "manual",
                "query_label": params.get("query") or "Авто-подборка топ-брендов",
                "engine": res["engine"],
                "raw_found": res["raw_found"],
                "junk_filtered": total_junk,
                "stored": stored,
                "clothing_count": c_cnt,
                "footwear_count": fw_cnt,
                "blocked": res["blocked"],
                "warning_text": "; ".join(res["warnings"]),
            },
        )

        return {
            "skipped": False,
            "raw_found": res["raw_found"],
            "junk_filtered": total_junk,
            "stored": stored,
            "newly_added": newly_added,
            "clothing_count": c_cnt,
            "footwear_count": fw_cnt,
            "engine": res["engine"],
            "blocked": res["blocked"],
            "warnings": res["warnings"],
            "scanned_at": STATE["last_scan_at"],
        }
    except asyncio.TimeoutError:
        reset_all_engines(clear_cookies=False)
        return {
            "skipped": False,
            "raw_found": 0,
            "junk_filtered": 0,
            "stored": 0,
            "newly_added": 0,
            "clothing_count": 0,
            "footwear_count": 0,
            "engine": "timeout",
            "blocked": True,
            "warnings": ["Превышен лимит ожидания ответа Avito. Сессия автоматически перезапущена — повторите скан."],
            "scanned_at": _now_str(),
        }
    finally:
        STATE["running"] = False


async def scan_all_filters() -> dict:
    if _check_stuck_running():
        return {"skipped": True, "message": "Сканирование уже выполняется"}

    enabled = db.list_filters(only_enabled=True)
    if not enabled:
        return {
            "skipped": False,
            "filters_run": 0,
            "raw_found": 0,
            "junk_filtered": 0,
            "stored": 0,
            "newly_added": 0,
            "clothing_count": 0,
            "footwear_count": 0,
            "blocked": False,
            "warnings": ["Нет включённых фильтров. Создайте фильтр или используйте ручной скан."],
        }

    STATE["running"] = True
    STATE["started_ts"] = time.time()
    _set_progress(0, len(enabled), "Запуск сохранённых фильтров…")
    try:
        total_raw = 0
        total_junk = 0
        total_stored = 0
        total_new = 0
        total_c = 0
        total_fw = 0
        all_warnings: list[str] = []
        blocked_any = False
        engine = "chrome_tls"

        for idx, f in enumerate(enabled):
            _set_progress(idx + 1, len(enabled), f"Фильтр {idx + 1}/{len(enabled)}: «{f['name']}»")
            items, warns, meta = await asyncio.wait_for(
                asyncio.to_thread(search_avito, f),
                timeout=150.0,
            )
            engine = meta.get("engine", engine)
            total_raw += meta.get("raw_found", 0)
            st, new_cnt, c_cnt, fw_cnt = await asyncio.to_thread(store_items_for_filter, items, f)
            total_junk += meta.get("junk_filtered", 0) + max(0, len(items) - st)
            total_stored += st
            total_new += new_cnt
            total_c += c_cnt
            total_fw += fw_cnt
            for w in warns:
                if w not in all_warnings:
                    all_warnings.append(w)
            if meta.get("blocked"):
                blocked_any = True
                break
            if idx + 1 < len(enabled):
                await asyncio.sleep(1.3)

        STATE.update({
            "progress_pct": 100,
            "progress_label": "Готово",
            "last_scan_at": _now_str(),
            "last_found": total_stored,
            "last_new": total_new,
            "last_raw": total_raw,
            "last_junk": total_junk,
            "last_clothing": total_c,
            "last_footwear": total_fw,
            "last_engine": engine,
            "last_blocked": blocked_any,
            "last_warnings": all_warnings,
        })

        await asyncio.to_thread(
            db.add_scan_log,
            {
                "mode": "filters",
                "query_label": f"Все фильтры ({len(enabled)} шт.)",
                "engine": engine,
                "raw_found": total_raw,
                "junk_filtered": total_junk,
                "stored": total_stored,
                "clothing_count": total_c,
                "footwear_count": total_fw,
                "blocked": blocked_any,
                "warning_text": "; ".join(all_warnings),
            },
        )

        return {
            "skipped": False,
            "filters_run": len(enabled),
            "raw_found": total_raw,
            "junk_filtered": total_junk,
            "stored": total_stored,
            "newly_added": total_new,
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
    while True:
        await asyncio.sleep(30)
        cfg = settings.load_settings()
        if not cfg.get("auto_scan"):
            continue
        interval_sec = max(120, int(cfg.get("scan_interval_min", 15)) * 60)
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
    _check_stuck_running()
    return dict(STATE)
