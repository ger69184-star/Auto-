"""
Мульти-площадочный координатор: Avito + Юла + Мешок сканируются ПАРАЛЛЕЛЬНО,
результаты объединяются, кросс-площадочные дубли схлопываются, у каждой площадки
своя статистика (сырых / мусор / годных / движок / предупреждения).

Режим «🔥 Весь жир» (mode="fat"): при пустом запросе берёт самые ликвидные и маржинальные
бренды/модели и прочёсывает все площадки, а в ответе возвращает топ жирных сделок.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait

from app import fetcher, guest_engine, query_intent, search_modes, settings
from app.config import (
    ARCHIVE_BRANDS_PER_SCAN,
    ARCHIVE_FOLK_PER_SCAN,
    ARCHIVE_FOLK_QUERIES,
    ARCHIVE_LUX_QUERIES,
    CASUAL_DRIP_QUERIES,
    FAT_DEFAULT_QUERIES,
    SOURCES,
    resolve_scan_sources,
)
from app.common import count_junk_reason, junk_reasons_reset, junk_reasons_snapshot
from app.matcher import normalize_title_for_clone

log = logging.getLogger("scanner")

SOURCE_TIMEOUT_SEC = 172.0
# v4.1: «бюджет» площадки — к этому моменту HTTP/браузер перестают брать новые страницы и отдают собранное
# (раньше по таймауту терялся ВЕСЬ результат площадки); жёсткий таймаут = бюджет + запас на разбор
SOURCE_BUDGET_SEC = 150.0


def _empty_result(src: str, warning: str = "", blocked: bool = False) -> dict:
    return {
        "source": src,
        "items": [],
        "raw_found": 0,
        "junk_filtered": 0,
        "clones_collapsed": 0,
        "clothing_count": 0,
        "footwear_count": 0,
        "engine": "—",
        "blocked": blocked,
        "warnings": [warning] if warning else [],
    }


_FAT_ROTATION = [0]
SCAN_MODES = ("normal", "fat", "archive")


def _archive_step() -> int:
    try:
        from app.avito import rotation_step

        return rotation_step()
    except Exception:  # noqa: BLE001
        return 0


def archive_pick(step: int | None = None) -> tuple[list[str], list[str]]:
    """
    v5.3 💎 Архив и Люкс: (бренды пула, «народные» запросы) для текущего скана. Каждый скан сдвигает ротацию —
    за ~6 сканов проходится весь пул из 21 бренда, «народные» запросы тоже идут по кругу.
    """
    st = _archive_step() if step is None else int(step)
    nb = max(1, min(ARCHIVE_BRANDS_PER_SCAN, len(ARCHIVE_LUX_QUERIES)))
    nf = max(0, min(ARCHIVE_FOLK_PER_SCAN, len(ARCHIVE_FOLK_QUERIES)))
    b0 = (st * nb) % len(ARCHIVE_LUX_QUERIES)
    brands = [ARCHIVE_LUX_QUERIES[(b0 + i) % len(ARCHIVE_LUX_QUERIES)] for i in range(nb)]
    folk: list[str] = []
    if nf and ARCHIVE_FOLK_QUERIES:
        f0 = (st * nf) % len(ARCHIVE_FOLK_QUERIES)
        folk = [ARCHIVE_FOLK_QUERIES[(f0 + i) % len(ARCHIVE_FOLK_QUERIES)] for i in range(nf)]
    return brands, folk


def archive_extra(mode: str) -> list[str] | None:
    """«Народные» запросы режима 💎 — принудительно, даже если в Настройках folk_queries выключены."""
    return archive_pick()[1] if mode == "archive" else None


def scan_kinds(params: dict, mode: str) -> list[str]:
    """v5.4: выбранные виды вещей (чипы «Что ищем») — только для обычного скана."""
    return query_intent.normalize_kinds(params.get("kinds")) if mode == "normal" else []


def intent_query(params: dict, mode: str) -> str:
    """Запрос, по которому сверяем модель/вид (у сохранённых фильтров — только поле «бренды», не имя фильтра)."""
    if mode != "normal":
        return ""
    return str(params.get("intent_query") if "intent_query" in params else (params.get("query") or "")).strip()


def effective_query(params: dict, mode: str) -> str:
    """
    Пустой запрос в режиме «🔥 Весь жир»: 4 главных хита + 2 casual-drip бренда по кругу
    (Barbour, Fred Perry, Lyle & Scott, Lacoste, Napapijri…) — за несколько сканов охватываем весь список.
    """
    q = (params.get("query") or "").strip()
    if mode == "archive":
        # v5.3: скан строго по пулу «💎 Архив и Люкс» (запрос из поля не используется)
        return ", ".join(archive_pick()[0])
    if mode == "fat" and not q:
        core = list(FAT_DEFAULT_QUERIES[:4])
        drip = [x for x in CASUAL_DRIP_QUERIES if x not in core]
        if not drip:
            return ", ".join(FAT_DEFAULT_QUERIES[:6])
        i = _FAT_ROTATION[0] % len(drip)
        picked = [drip[i], drip[(i + 1) % len(drip)]]
        return ", ".join(core + picked)
    kinds = scan_kinds(params, mode)
    if mode == "normal" and (q or kinds):
        # v5.4 🔎: опечатки исправлены («rebook instant pump» → «Reebok instapump»), к брендам дописаны виды
        # («Stone Island» + 🧥 → «Stone Island куртка, … пуховик, … ветровка»), пусто + вид → ротация вида
        try:
            return query_intent.expand_query(q, kinds, _archive_step()) or q
        except Exception:  # noqa: BLE001
            log.exception("v5.4: разбор запроса не удался — ищем как есть")
            return q
    return q


def _run_source(src: str, params: dict, mode: str, on_progress: Callable[[int, int, str], None] | None) -> dict:
    query = effective_query(params, mode)
    item_type = query_intent.kinds_item_type(scan_kinds(params, mode), params.get("item_type") or "both")
    exclude = params.get("exclude_keywords") or ""
    pages = int(params.get("pages") or settings.load_settings().get("max_pages", 2) or 2)
    if mode == "fat":
        pages = 1
    min_p = params.get("min_price")
    max_p = params.get("max_price")
    extra = archive_extra(mode)
    sm_key = search_modes.normalize(params.get("search_mode"))
    # 💎: кириллические дубли брендов съели бы места пула и «народных» запросов
    cyr_avito = False if mode == "archive" else params.get("expand_cyrillic")

    if src == "avito":
        from app.avito import scan_avito_pipeline

        return scan_avito_pipeline(
            query=query,
            include_keywords=params.get("include_keywords") or "",
            exclude_keywords=exclude,
            item_type=item_type,
            region=params.get("region") or "all",
            pages=pages,
            sort_avito=params.get("sort_avito") or "date",
            min_price=min_p,
            max_price=max_p,
            only_delivery=bool(params.get("only_delivery", False)),
            expand_cyrillic=cyr_avito,
            on_progress=on_progress,
            forced_extra=extra,
            search_mode=sm_key,
        )

    from app.avito import _plan_queries

    queries = _plan_queries(
        query, item_type=item_type, include_keywords=params.get("include_keywords") or "",
        expand_cyrillic=mode != "archive", forced_extra=extra,
    )  # v5.1: на Юле и Мешке частники чаще пишут бренд кириллицей («стон айленд») — ищем оба написания
    if src == "youla":
        from app.youla import scan_youla

        return scan_youla(
            queries,
            item_type=item_type,
            region=params.get("region") or "all",
            pages=pages,
            min_price=min_p,
            max_price=max_p,
            exclude_keywords=exclude,
            raw_query=query,
            on_progress=on_progress,
        )
    if src == "meshok":
        from app.meshok import scan_meshok

        return scan_meshok(
            queries,
            item_type=item_type,
            pages=pages,
            min_price=min_p,
            max_price=max_p,
            exclude_keywords=exclude,
            condition=params.get("condition") or "any",
            raw_query=query,
            on_progress=on_progress,
        )
    return _empty_result(src, f"Неизвестная площадка: {src}")


def _collapse_cross_posts(items: list[dict]) -> tuple[list[dict], int]:
    """Одна и та же вещь, выложенная на Avito и Юле одновременно, — оставляем самый дешёвый вариант."""
    best: dict[tuple, dict] = {}
    order: list[tuple] = []
    collapsed = 0
    for it in items:
        norm = normalize_title_for_clone(it.get("title") or "")
        if len(norm) >= 12 and it.get("price") and it.get("brand"):
            key = (norm, int(it["price"]) // 100)
        else:
            key = ("__uniq__", it.get("source"), it.get("external_id") or it.get("url"))
        if key in best:
            collapsed += 1
            cur = best[key]
            if (it.get("price") or 10**9) < (cur.get("price") or 10**9):
                best[key] = it
            continue
        best[key] = it
        order.append(key)
    return [best[k] for k in order], collapsed


def scan_marketplaces(
    params: dict,
    sources: list[str] | str | None = None,
    mode: str = "normal",
    on_progress: Callable[[int, int, str], None] | None = None,
) -> dict:
    """
    Запускает выбранные площадки параллельно и объединяет результат.
    Возвращает общий словарь + by_source со статистикой каждой площадки.
    """
    cfg = settings.load_settings()
    srcs = resolve_scan_sources(sources, cfg.get("sources_enabled"))
    mode = mode if mode in SCAN_MODES else "normal"
    # v5.7 🔀 режим поиска v2 / v3 / v5: v2 — только Avito; дальше режим передаётся площадкам в params
    sm_key = search_modes.resolve(params.get("search_mode"), cfg)
    srcs, sm_note = search_modes.restrict_sources(sm_key, srcs)
    params = {**params, "search_mode": sm_key}
    if mode == "archive" or (not (params.get("query") or "").strip()
                             and not (params.get("include_keywords") or "").strip()):
        try:
            from app.avito import advance_rotation

            advance_rotation()  # v4.5: следующий набор запросов «по умолчанию»
        except Exception:  # noqa: BLE001
            pass

    progress: dict[str, float] = {s: 0.0 for s in srcs}
    labels: dict[str, str] = {}
    lock = threading.Lock()

    def _make_cb(src: str):
        def _cb(step: int, total: int, label: str) -> None:
            with lock:
                progress[src] = (step / total) if total else 0.0
                labels[src] = label
                if on_progress:
                    done = sum(progress.values())
                    lbl = " · ".join(f"{SOURCES[s]['label']}: {labels[s]}" for s in srcs if s in labels)
                    try:
                        on_progress(max(1, int(done * 100)), 100 * len(srcs), lbl[:220])
                    except Exception:
                        pass
        return _cb

    results: dict[str, dict] = {}
    started = time.time()
    # v5.10 ⏱ длительность охоты из Настроек: «Долгая» даёт площадкам вдвое больше времени на страницы
    from app import hunt_time

    _cfg = settings.load_settings()
    pool = ThreadPoolExecutor(max_workers=max(1, len(srcs)), thread_name_prefix="scan")
    fetcher.set_scan_deadline(started + hunt_time.source_budget(_cfg))
    junk_reasons_reset()
    try:
        futs = {pool.submit(_run_source, s, params, mode, _make_cb(s)): s for s in srcs}
        done, not_done = wait(list(futs.keys()), timeout=hunt_time.source_timeout(_cfg))
        for fut in done:
            src = futs[fut]
            try:
                results[src] = fut.result()
            except Exception as e:  # noqa: BLE001
                log.info("Площадка %s упала: %s", src, e)
                results[src] = _empty_result(src, f"{SOURCES[src]['label']}: ошибка ({str(e)[:120]})", blocked=True)
        for fut in not_done:
            src = futs[fut]
            results[src] = _empty_result(src, f"{SOURCES[src]['label']}: превышено время ожидания", blocked=True)
    finally:
        fetcher.clear_scan_deadline()
        pool.shutdown(wait=False, cancel_futures=True)

    all_items: list[dict] = []
    warnings: list[str] = []
    by_source: dict[str, dict] = {}
    engines: list[str] = []
    raw_total = 0
    junk_total = 0
    for src in srcs:
        r = results.get(src) or _empty_result(src)
        for it in r.get("items") or []:
            it.setdefault("source", src)
        all_items.extend(r.get("items") or [])
        raw_total += int(r.get("raw_found") or 0)
        junk_total += int(r.get("junk_filtered") or 0)
        engines.append(f"{src}:{r.get('engine') or '—'}")
        for w in r.get("warnings") or []:
            msg = w if w.startswith(SOURCES[src]["label"]) else f"{SOURCES[src]['label']}: {w}"
            if msg not in warnings:
                warnings.append(msg)
        by_source[src] = {
            "label": SOURCES[src]["label"],
            "raw_found": int(r.get("raw_found") or 0),
            "junk_filtered": int(r.get("junk_filtered") or 0),
            "found": len(r.get("items") or []),
            "clones_collapsed": int(r.get("clones_collapsed") or 0),
            "engine": r.get("engine") or "—",
            "blocked": bool(r.get("blocked")),
            "junk_reasons": junk_reasons_snapshot(src),
            "fetch": r.get("fetch") or {},
        }

    merged, cross = _collapse_cross_posts(all_items)
    junk_total += cross
    # v5.4 🔎: только то, что ищут — модель из запроса («Bape shark x minion»), вид вещи из запроса или чипов
    kinds = scan_kinds(params, mode)
    iq = intent_query(params, mode)
    intent_dropped = 0
    model_full = 0
    if kinds or iq:
        try:
            merged, dropped = query_intent.apply(merged, iq, kinds)
        except Exception:  # noqa: BLE001
            log.exception("v5.4: проверка модели/вида не удалась — показываем всё")
            dropped = []
        intent_dropped = len(dropped)
        junk_total += intent_dropped
        for it, why in dropped:
            count_junk_reason(it.get("source") or "avito", "🔎 " + why)
        for src_ in srcs:
            by_source[src_]["junk_reasons"] = junk_reasons_snapshot(src_)
            by_source[src_]["found"] = sum(1 for x in merged if (x.get("source") or "") == src_)
        model_full = sum(1 for x in merged if x.get("model_match") == "full")
        if dropped and not merged:
            warnings.append(f"🔎 Точных совпадений нет: отсеяно {intent_dropped} объявл. других моделей / вещей. "
                            "Попробуйте короче — бренд и главное слово модели")
    relaxed = any(it.get("relaxed_match") for it in merged)
    if relaxed:
        warnings.append("По запросу не нашлось вещей выбранного типа — показаны ближайшие совпадения (без мусора и реплик)")

    query_used = effective_query(params, mode)
    if mode == "archive":
        query_used = ", ".join([query_used] + (archive_extra(mode) or []))
    if mode == "fat" and not (params.get("query") or "").strip():
        _FAT_ROTATION[0] += 2  # следующий «Весь жир» возьмёт следующую пару casual-брендов
    return {
        "items": merged,
        "raw_found": raw_total,
        "junk_filtered": junk_total,
        "cross_posts_collapsed": cross,
        "clothing_count": sum(1 for x in merged if x.get("category") == "clothing"),
        "footwear_count": sum(1 for x in merged if x.get("category") == "footwear"),
        "engine": " · ".join(engines),
        "blocked": bool(srcs) and all(by_source[s]["blocked"] for s in srcs),
        "warnings": warnings,
        "by_source": by_source,
        "sources": srcs,
        "relaxed": relaxed,
        "mode": mode,
        "search_mode": sm_key,
        "search_mode_note": sm_note,
        "query_used": query_used,
        "kinds": kinds,
        "intent_dropped": intent_dropped,
        "model_full": model_full,
        "elapsed_sec": round(time.time() - started, 1),
        "fetch_metrics": guest_engine.merge_metrics([by_source[s].get("fetch") or {} for s in srcs]),
    }


def filter_to_params(f: dict) -> dict:
    """Сохранённый фильтр -> параметры мульти-скана."""
    return {
        "query": f.get("brands") or f.get("name") or "",
        "intent_query": f.get("brands") or "",  # v5.4: имя фильтра — не модель, сверяем только по брендам
        "kinds": f.get("kinds") or "",
        "include_keywords": f.get("include_keywords") or "",
        "exclude_keywords": f.get("exclude_keywords") or "",
        "item_type": f.get("item_type") or "both",
        "region": f.get("region") or "all",
        "pages": settings.load_settings().get("max_pages", 2),
        "min_price": f.get("min_price"),
        "max_price": f.get("max_price"),
        "only_delivery": bool(f.get("only_delivery")),
        "condition": f.get("condition") or "any",
        "sort_avito": "date",
    }
