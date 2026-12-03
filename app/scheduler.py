"""
Координатор ручного и фонового сканирования Avito + Юла + Мешок с жёсткой защитой от зависаний,
живым прогрессом, статистикой по площадкам, режимом «🔥 Весь жир» и журналом сканов в SQLite.
"""
import asyncio
import logging
import time
from datetime import datetime, timezone

from app import db, settings, vision
from app.avito import reset_all_engines
from app.config import HIGH_FAKE_RISK_BRANDS, SOURCES, resolve_scan_sources
from app.matcher import score_against_filter
from app.scanner import filter_to_params, scan_marketplaces

log = logging.getLogger("scheduler")

SCAN_TIMEOUT_SEC = 170.0
STUCK_AFTER_SEC = 240.0  # скан (170 с) + проверка фото и сохранение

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
    "last_fat": 0,
    "last_engine": "",
    "last_mode": "normal",
    "last_blocked": False,
    "last_warnings": [],
    "last_by_source": {},
    "last_replicas": 0,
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
    """Автоматически снимает флаг running, если предыдущая задача зависла дольше лимита."""
    if STATE["running"] and STATE.get("started_ts"):
        if time.time() - float(STATE["started_ts"]) > STUCK_AFTER_SEC:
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


def store_items_for_filter(items: list[dict], f: dict | None = None) -> tuple[int, int, int, int, int, dict, int]:
    """
    Оценивает и сохраняет объявления в БД.
    Возвращает (stored, newly_inserted, clothing, footwear, fat_count, stored_by_source, replicas_dropped).
    v3.6: 🤖 ИИ-антиреплика отсеивает «явные реплики» ещё до записи в базу (настройка replica_ai_drop).
    """
    stored = 0
    newly_inserted = 0
    c_cnt = 0
    fw_cnt = 0
    fat_cnt = 0
    by_src: dict[str, int] = {}
    fid = f["id"] if f and f.get("id") else None
    cfg = settings.load_settings()
    drop_replicas = bool(cfg.get("replica_ai_enabled", True)) and bool(cfg.get("replica_ai_drop", True))
    replicas = 0
    comm = float(cfg.get("commission_pct", 7.0) or 7.0)

    # v3.5: проверяем главное фото хайп-брендов на «каталожность» (белый студийный фон Poizon/1688)
    if cfg.get("photo_check_scan", True):
        try:
            vision.check_items_inplace(items, limit=24, max_workers=10, only_brands=HIGH_FAKE_RISK_BRANDS)
        except Exception as e:  # noqa: BLE001
            log.info("Проверка фото пропущена: %s", e)

    for raw in items:
        score, reasons, passed = score_against_filter(raw, f, commission_pct=comm, cfg=cfg)
        if not passed:
            continue
        if drop_replicas and raw.get("ai_verdict") == "replica":
            replicas += 1
            continue
        raw["score"] = score
        raw["reasons"] = reasons
        raw["filter_id"] = fid
        _, is_new = db.upsert_listing(raw)
        stored += 1
        src = raw.get("source") or "avito"
        by_src[src] = by_src.get(src, 0) + 1
        if is_new:
            newly_inserted += 1
        if raw.get("category") == "clothing":
            c_cnt += 1
        elif raw.get("category") == "footwear":
            fw_cnt += 1
        if int(raw.get("fat_score") or 0) >= 50:
            fat_cnt += 1

    if fid is not None:
        db.update_filter_run(fid, stored)

    return stored, newly_inserted, c_cnt, fw_cnt, fat_cnt, by_src, replicas


def _merge_by_source(scan_by_src: dict, stored_by_src: dict) -> dict:
    out = {}
    for src, st in (scan_by_src or {}).items():
        out[src] = {**st, "stored": int(stored_by_src.get(src, 0))}
    return out


def _timeout_result(mode: str) -> dict:
    return {
        "skipped": False,
        "raw_found": 0,
        "junk_filtered": 0,
        "stored": 0,
        "newly_added": 0,
        "clothing_count": 0,
        "footwear_count": 0,
        "fat_count": 0,
        "engine": "timeout",
        "mode": mode,
        "blocked": True,
        "by_source": {},
        "warnings": ["Превышен лимит ожидания ответа площадок. Сессии автоматически перезапущены — повторите скан."],
        "scanned_at": _now_str(),
    }


async def run_manual_scan(params: dict) -> dict:
    if _check_stuck_running():
        return {"skipped": True, "message": "Сканирование уже выполняется, подождите пару секунд."}

    mode = params.get("mode") or "normal"
    cfg = settings.load_settings()
    sources = resolve_scan_sources(params.get("sources"), cfg.get("sources_enabled"))
    STATE["running"] = True
    STATE["started_ts"] = time.time()
    names = ", ".join(SOURCES[s]["label"] for s in sources)
    _set_progress(0, 1, f"{'🔥 Весь жир' if mode == 'fat' else 'Скан'}: подготовка запросов ({names})…")
    try:
        res = await asyncio.wait_for(
            asyncio.to_thread(scan_marketplaces, params, sources, mode, _set_progress),
            timeout=SCAN_TIMEOUT_SEC,
        )

        STATE["progress_label"] = "Оценка состояния, подделок, маржи и сохранение в базу…"
        virtual_filter = {
            "id": None,
            "brands": params.get("query", "") if mode != "fat" else "",
            "exclude_keywords": params.get("exclude_keywords", ""),
            "item_type": params.get("item_type", "both"),
            "min_price": params.get("min_price"),
            "max_price": params.get("max_price"),
            "size": params.get("size", ""),
            "only_delivery": bool(params.get("only_delivery", False)),
            "condition": params.get("condition") or "any",
        }
        stored, newly_added, c_cnt, fw_cnt, fat_cnt, stored_by_src, replicas = await asyncio.to_thread(
            store_items_for_filter, res["items"], virtual_filter
        )
        filtered_by_conds = max(0, len(res["items"]) - stored - replicas)
        total_junk = res["junk_filtered"] + filtered_by_conds
        by_source = _merge_by_source(res.get("by_source") or {}, stored_by_src)

        top_fat = []
        if mode == "fat":
            top_fat = [
                {
                    "id": x["id"], "title": x["title"], "price": x["price"], "source": x.get("source"),
                    "est_profit": x.get("est_profit"), "est_roi": x.get("est_roi"), "fat_score": x.get("fat_score"),
                }
                for x in await asyncio.to_thread(
                    lambda: db.list_listings(sort="fat", fat_only=True, limit=10, commission_pct=float(cfg.get("commission_pct", 7.0)))
                )
            ]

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
            "last_fat": fat_cnt,
            "last_engine": res["engine"],
            "last_mode": mode,
            "last_blocked": res["blocked"],
            "last_warnings": res["warnings"],
            "last_by_source": by_source,
            "last_replicas": replicas,
        })

        await asyncio.to_thread(
            db.add_scan_log,
            {
                "mode": "fat" if mode == "fat" else "manual",
                "query_label": res.get("query_used") or params.get("query") or "Авто-подборка топ-брендов",
                "engine": res["engine"],
                "raw_found": res["raw_found"],
                "junk_filtered": total_junk,
                "stored": stored,
                "clothing_count": c_cnt,
                "footwear_count": fw_cnt,
                "fat_count": fat_cnt,
                "sources": ",".join(res.get("sources") or sources),
                "blocked": res["blocked"],
                "warning_text": "; ".join(res["warnings"]),
            },
        )

        return {
            "skipped": False,
            "mode": mode,
            "raw_found": res["raw_found"],
            "junk_filtered": total_junk,
            "stored": stored,
            "newly_added": newly_added,
            "clothing_count": c_cnt,
            "footwear_count": fw_cnt,
            "fat_count": fat_cnt,
            "top_fat": top_fat,
            "replicas_filtered": replicas,
            "relaxed": bool(res.get("relaxed")),
            "engine": res["engine"],
            "blocked": res["blocked"],
            "warnings": res["warnings"],
            "by_source": by_source,
            "sources": res.get("sources") or sources,
            "scanned_at": STATE["last_scan_at"],
        }
    except asyncio.TimeoutError:
        reset_all_engines(clear_cookies=False)
        return _timeout_result(mode)
    finally:
        STATE["running"] = False


async def run_filter_scan(f: dict) -> dict:
    """Скан одного сохранённого фильтра по его площадкам."""
    cfg = settings.load_settings()
    srcs = resolve_scan_sources(f.get("sources"), cfg.get("sources_enabled"))
    res = await asyncio.wait_for(
        asyncio.to_thread(scan_marketplaces, filter_to_params(f), srcs, "normal", None),
        timeout=SCAN_TIMEOUT_SEC,
    )
    stored, new_cnt, c_cnt, fw_cnt, fat_cnt, by_src, replicas = await asyncio.to_thread(store_items_for_filter, res["items"], f)
    res["replicas_filtered"] = replicas
    res["stored"] = stored
    res["newly_added"] = new_cnt
    res["clothing_stored"] = c_cnt
    res["footwear_stored"] = fw_cnt
    res["fat_count"] = fat_cnt
    res["junk_filtered"] = res["junk_filtered"] + max(0, len(res["items"]) - stored - replicas)
    res["by_source"] = _merge_by_source(res.get("by_source") or {}, by_src)
    return res


async def run_single_filter_guarded(f: dict) -> dict:
    """v3.6: запуск одного фильтра из UI с той же блокировкой, что и ручной скан (раньше два скана шли параллельно
    и делили один браузер/сессию — отсюда капчи и «зависания»)."""
    if _check_stuck_running():
        return {"skipped": True, "message": "Сканирование уже выполняется, подождите пару секунд."}
    STATE["running"] = True
    STATE["started_ts"] = time.time()
    _set_progress(0, 1, f"Фильтр «{f.get('name') or ''}»…")
    try:
        return await run_filter_scan(f)
    finally:
        STATE["running"] = False
        STATE["progress_pct"] = 100
        STATE["progress_label"] = "Готово"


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
            "fat_count": 0,
            "blocked": False,
            "by_source": {},
            "warnings": ["Нет включённых фильтров. Создайте фильтр или используйте ручной скан."],
        }

    STATE["running"] = True
    STATE["started_ts"] = time.time()
    _set_progress(0, len(enabled), "Запуск сохранённых фильтров…")
    try:
        total_raw = total_junk = total_stored = total_new = total_c = total_fw = total_fat = total_rep = 0
        all_warnings: list[str] = []
        blocked_all = True
        engines: list[str] = []
        by_source: dict[str, dict] = {}

        for idx, f in enumerate(enabled):
            STATE["started_ts"] = time.time()  # каждый фильтр — свой лимит времени
            _set_progress(idx + 1, len(enabled), f"Фильтр {idx + 1}/{len(enabled)}: «{f['name']}»")
            try:
                res = await run_filter_scan(f)
            except asyncio.TimeoutError:
                reset_all_engines(clear_cookies=False)
                all_warnings.append(f"Фильтр «{f['name']}»: превышено время ожидания")
                continue
            engines.append(res.get("engine", ""))
            total_raw += res.get("raw_found", 0)
            total_junk += res.get("junk_filtered", 0)
            total_stored += res["stored"]
            total_new += res["newly_added"]
            total_c += res["clothing_stored"]
            total_fw += res["footwear_stored"]
            total_fat += res["fat_count"]
            total_rep += int(res.get("replicas_filtered") or 0)
            if not res.get("blocked"):
                blocked_all = False
            for src, st in (res.get("by_source") or {}).items():
                agg = by_source.setdefault(src, {"label": st.get("label", src), "raw_found": 0, "junk_filtered": 0, "found": 0, "stored": 0, "engine": "", "blocked": False})
                for k in ("raw_found", "junk_filtered", "found", "stored"):
                    agg[k] += int(st.get(k) or 0)
                agg["engine"] = st.get("engine") or agg["engine"]
                agg["blocked"] = agg["blocked"] or bool(st.get("blocked"))
            for w in res.get("warnings") or []:
                if w not in all_warnings:
                    all_warnings.append(w)
            if idx + 1 < len(enabled):
                await asyncio.sleep(1.3)

        engine = engines[-1] if engines else "—"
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
            "last_fat": total_fat,
            "last_engine": engine,
            "last_mode": "filters",
            "last_blocked": blocked_all,
            "last_warnings": all_warnings,
            "last_by_source": by_source,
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
                "fat_count": total_fat,
                "sources": ",".join(by_source.keys()),
                "blocked": blocked_all,
                "warning_text": "; ".join(all_warnings),
            },
        )

        return {
            "skipped": False,
            "filters_run": len(enabled),
            "replicas_filtered": total_rep,
            "raw_found": total_raw,
            "junk_filtered": total_junk,
            "stored": total_stored,
            "newly_added": total_new,
            "clothing_count": total_c,
            "footwear_count": total_fw,
            "fat_count": total_fat,
            "engine": engine,
            "blocked": blocked_all,
            "by_source": by_source,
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
