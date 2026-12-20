"""
Координатор ручного и фонового сканирования Avito + Юла + Мешок с жёсткой защитой от зависаний,
живым прогрессом, статистикой по площадкам, режимом «🔥 Весь жир» и журналом сканов в SQLite.
"""
import asyncio
import logging
import re
import time
from datetime import datetime, timezone

from app import blacklist, credibility, db, fetcher, guest_engine, hunt_time, hunter, peak_time, settings, telegram, vision, vision_ai, vision_local
from app.common import count_unreliable, count_junk_reason, deep_reseller_reason, stage1_reset, stage1_snapshot, unreliable_snapshot
from app.avito import reset_all_engines
from app.config import HIGH_FAKE_RISK_BRANDS, SOURCES, resolve_scan_sources
from app.matcher import score_against_filter
from app.scanner import filter_to_params, scan_marketplaces

log = logging.getLogger("scheduler")

SCAN_TIMEOUT_SEC = 215.0
STUCK_AFTER_SEC = 270.0  # скан (до 215 с, v5.1 с «⛏ дожимом») + проверка фото и сохранение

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
    "last_pipeline": {},
    # v4.0: снайпер
    "sniper_last_at": None,
    "sniper_last_new": 0,
    "sniper_runs": 0,
    "sniper_last_error": "",
    "sniper_next_sec": 0,
    "sniper_night": False,
    "sniper_phase": "",
    "sniper_phase_label": "",
    "blind_last_at": None,
    "blind_last_found": 0,
    "blind_last_error": "",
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
        # v5.10: у каждого прогона свой лимит (долгая охота / слепая охота с ИИ на процессоре). Раньше общий
        # лимит 270 с снимал блокировку посреди слепой охоты (до 7 мин), и параллельно стартовал второй скан.
        limit = float(STATE.get("stuck_after") or STUCK_AFTER_SEC)
        if time.time() - float(STATE["started_ts"]) > limit:
            log.warning("Предыдущий скан превысил лимит времени — сбрасываем блокировку.")
            STATE["running"] = False
            reset_all_engines(clear_cookies=False)
            return False
    return bool(STATE["running"])


_RUN_ID = [0]


def _begin_run(stuck_after: float | None = None) -> int:
    """
    v5.4.1: занять сканер. Возвращает номер прогона — снять флаг может только ЭТОТ прогон. Раньше скан,
    сброшенный как «зависший», доработав, снимал флаг running (и дедлайн) у уже идущего нового скана.
    v5.10: stuck_after — через сколько секунд этот прогон считать зависшим (по умолчанию — по длительности охоты).
    """
    _RUN_ID[0] += 1
    STATE["running"] = True
    STATE["started_ts"] = time.time()
    if stuck_after is None:
        try:
            stuck_after = hunt_time.stuck_after(settings.load_settings())
        except Exception:  # noqa: BLE001
            stuck_after = STUCK_AFTER_SEC
    STATE["stuck_after"] = float(stuck_after)
    return _RUN_ID[0]


def _end_run(token: int) -> bool:
    if token != _RUN_ID[0]:
        return False
    STATE["running"] = False
    return True


def force_reset(clear_cookies: bool = False) -> dict:
    """Ручной сброс состояния сканера и перезапуск сетевых/браузерных сессий."""
    STATE["running"] = False
    STATE["progress_pct"] = 0
    STATE["progress_label"] = "Сессия обновлена"
    res = reset_all_engines(clear_cookies=clear_cookies)
    return {"ok": True, **res}


DEEP_FETCH_BUDGET_SEC = 35.0


def reuse_stored_pages(items: list[dict]) -> int:
    """
    v4.3: лоты, которые уже догружали раньше, берут из базы полное описание, все фото, продавца и осмотр фото —
    ДО предварительной оценки. Раньше повторный скан оценивал их по короткому сниппету выдачи (терялся траст
    продавца, «чек есть» из описания), и лот мог ошибочно уйти в «реплики».
    """
    cands = items
    try:
        stored_rows = db.deep_fetched_rows(cands)
    except Exception:  # noqa: BLE001
        stored_rows = {}
    reused = 0
    for c in cands:
        row = stored_rows.get(((c.get("source") or "avito"), str(c.get("external_id") or "")))
        if not row:
            continue
        # v4.3: уже догружали раньше — берём сохранённое полное описание, все фото, продавца и осмотр фото,
        # иначе лот оценивался по короткому сниппету выдачи (терялся траст продавца, мог уйти в «реплики»)
        for k in ("description", "params"):
            if len(str(row.get(k) or "")) > len(str(c.get(k) or "")):
                c[k] = row[k]
        if len(row.get("images") or []) > len(c.get("images") or []):
            c["images"] = row["images"]
        for k, v in row.items():
            if k in ("description", "params", "images", "listing_id", "vision", "image_url"):
                continue
            if v not in (None, "", -1) and c.get(k) in (None, "", -1):
                c[k] = v
        if row.get("vision"):
            c["vision"] = row["vision"]
        c["deep_fetched"] = 1
        c["deep_reused"] = 1
        reused += 1
    return reused


def _deep_fetch_candidates(cands: list[dict], cfg: dict) -> int:
    """
    v4.0, вторая ступень парсинга: из выдачи открываем страницы ТОЛЬКО у кандидатов (прошли текстовые фильтры
    и условия, лучшая прибыль), добираем полное описание, все фото, продавца (возраст, отзывы, ID) и его профиль.
    Ограничено deep_fetch_limit карточками и ~35 с на скан. Возвращает число догруженных.
    """
    limit = int(cfg.get("deep_fetch_limit", 8) or 0)
    if not cfg.get("deep_fetch", True) or limit <= 0 or not cands:
        return 0
    from concurrent.futures import ThreadPoolExecutor, wait

    from app.importer import fetch_item_any

    reused = sum(1 for c in cands if c.get("deep_reused"))
    todo = [c for c in cands if not c.get("deep_fetched") and str(c.get("url") or "").startswith("http")]
    if hunter.hcfg(cfg).get("hunter_enabled", True):
        # v5.0 🎯 Smart Hunter, этап 3: ⚡-кандидаты первыми, дальше Enrichment_Score =
        # прибыль × ликвидность + бонус незнающего продавца + гео − риск «новое за копейки»
        todo = hunter.enrichment_order(todo, cfg)
    else:
        todo.sort(key=lambda x: (0 if x.get("vision_pending") else 1, -(x.get("est_profit") or -10**6), -(x.get("score") or 0)))
    todo = todo[:limit]
    if not todo:
        return reused

    def _one(orig: dict) -> dict | None:
        # v4.3: работаем с копией — по таймауту поток может продолжать работу, а лот уже пишется в базу
        it = dict(orig)
        full = fetch_item_any(it["url"])
        if not full:
            return None
        for k in ("description", "params"):
            if len(full.get(k) or "") > len(it.get(k) or ""):
                it[k] = full[k]
        if len(full.get("images") or []) > len(it.get("images") or []):
            it["images"] = full["images"]
            it["image_url"] = full.get("image_url") or it.get("image_url")
        if full.get("photo_count"):
            it["photo_count"] = int(full["photo_count"])  # v5.2: точное число фото со страницы
        for k in ("seller", "seller_rating", "seller_since", "seller_reviews", "seller_type", "seller_id", "seller_url",
                  "seller_active_ads", "seller_new_ads", "seller_household", "location", "size"):
            if full.get(k) not in (None, "", -1) and it.get(k) in (None, "", -1):
                it[k] = full[k]
        if full.get("has_delivery"):
            it["has_delivery"] = True
        if full.get("condition_grade") and not it.get("condition_grade"):
            it["condition_grade"] = full["condition_grade"]
        # профиль продавца — только для брендовых вещей и только Avito (там есть счётчики/список объявлений)
        if it.get("seller_url") and it.get("brand") and (it.get("source") or "avito") == "avito":
            try:
                from app.avito import fetch_avito_seller_profile

                prof = fetch_avito_seller_profile(it["seller_url"])
                titles = prof.pop("profile_titles", None) or []
                if titles:
                    # v5.0, этап 4: сколько в профиле того же бренда / вида вещи / брендовых вообще
                    prof.update(hunter.profile_stats(titles, it.get("brand") or "", it.get("title") or ""))
                for k, v in prof.items():
                    if v not in (None, "", -1) and it.get(k) in (None, "", -1):
                        it[k] = v
            except Exception as e:  # noqa: BLE001
                log.debug("профиль продавца: %s", e)
        it["deep_fetched"] = 1
        return it

    ok = reused
    pool = ThreadPoolExecutor(max_workers=guest_engine.parallel_limit(), thread_name_prefix="deep")  # v4.2: ≤ 2 потока на площадку
    try:
        futs = {pool.submit(_one, it): it for it in todo}
        done, _ = wait(list(futs), timeout=hunt_time.deep_fetch_budget(cfg))  # v5.10 ⏱: «Долгая» — вдвое дольше
        for fu in done:
            try:
                res = fu.result()
            except Exception as e:  # noqa: BLE001
                log.debug("deep fetch: %s", e)
                continue
            if res:
                futs[fu].update(res)
                ok += 1
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return ok


VISION_BUDGET_SEC = 18.0


def _inspect_candidates(cands: list[dict], cfg: dict) -> int:
    """Локальный осмотр фото: только догруженные кандидаты (у них все фото), лучшие по прибыли, в пределах бюджета."""
    todo = [c for c in cands if c.get("deep_fetched") and len(c.get("images") or []) >= 1
            and not ((c.get("vision") or {}).get("local") or {}).get("photos")]
    if not todo:
        return 0
    todo.sort(key=lambda x: (0 if x.get("vision_pending") else 1, 0 if x.get("brand") in HIGH_FAKE_RISK_BRANDS else 1,
                             -(x.get("est_profit") or 0)))
    budget = min(hunt_time.vision_local_budget(cfg), max(0.0, fetcher.time_left() - 20))
    if budget < 4:
        return 0
    try:
        known = db.known_photo_hashes()
    except Exception:  # noqa: BLE001
        known = []
    limit = max(1, int(cfg.get("deep_fetch_limit", 8) or 8))
    return vision_local.batch_inspect(todo, limit_items=limit, photos=5, budget_sec=budget, known_hashes=known)


def store_items_for_filter(
    items: list[dict], f: dict | None = None, deep_limit: int | None = None
) -> tuple[int, int, int, int, int, dict, int]:
    """
    Оценивает и сохраняет объявления в БД.
    Возвращает (stored, newly_inserted, clothing, footwear, fat_count, stored_by_source, replicas_dropped).
    v3.6: 🤖 ИИ-антиреплика отсеивает «явные реплики» ещё до записи в базу (настройка replica_ai_drop).
    v4.0: антифейк-конвейер — ступень 1 (текст, уже в enrich_and_filter) → ступень 3 (фото: каталог / дубли
    снимка у разных продавцов) → двухступенчатый парсинг (догрузка только кандидатов, траст продавца) →
    повторная оценка → запись → Telegram. Подробности последнего прогона — в LAST_PIPELINE.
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
    pipe = {"banned": 0, "photo_dupes": 0, "deep_fetched": 0, "candidates": 0, "trust_red": 0, "resellers": 0,
            "notified": 0, "vision_checked": 0, "vision_ai_queued": 0, "unreliable": 0, "few_photos": 0,
            "price_drops": 0, "drop_notified": 0, "blind_found": 0}
    drop_pct = cfg.get("price_drop_pct", db.DEFAULT_DROP_PCT)
    drop_ids: list[int] = []
    cred_on = bool(cfg.get("cred_enabled", True))
    stored_rows: list[dict] = []

    # ЧС продавцов (на случай лотов, пришедших не через enrich_and_filter — импорт, снайпер)
    before = len(items)
    items = [it for it in items if not blacklist.is_blocked(it)]
    pipe["banned"] = before - len(items)

    # Ступень 3: фото — каталожный фон (рамка 10 px) + pHash; хайп-бренды в приоритете
    if cfg.get("photo_check_scan", True):
        try:
            vision.check_items_inplace(items, limit=int(cfg.get("photo_check_limit", 24) or 0), max_workers=10,
                                       priority_brands=HIGH_FAKE_RISK_BRANDS)
        except Exception as e:  # noqa: BLE001
            log.info("Проверка фото пропущена: %s", e)
        if drop_replicas:
            items, pipe["photo_dupes"] = vision.collapse_photo_dupes(items)

    try:
        reuse_stored_pages(items)
    except Exception as e:  # noqa: BLE001
        log.info("Повторное использование догруженных лотов пропущено: %s", e)

    # v5.0 🎯 Smart Hunter, этап 5: нижняя граница рынка по базе → ⚡ Мгновенный выкуп (до оценки — влияет на балл
    # и ставит ⚡-кандидатов первыми в очередь догрузки, где проверяется продавец)
    try:
        db.attach_market_floors(items, cfg)
    except Exception as e:  # noqa: BLE001
        log.info("Нижняя граница рынка пропущена: %s", e)

    # Предварительная оценка по выдаче → кандидаты на догрузку страницы
    passed_items: list[tuple[dict, int, list]] = []
    vision_rescue = bool(cfg.get("vision_local", True)) and bool(cfg.get("deep_fetch", True))
    rescue_left = [max(0, int(cfg.get("deep_fetch_limit", 8) or 0) // 2)]
    for raw in items:
        score, reasons, passed = score_against_filter(raw, f, commission_pct=comm, cfg=cfg)
        if not passed:
            continue
        if drop_replicas and raw.get("ai_verdict") == "replica":
            # v4.3: «реплика» только по цене — даём шанс фото: догрузка и осмотр, потом окончательное решение
            if not (raw.get("ai_price_only") and vision_rescue and rescue_left[0] > 0 and not raw.get("deep_fetched")):
                replicas += 1
                continue
            rescue_left[0] -= 1
            raw["vision_pending"] = 1
        raw["score"] = score
        passed_items.append((raw, score, reasons))
    pipe["candidates"] = len(passed_items)

    try:
        dcfg = cfg if deep_limit is None else {**cfg, "deep_fetch_limit": deep_limit}
        pipe["deep_fetched"] = _deep_fetch_candidates([r for r, _, _ in passed_items], dcfg)
    except Exception as e:  # noqa: BLE001
        log.info("Догрузка кандидатов пропущена: %s", e)

    # v4.3: 👁️ осмотр ВСЕХ фото у догруженных кандидатов (бирки крупно, живые фото, каталог, чужие снимки)
    if cfg.get("vision_local", True):
        try:
            pipe["vision_checked"] = _inspect_candidates([r for r, _, _ in passed_items], cfg)
        except Exception as e:  # noqa: BLE001
            log.info("Осмотр фото пропущен: %s", e)

    new_ids: list[int] = []
    for raw, score, reasons in passed_items:
        if raw.get("vision_pending") and not (raw.get("deep_fetched") and raw.get("vision_local")):
            replicas += 1  # фото так и не осмотрели — остаётся «реплика по цене»
            continue
        if raw.get("deep_fetched"):
            # после догрузки (описание, продавец, профиль) — пересчитываем оценку и вердикт ИИ
            if blacklist.is_blocked(raw):
                pipe["banned"] += 1
                continue
            if cfg.get("hide_resellers", True):
                rr = deep_reseller_reason(raw)
                if rr:
                    pipe["resellers"] += 1
                    count_junk_reason(raw.get("source") or "", "перекуп/магазин: " + rr)
                    continue
            score, reasons, passed = score_against_filter(raw, f, commission_pct=comm, cfg=cfg)
            if not passed:
                continue
            if drop_replicas and raw.get("ai_verdict") == "replica":
                replicas += 1
                continue
        if cred_on:
            # v5.2 🧾 после догрузки и осмотра фото: точное число фото (< 2 — не берём), дубли одного снимка,
            # приманка ценой, предоплата на карту, противоречия заголовка/параметров/описания/фото
            cr = credibility.check(raw, cfg)
            if cr["reject"]:
                pipe["unreliable"] += 1
                if any(i["code"] == "few_photos" and i["sev"] == "hard" for i in cr["issues"]):
                    pipe["few_photos"] += 1
                count_junk_reason(raw.get("source") or "", credibility.short(cr))
                count_unreliable(cr)
                continue
        if raw.get("blind_find"):
            # v5.3 👁 Слепая охота: вещь без бренда, которую vision-модель признала архивом / люксом / редким стритвиром
            bf = raw["blind_find"]
            guess = (bf.get("guess") or "дизайнерская вещь")[:80]
            raw["hunter"] = {**(raw.get("hunter") or {}), "blind": guess}
            score = min(100, score + 10)
            reasons = [f"👁 Находка ИИ: {guess}"] + [r for r in reasons if not str(r).startswith(("👁 Находка ИИ", "🌐"))]
            web = bf.get("web") if isinstance(bf.get("web"), dict) else None
            if web and web.get("label"):
                # v5.6 🌐 ИИ-охотник проверил находку в интернете и по базе: вердикт и цена перепродажи
                raw["hunter"]["blind_web"] = str(web["label"])[:90]
                reasons.insert(1, f"🌐 ИИ-охотник: {str(web['label'])[:90]}")
                if web.get("verdict") == "брать":
                    score = min(100, score + 5)
            pipe["blind_found"] += 1
        raw["score"] = score
        raw["reasons"] = reasons
        raw["filter_id"] = fid
        raw["drop_threshold_pct"] = drop_pct
        lid, is_new = db.upsert_listing(raw)
        stored += 1
        if raw.get("price_drop_event"):
            # v5.3 📉 цена упала на ≥ порог: прибыль/ROI уже пересчитаны по новой цене, лот поднимается наверх ленты
            drop_ids.append(lid)
            pipe["price_drops"] += 1
        if raw.get("trust_level") == "red":
            pipe["trust_red"] += 1  # v5.1: раньше счётчик объявлялся, но никогда не увеличивался
        stored_rows.append({**raw, "id": lid})
        src = raw.get("source") or "avito"
        by_src[src] = by_src.get(src, 0) + 1
        if is_new:
            newly_inserted += 1
            new_ids.append(lid)
        if raw.get("category") == "clothing":
            c_cnt += 1
        elif raw.get("category") == "footwear":
            fw_cnt += 1
        if int(raw.get("fat_score") or 0) >= 50:
            fat_cnt += 1

    if fid is not None:
        db.update_filter_run(fid, stored)

    try:
        db.refresh_photo_dupes()
    except Exception as e:  # noqa: BLE001
        log.info("Поиск дублей фото пропущен: %s", e)

    # v4.3: 👁️ ИИ-зрение — топ-кандидатов проверяет vision-модель в фоне (скан не ждёт)
    if vision_ai.configured(cfg) and int(cfg.get("vision_ai_auto") or 0) > 0:
        try:
            pipe["vision_ai_queued"] = vision_ai.enqueue(vision_ai.auto_candidates(stored_rows, int(cfg["vision_ai_auto"])))
        except Exception as e:  # noqa: BLE001
            log.info("ИИ-зрение: %s", e)

    # v5.0 🎯 Smart Hunter: статистика триггеров + ⚡ с доверием ≥ порога → ИИ-осмотр фото и сразу Telegram
    hc = hunter.hcfg(cfg)
    instant_ids: list[int] = []
    for r in stored_rows:
        h = r.get("hunter") or {}
        for key, stat in (("gem", "gems"), ("household", "household"), ("instant", "instant"), ("arbitrage", "arbitrage"),
                          ("geo", "geo"), ("uninformed", "uninformed"), ("sliv", "sliv"), ("reseller_desc", "reseller_desc"),
                          ("reseller_profile", "reseller_profile"), ("risk", "risk")):
            if h.get(key):
                hunter.count(stat)
        if h.get("instant") and (r.get("trust_score") or 0) >= int(hc.get("hunter_instant_trust", 65)) \
                and r.get("ai_verdict") != "replica" and r.get("legit") != "red" and not h.get("reseller_profile"):
            instant_ids.append(int(r["id"]))
    if instant_ids and hc.get("hunter_enabled", True):
        if hc.get("hunter_instant_vision", True) and vision_ai.configured(cfg):
            try:
                n = vision_ai.enqueue(instant_ids)
                hunter.count("instant_vision", n)
                pipe["vision_ai_queued"] += n
            except Exception as e:  # noqa: BLE001
                log.info("ИИ-зрение ⚡: %s", e)
        if cfg.get("tg_enabled") and hc.get("hunter_instant_tg", True):
            try:
                n = telegram.notify_instant(instant_ids, cfg)
                hunter.count("instant_tg", n)
                pipe["notified"] += n
            except Exception as e:  # noqa: BLE001
                log.info("Telegram ⚡: %s", e)

    if drop_ids and cfg.get("tg_enabled") and cfg.get("price_drop_tg", True):
        # v5.3 📉 алерт о снижении — даже если лот раньше был выше коридора цены / порога прибыли
        try:
            n = telegram.notify_price_drop(drop_ids, cfg)
            pipe["drop_notified"] += n
            pipe["notified"] += n
        except Exception as e:  # noqa: BLE001
            log.info("Telegram 📉: %s", e)

    if new_ids and cfg.get("tg_enabled"):
        try:
            pipe["notified"] += telegram.notify_new(new_ids, cfg)
        except Exception as e:  # noqa: BLE001
            log.info("Telegram: %s", e)

    for k, v in pipe.items():  # копим за весь скан (несколько фильтров), сброс — pipeline_reset()
        LAST_PIPELINE[k] = int(LAST_PIPELINE.get(k) or 0) + int(v or 0)
    return stored, newly_inserted, c_cnt, fw_cnt, fat_cnt, by_src, replicas


LAST_PIPELINE: dict = {}


def unreliable_total() -> int:
    return int(sum(unreliable_snapshot().values()))


def pipeline_reset() -> None:
    LAST_PIPELINE.clear()
    stage1_reset()
    hunter.stats_reset()


def pipeline_report(replicas: int) -> dict:
    """Сводка антифейк-конвейера за последний скан (для отчёта в UI)."""
    s1 = stage1_snapshot()
    return {
        "stage1": s1["total"],
        "stage1_rules": s1["rules"],
        "stage1_examples": s1["examples"],
        "stage2_ai": replicas,
        "stage3_photo_dupes": int(LAST_PIPELINE.get("photo_dupes") or 0),
        "banned": int(LAST_PIPELINE.get("banned") or 0),
        "candidates": int(LAST_PIPELINE.get("candidates") or 0),
        "deep_fetched": int(LAST_PIPELINE.get("deep_fetched") or 0),
        "resellers": int(LAST_PIPELINE.get("resellers") or 0),
        "trust_red": int(LAST_PIPELINE.get("trust_red") or 0),
        "notified": int(LAST_PIPELINE.get("notified") or 0),
        "vision_checked": int(LAST_PIPELINE.get("vision_checked") or 0),
        "vision_ai_queued": int(LAST_PIPELINE.get("vision_ai_queued") or 0),
        # v5.3: 📉 подешевевшие на ≥ порог (и сколько из них ушло в Telegram), 👁 находки «Слепой охоты»
        "price_drops": int(LAST_PIPELINE.get("price_drops") or 0),
        "drop_notified": int(LAST_PIPELINE.get("drop_notified") or 0),
        "blind_found": int(LAST_PIPELINE.get("blind_found") or 0),
        # v5.2: 🧾 недостоверные (по выдаче + после догрузки), из них «меньше N фото», разбивка по причинам
        "unreliable": unreliable_total(),
        "few_photos": int(unreliable_snapshot().get("few_photos", 0)),
        "unreliable_by": unreliable_snapshot(),
        "unreliable_labels": credibility.SHORT,
        # v5.0: 🎯 Smart Hunter — сработавшие триггеры (Hidden Gems, Бытовой профиль, Мгновенный выкуп …)
        "hunter": hunter.stats_snapshot(),
        "hunter_labels": hunter.TRIGGER_LABELS,
    }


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


def _mode_tag(res: dict) -> str:
    """v5.7: метка режима поиска в журнале сканов — «[v2] », «[v3] »; у режима по умолчанию (v5) метки нет."""
    sm = str(res.get("search_mode") or "v5")
    return "" if sm == "v5" else f"[{sm}] "


async def run_manual_scan(params: dict) -> dict:
    if _check_stuck_running():
        return {"skipped": True, "message": "Сканирование уже выполняется, подождите пару секунд."}

    mode = params.get("mode") or "normal"
    cfg = settings.load_settings()
    sources = resolve_scan_sources(params.get("sources"), cfg.get("sources_enabled"))
    run_token = _begin_run()
    pipeline_reset()
    names = ", ".join(SOURCES[s]["label"] for s in sources)
    title = {"fat": "🔥 Весь жир", "archive": "💎 Архив и Люкс"}.get(mode, "Скан")
    _set_progress(0, 1, f"{title}: подготовка запросов ({names})…")
    try:
        res = await asyncio.wait_for(
            asyncio.to_thread(scan_marketplaces, params, sources, mode, _set_progress),
            timeout=hunt_time.scan_timeout(cfg),
        )

        STATE["progress_label"] = "Оценка состояния, подделок, маржи и сохранение в базу…"
        virtual_filter = {
            "id": None,
            # 💎 Архив и Люкс: бренд по пулу и «народные» запросы без бренда не штрафуются за «не тот бренд»
            "brands": params.get("query", "") if mode not in ("fat", "archive") else "",
            "exclude_keywords": params.get("exclude_keywords", ""),
            "item_type": params.get("item_type", "both"),
            "kinds": ",".join(res.get("kinds") or []),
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
            "last_pipeline": pipeline_report(replicas),
            "last_fetch": res.get("fetch_metrics") or {},
        })

        await asyncio.to_thread(
            db.add_scan_log,
            {
                "mode": "fat" if mode == "fat" else "manual",
                "query_label": _mode_tag(res) + (res.get("query_used") or params.get("query") or "Авто-подборка топ-брендов"),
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
                "hunter_stats": hunter.stats_text(),  # v5.0: 🎯 сработавшие триггеры Smart Hunter
            },
        )

        return {
            "skipped": False,
            "mode": mode,
            "search_mode": res.get("search_mode") or "v5",
            "query_used": res.get("query_used") or "",
            "kinds": res.get("kinds") or [],
            "intent_dropped": int(res.get("intent_dropped") or 0),
            "model_full": int(res.get("model_full") or 0),
            "raw_found": res["raw_found"],
            "junk_filtered": total_junk,
            "stored": stored,
            "newly_added": newly_added,
            "clothing_count": c_cnt,
            "footwear_count": fw_cnt,
            "fat_count": fat_cnt,
            "top_fat": top_fat,
            "replicas_filtered": replicas,
            "pipeline": STATE["last_pipeline"],
            "relaxed": bool(res.get("relaxed")),
            "engine": res["engine"],
            "blocked": res["blocked"],
            "warnings": res["warnings"],
            "by_source": by_source,
            "sources": res.get("sources") or sources,
            "scanned_at": STATE["last_scan_at"],
            "elapsed_sec": round(time.time() - STATE["started_ts"], 1),
            "fetch_metrics": res.get("fetch_metrics") or {},
            "guest": guest_engine.status(),
        }
    except asyncio.TimeoutError:  # noqa: UP041 — на Python 3.10 это другой класс
        reset_all_engines(clear_cookies=False)
        return _timeout_result(mode)
    except Exception as e:  # noqa: BLE001
        # v5.4.1: любая ошибка оценки/записи — понятный ответ в UI вместо «HTTP 500» и пустого экрана
        log.exception("Ручной скан прервался")
        out = _timeout_result(mode)
        out.update(engine="error", blocked=False,
                   warnings=[f"Скан прервался из-за ошибки: {str(e)[:160]}. Найденное до ошибки сохранено — повторите скан."])
        STATE["last_warnings"] = out["warnings"]
        return out
    finally:
        _end_run(run_token)


async def run_filter_scan(f: dict) -> dict:
    """Скан одного сохранённого фильтра по его площадкам."""
    cfg = settings.load_settings()
    srcs = resolve_scan_sources(f.get("sources"), cfg.get("sources_enabled"))
    res = await asyncio.wait_for(
        asyncio.to_thread(scan_marketplaces, filter_to_params(f), srcs, "normal", None),
        timeout=hunt_time.scan_timeout(cfg),
    )
    stored, new_cnt, c_cnt, fw_cnt, fat_cnt, by_src, replicas = await asyncio.to_thread(store_items_for_filter, res["items"], f)
    res["replicas_filtered"] = replicas
    res["pipeline"] = pipeline_report(replicas)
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
    run_token = _begin_run()
    pipeline_reset()
    _set_progress(0, 1, f"Фильтр «{f.get('name') or ''}»…")
    try:
        return await run_filter_scan(f)
    finally:
        _end_run(run_token)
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

    run_token = _begin_run()
    pipeline_reset()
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
            except asyncio.TimeoutError:  # noqa: UP041 — на Python 3.10 это другой класс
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
            "last_replicas": total_rep,
            "last_pipeline": pipeline_report(total_rep),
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
                "hunter_stats": hunter.stats_text(),  # v5.0: 🎯 сработавшие триггеры Smart Hunter
            },
        )

        return {
            "skipped": False,
            "filters_run": len(enabled),
            "replicas_filtered": total_rep,
            "pipeline": STATE["last_pipeline"],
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
        _end_run(run_token)


SNIPER_TIMEOUT_SEC = 75.0
SNIPER_BATCH = 5
_SNIPER_POS = [0]


def sniper_queries(cfg: dict) -> list[str]:
    qs = [q.strip() for q in re.split(r"[,;\n]", str(cfg.get("sniper_queries") or "")) if q.strip()]
    if not qs:
        from app.config import FAT_DEFAULT_QUERIES

        qs = list(FAT_DEFAULT_QUERIES[:5])
    return qs[:10]


def _next_sniper_batch(cfg: dict) -> list[str]:
    """5–10 главных запросов крутим по кругу пачками по 5 — каждый прогон короткий (1 страница, свежие)."""
    qs = sniper_queries(cfg)
    if len(qs) <= SNIPER_BATCH:
        return qs
    start = _SNIPER_POS[0] % len(qs)
    batch = (qs[start:] + qs[:start])[:SNIPER_BATCH]
    _SNIPER_POS[0] = (start + SNIPER_BATCH) % len(qs)
    return batch


async def run_sniper_once(cfg: dict | None = None) -> dict:
    """
    v4.0 🎯 Снайпер: только Avito, 1 страница «сначала новые», потолок цены и Авито Доставка, без «народных»
    запросов, догрузка максимум 3 кандидатов. Новые 🟢 сразу уходят в Telegram.
    """
    cfg = cfg or settings.load_settings()
    if _check_stuck_running():
        return {"skipped": True, "message": "Идёт другой скан"}
    batch = _next_sniper_batch(cfg)
    run_token = _begin_run(SNIPER_TIMEOUT_SEC + 60)  # снайпер всегда быстрый — от длительности охоты не зависит
    pipeline_reset()
    _set_progress(0, 1, f"🎯 Снайпер: {', '.join(batch)}")
    # v4.2: свой дедлайн — площадка сама остановится и отдаст собранное, недогруженное уйдёт в очередь повторов
    fetcher.set_scan_deadline(time.time() + SNIPER_TIMEOUT_SEC - 12)
    try:
        from app.avito import scan_avito_pipeline

        wait_breaker = guest_engine.POOL.breaker_open()
        if wait_breaker > 0:
            STATE["sniper_last_error"] = f"антибот-пауза Avito ещё ~{int(wait_breaker)} с — пропуск прогона"
            return {"skipped": True, "message": STATE["sniper_last_error"], "breaker_open_sec": int(wait_breaker)}

        max_price = int(cfg.get("sniper_max_price") or 0) or None
        res = await asyncio.wait_for(asyncio.to_thread(
            scan_avito_pipeline,
            query=", ".join(batch), item_type="both", region=cfg.get("region") or "all", pages=1, sort_avito="date",
            max_price=max_price, only_delivery=bool(cfg.get("sniper_only_delivery", True)), folk=False,
            on_progress=_set_progress, mode="sniper",
        ), timeout=SNIPER_TIMEOUT_SEC)
        vf = {"id": None, "brands": "", "item_type": "both", "max_price": max_price,
              "only_delivery": bool(cfg.get("sniper_only_delivery", True)), "condition": "any"}
        stored, new_cnt, _c, _fw, fat_cnt, _bs, replicas = await asyncio.to_thread(store_items_for_filter, res["items"], vf, 3)
        STATE.update({"sniper_last_at": _now_str(), "sniper_last_new": new_cnt, "sniper_last_error": "",
                      "sniper_runs": int(STATE.get("sniper_runs") or 0) + 1})
        return {"skipped": False, "queries": batch, "raw_found": res["raw_found"], "stored": stored, "newly_added": new_cnt,
                "fat_count": fat_cnt, "replicas_filtered": replicas, "pipeline": pipeline_report(replicas),
                "warnings": res.get("warnings") or [], "blocked": res.get("blocked"), "fetch": res.get("fetch") or {}}
    except asyncio.TimeoutError:  # noqa: UP041 — на Python 3.10 это другой класс
        reset_all_engines(clear_cookies=False)
        STATE["sniper_last_error"] = "таймаут площадки"
        return {"skipped": False, "error": "timeout"}
    except Exception as e:  # noqa: BLE001
        STATE["sniper_last_error"] = str(e)[:200]
        log.info("Снайпер: %s", e)
        return {"skipped": False, "error": str(e)[:200]}
    finally:
        if _end_run(run_token):
            fetcher.clear_scan_deadline()
        STATE["progress_pct"] = 100
        STATE["progress_label"] = "Готово"


BLIND_TIMEOUT_SEC = 420.0  # ⚡ «Обычная» длительность (v5.10: реальный предел — hunt_time.blind_total)


async def run_blind_hunt(cfg: dict | None = None) -> dict:
    """
    v5.3 👁 Слепая охота: широкие запросы без бренда → Avito «сначала новые» (s=104), потолок 6000 ₽ → вещи без
    бренда с ≥ 2 фото смотрит vision-модель → «ДА» сохраняется в ленту с бейджем «👁 Находка ИИ».
    """
    from app import blind_hunt

    cfg = cfg or settings.load_settings()
    from app import ollama_setup

    ok, why = await asyncio.to_thread(ollama_setup.blind_ready, cfg)
    if not ok:
        return {"skipped": True, "message": f"Для «Слепой охоты» {why}"}
    if _check_stuck_running():
        return {"skipped": True, "message": "Идёт другой скан — подождите пару секунд."}
    qs = blind_hunt.queries(cfg)
    cap = blind_hunt.max_price(cfg)
    run_token = _begin_run(hunt_time.blind_total(cfg) + 60)
    pipeline_reset()
    _set_progress(0, 1, f"👁 Слепая охота: {', '.join(qs)} (≤ {cap} ₽, сначала новые)")
    search_budget = hunt_time.blind_search_budget(cfg)
    fetcher.set_scan_deadline(time.time() + search_budget)
    try:
        from app.avito import scan_avito_pipeline

        res = await asyncio.wait_for(asyncio.to_thread(
            scan_avito_pipeline,
            query=", ".join(qs), item_type="both", region=cfg.get("region") or "all", pages=1, sort_avito="date",
            max_price=cap, only_delivery=False, expand_cyrillic=False, folk=False, on_progress=_set_progress,
            mode="sniper",
        ), timeout=search_budget + 30)
        items = list(res.get("items") or [])
        srcs_used = ["avito"]
        if cfg.get("blind_youla", True) and "youla" in (cfg.get("sources_enabled") or []) and fetcher.time_left() > 25:
            # v5.6: Юла снова ищет (JSON-API) — слепая охота смотрит и её «сначала новые»
            try:
                from app.youla import scan_youla

                yres = await asyncio.wait_for(asyncio.to_thread(
                    scan_youla, qs, item_type="both", region=cfg.get("region") or "all", pages=1, max_price=cap,
                    on_progress=_set_progress), timeout=max(60.0, min(120.0, fetcher.time_left() + 20)))
                items += list(yres.get("items") or [])
                srcs_used.append("youla")
                res["raw_found"] = int(res.get("raw_found") or 0) + int(yres.get("raw_found") or 0)
                res["warnings"] = list(res.get("warnings") or []) + list(yres.get("warnings") or [])[:2]
            except Exception as e:  # noqa: BLE001 — Юла не должна ронять слепую охоту
                log.info("Слепая охота: Юла не ответила: %s", e)
        fetcher.clear_scan_deadline()
        cands = blind_hunt.candidates(items, cfg, int(cfg.get("blind_vision_limit") or 8))
        # v5.10 ⏱: у ИИ свой бюджет (Настройки → длительность охоты). judge останавливается МЕЖДУ лотами и отдаёт
        # всё найденное; жёсткий таймаут — только страховка от зависшей модели (бюджет + один «длинный» лот).
        ai_budget = hunt_time.blind_ai_budget(cfg)
        sink: dict = {"found": [], "stats": {}}
        try:
            found, vstats = await asyncio.wait_for(
                asyncio.to_thread(blind_hunt.judge, cands, cfg, _set_progress, time.time() + ai_budget, sink),
                timeout=ai_budget + hunt_time.per_lot_ceiling(cfg))
        except asyncio.TimeoutError:  # noqa: UP041 — модель зависла на лоте: сохраняем то, что уже нашли
            found = list(sink["found"])
            vstats = {"asked": 0, "yes": 0, "errors": 0, "last_error": "", **sink["stats"], "time_up": True}
            vstats["last_error"] = vstats.get("last_error") or "модель не ответила вовремя"
        STATE["progress_label"] = "👁 Слепая охота: сохранение находок…"
        vf = {"id": None, "brands": "", "item_type": "both", "max_price": cap, "condition": "any"}
        stored, new_cnt, c_cnt, fw_cnt, fat_cnt, by_src, replicas = await asyncio.to_thread(store_items_for_filter, found, vf)
        STATE.update({"blind_last_at": _now_str(), "blind_last_found": stored, "blind_last_error": vstats.get("last_error") or ""})
        warnings = list(res.get("warnings") or [])
        if vstats.get("errors"):
            warnings.append(f"ИИ-зрение: {vstats['errors']} ошибок — {vstats.get('last_error') or ''}".strip())
        if vstats.get("time_up"):
            warnings.append(f"⏱ Время ИИ вышло ({int(ai_budget // 60)} мин): проверено {vstats['asked']} из {len(cands)}, "
                            "остальные — в следующий раз. Больше времени — Настройки → «⏱ Длительность охоты»")
        await asyncio.to_thread(db.add_scan_log, {
            "mode": "blind", "query_label": "👁 " + ", ".join(qs), "engine": res.get("engine") or "",
            "raw_found": res.get("raw_found") or 0, "junk_filtered": res.get("junk_filtered") or 0, "stored": stored,
            "clothing_count": c_cnt, "footwear_count": fw_cnt, "fat_count": fat_cnt, "sources": ",".join(srcs_used),
            "blocked": bool(res.get("blocked")), "warning_text": "; ".join(warnings),
            "hunter_stats": f"👁 спрошено {vstats['asked']}, ДА {vstats['yes']}"
                            + (f", 🌐 проверено в интернете {vstats['web']}" if vstats.get("web") else ""),
        })
        return {"skipped": False, "mode": "blind", "queries": qs, "max_price": cap, "raw_found": res.get("raw_found") or 0,
                "candidates": len(cands), "asked": vstats["asked"], "yes": vstats["yes"], "stored": stored,
                "time_up": bool(vstats.get("time_up")), "ai_budget_sec": int(ai_budget),
                "newly_added": new_cnt, "replicas_filtered": replicas, "warnings": warnings,
                "blocked": bool(res.get("blocked")), "pipeline": pipeline_report(replicas), "by_source": by_src}
    except asyncio.TimeoutError:  # noqa: UP041 — на Python 3.10 это другой класс
        reset_all_engines(clear_cookies=False)
        STATE["blind_last_error"] = "таймаут"
        return {"skipped": False, "error": "timeout", "message": "Слепая охота не уложилась во время — попробуйте ещё раз"}
    except Exception as e:  # noqa: BLE001
        log.info("Слепая охота: %s", e)
        STATE["blind_last_error"] = str(e)[:200]
        return {"skipped": False, "error": str(e)[:200], "message": f"Слепая охота: {str(e)[:160]}"}
    finally:
        if _end_run(run_token):
            fetcher.clear_scan_deadline()
        STATE["progress_pct"] = 100
        STATE["progress_label"] = "Готово"


async def _loop() -> None:
    """
    Фоновый планировщик v4.0:
      🎯 снайпер — каждые 30–60 с (sniper_enabled, sniper_interval_sec); v5.3 — 🔥 пик-тайм;
      🧹 пылесос — все фильтры, все площадки, глубокие страницы, каждые 10–15 мин (auto_scan, scan_interval_min);
      👁 слепая охота — раз в blind_interval_min минут (blind_hunt_enabled + настроенное ИИ-зрение).
    """
    while True:
        await asyncio.sleep(5)
        cfg = settings.load_settings()
        now_ts = asyncio.get_running_loop().time()
        if cfg.get("blind_hunt_enabled") and vision_ai.configured(cfg) and not STATE["running"]:
            last_b = getattr(_loop, "_last_blind_ts", None)
            if last_b is None:
                _loop._last_blind_ts = now_ts  # type: ignore[attr-defined]  # первый прогон — через интервал
            elif now_ts - last_b >= max(10, int(cfg.get("blind_interval_min") or 30)) * 60:
                _loop._last_blind_ts = now_ts  # type: ignore[attr-defined]
                try:
                    await run_blind_hunt(cfg)
                except Exception as e:  # noqa: BLE001
                    log.info("Слепая охота пропущена: %s", e)
                continue
        if cfg.get("auto_scan"):
            interval_sec = max(120, int(cfg.get("scan_interval_min", 15)) * 60)
            last_ts = getattr(_loop, "_last_auto_ts", 0.0)
            if now_ts - last_ts >= interval_sec and not STATE["running"]:
                _loop._last_auto_ts = now_ts  # type: ignore[attr-defined]
                try:
                    await scan_all_filters()
                except Exception as e:  # noqa: BLE001
                    log.info("Авто-скан пропущен: %s", e)
                continue
        if cfg.get("sniper_enabled"):
            # v4.2: интервал со случайным разбросом; ночью (00:00–08:00) — 240–420 с, чтобы не светиться
            # v5.3 🔥 пик-тайм: Пт 16:00 – Вс 23:59 — 30–45 с, будни днём — 180–300 с (меньше капч)
            interval = getattr(_loop, "_sniper_interval", 0) or peak_time.sniper_interval(cfg)
            ph = peak_time.phase(cfg)
            if ph != getattr(_loop, "_sniper_phase", ph):
                interval = min(interval, peak_time.sniper_interval(cfg))  # начался пик — не досиживаем «будничную» паузу
            _loop._sniper_phase = ph  # type: ignore[attr-defined]
            last_s = getattr(_loop, "_last_sniper_ts", 0.0)
            if now_ts - last_s >= interval and not STATE["running"]:
                _loop._last_sniper_ts = now_ts  # type: ignore[attr-defined]
                _loop._sniper_interval = peak_time.sniper_interval(cfg)  # type: ignore[attr-defined]
                STATE["sniper_next_sec"] = int(_loop._sniper_interval)  # type: ignore[attr-defined]
                STATE["sniper_night"] = ph == "night"
                STATE["sniper_phase"] = ph
                STATE["sniper_phase_label"] = peak_time.PHASE_LABELS.get(ph, "")
                await run_sniper_once(cfg)
            else:
                _loop._sniper_interval = interval  # type: ignore[attr-defined]


def start() -> asyncio.Task:
    return asyncio.create_task(_loop())


def status() -> dict:
    _check_stuck_running()
    return dict(STATE)
