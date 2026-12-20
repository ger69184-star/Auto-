"""
Слой работы с SQLite (WAL + busy_timeout).
Хранит фильтры (с выбором площадок), объявления Avito / Юлы / Мешка, историю изменения цены,
авто-оценку состояния, риск подделки, «жирность» сделки, точный расчёт чистой маржи
(комиссия + пересылка + уход), прогноз срока продажи и журнал сканов.
"""
import atexit
import csv
import io
import json
import logging
import pickle
import sqlite3
import threading
import weakref
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import ALL_SOURCES, DB_PATH, SOURCES
from app.matcher import CONDITION_GRADES, assess_condition, detect_nuances, full_assessment
from app.sizes import normalize_size, size_matches

log = logging.getLogger("db")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS filters (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT NOT NULL,
    brands           TEXT DEFAULT '',
    include_keywords TEXT DEFAULT '',
    exclude_keywords TEXT DEFAULT '',
    item_type        TEXT DEFAULT 'both',
    min_price        INTEGER,
    max_price        INTEGER,
    size             TEXT DEFAULT '',
    region           TEXT DEFAULT 'all',
    condition        TEXT DEFAULT 'any',
    only_delivery    INTEGER DEFAULT 0,
    sources          TEXT DEFAULT 'avito,youla,meshok',
    enabled          INTEGER DEFAULT 1,
    last_run_at      TEXT DEFAULT '',
    last_run_found   INTEGER DEFAULT 0,
    created_at       TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS listings (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    filter_id       INTEGER,
    source          TEXT DEFAULT 'avito',
    external_id     TEXT DEFAULT '',
    title           TEXT DEFAULT '',
    description     TEXT DEFAULT '',
    params          TEXT DEFAULT '',
    price           INTEGER,
    prev_price      INTEGER,
    target_price    INTEGER,
    prep_cost       INTEGER,
    condition_grade TEXT DEFAULT '',
    currency        TEXT DEFAULT 'RUB',
    brand           TEXT DEFAULT '',
    category        TEXT DEFAULT '',
    size            TEXT DEFAULT '',
    url             TEXT DEFAULT '',
    image_url       TEXT DEFAULT '',
    images          TEXT DEFAULT '[]',
    image_hash      TEXT DEFAULT '',
    location        TEXT DEFAULT '',
    seller          TEXT DEFAULT '',
    seller_rating   TEXT DEFAULT '',
    has_delivery    INTEGER DEFAULT 0,
    posted_at       TEXT DEFAULT '',
    score           INTEGER DEFAULT 0,
    reasons         TEXT DEFAULT '[]',
    nuances         TEXT DEFAULT '[]',
    deal_type       TEXT DEFAULT 'fixed',
    bids            INTEGER DEFAULT 0,
    fake_risk       INTEGER DEFAULT 0,
    fat_score       INTEGER DEFAULT 0,
    condition_manual INTEGER DEFAULT 0,
    clone_count     INTEGER DEFAULT 1,
    seller_type     TEXT DEFAULT '',
    seller_since    TEXT DEFAULT '',
    seller_reviews  INTEGER DEFAULT -1,
    catalog_photo   INTEGER DEFAULT -1,
    status          TEXT DEFAULT 'new',
    note            TEXT DEFAULT '',
    created_at      TEXT DEFAULT (datetime('now')),
    updated_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS scan_logs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at      TEXT DEFAULT (datetime('now')),
    mode            TEXT DEFAULT 'manual',
    query_label     TEXT DEFAULT '',
    engine          TEXT DEFAULT '',
    raw_found       INTEGER DEFAULT 0,
    junk_filtered   INTEGER DEFAULT 0,
    stored          INTEGER DEFAULT 0,
    clothing_count  INTEGER DEFAULT 0,
    footwear_count  INTEGER DEFAULT 0,
    fat_count       INTEGER DEFAULT 0,
    sources         TEXT DEFAULT '',
    blocked         INTEGER DEFAULT 0,
    warning_text    TEXT DEFAULT ''
);
"""

_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_listings_status ON listings(status);
CREATE INDEX IF NOT EXISTS idx_listings_category ON listings(category);
CREATE INDEX IF NOT EXISTS idx_listings_brand ON listings(brand);
CREATE INDEX IF NOT EXISTS idx_listings_filter ON listings(filter_id);
CREATE INDEX IF NOT EXISTS idx_listings_url ON listings(url);
CREATE INDEX IF NOT EXISTS idx_listings_created ON listings(created_at);
CREATE INDEX IF NOT EXISTS idx_listings_source ON listings(source);
CREATE INDEX IF NOT EXISTS idx_listings_source_ext ON listings(source, external_id);
CREATE INDEX IF NOT EXISTS idx_listings_fat ON listings(fat_score);
CREATE INDEX IF NOT EXISTS idx_listings_fav ON listings(favorite);
CREATE INDEX IF NOT EXISTS idx_listings_hash ON listings(image_hash);
CREATE INDEX IF NOT EXISTS idx_listings_dropped ON listings(price_dropped_at);
"""


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """Имена колонок таблицы (PRAGMA table_info) — для безопасных миграций старой базы."""
    try:
        return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


DEFAULT_DROP_PCT = 10  # v5.3: снижение цены от этого порога (%) — событие 📉: наверх ленты + Telegram


class _PooledConnection(sqlite3.Connection):
    """
    v5.4.1 ⚡: соединение, которое переиспользуется в своём потоке. close() не закрывает файл, а откатывает
    незавершённую транзакцию (как и настоящее закрытие) и возвращает соединение в пул потока. Раньше каждое
    обращение к базе открывало файл, заново настраивало WAL/функции и закрывало его (≈ 2 мс на запись лота,
    лента и счётчики — десятки открытий за запрос).
    """

    _pooled = False
    _busy = False
    _dead = False

    def close(self) -> None:  # noqa: D401
        if not self._pooled:
            super().close()
            return
        try:
            if self.in_transaction:
                self.rollback()
        except sqlite3.Error:
            pass
        self._busy = False

    def really_close(self) -> None:
        super().close()


_POOL = threading.local()
_ALL_POOLED: "weakref.WeakSet[_PooledConnection]" = weakref.WeakSet()
_ALL_LOCK = threading.Lock()


atexit.register(lambda: close_pool())  # при выходе WAL сливается в основной файл базы (удобно копировать папку data)


def _ulower(s):
    return (s or "").lower().replace("ё", "е") if isinstance(s, str) else s


def _open(path: str) -> _PooledConnection:
    # check_same_thread=False — только чтобы close_pool() мог закрыть свободное соединение из другого потока;
    # пользуется соединением всегда один поток (пул — threading.local)
    conn = sqlite3.connect(path, timeout=15, factory=_PooledConnection, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=10000;")
    conn.execute("PRAGMA synchronous=NORMAL;")  # в режиме WAL безопасно, запись в разы быстрее
    # v3.6: регистронезависимый поиск по кириллице (встроенный LOWER/LIKE в SQLite понимает только ASCII)
    conn.create_function("ulower", 1, _ulower, deterministic=True)
    return conn


def _connect() -> sqlite3.Connection:
    path = str(DB_PATH)
    pool = getattr(_POOL, "conns", None)
    if pool is None:
        pool = _POOL.conns = {}
    conn = pool.get(path)
    if conn is not None:
        with _ALL_LOCK:
            if conn._dead:
                pool.pop(path, None)
                conn = None
            elif not conn._busy:
                conn._busy = True
                return conn
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fresh = _open(path)
    if conn is None:
        # первое соединение потока к этому файлу — в пул; вложенные вызовы (соединение занято) получают обычное.
        # Соединения потока к ДРУГИМ файлам базы (тесты меняют DB_PATH) закрываем — не копим открытые файлы.
        for other, oc in list(pool.items()):
            if other != path and not oc._busy:
                pool.pop(other, None)
                _really_close(oc)
        fresh._pooled = True
        fresh._busy = True
        pool[path] = fresh
        with _ALL_LOCK:
            _ALL_POOLED.add(fresh)
    return fresh


def _really_close(c: "_PooledConnection") -> None:
    with _ALL_LOCK:
        c._dead = True
        _ALL_POOLED.discard(c)
    try:
        c.really_close()
    except sqlite3.Error:
        pass


def close_pool() -> None:
    """
    Закрыть свободные соединения пула во всех потоках (тесты / замена файла базы / выход). Занятые не трогаем;
    поток, чьё соединение закрыто, при следующем обращении просто откроет новое.
    """
    with _ALL_LOCK:
        victims = [c for c in list(_ALL_POOLED) if not c._busy]
        for c in victims:
            c._dead = True
            _ALL_POOLED.discard(c)
    for c in victims:
        try:
            c.really_close()
        except sqlite3.Error:
            pass


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def init_db() -> None:
    conn = _connect()
    try:
        conn.executescript(_SCHEMA)

        migrations = (
            ("listings", "description", "TEXT DEFAULT ''"),
            ("listings", "params", "TEXT DEFAULT ''"),
            ("listings", "prev_price", "INTEGER"),
            ("listings", "target_price", "INTEGER"),
            ("listings", "prep_cost", "INTEGER"),
            ("listings", "condition_grade", "TEXT DEFAULT ''"),
            ("listings", "currency", "TEXT DEFAULT 'RUB'"),
            ("listings", "brand", "TEXT DEFAULT ''"),
            ("listings", "category", "TEXT DEFAULT ''"),
            ("listings", "size", "TEXT DEFAULT ''"),
            ("listings", "image_url", "TEXT DEFAULT ''"),
            ("listings", "images", "TEXT DEFAULT '[]'"),
            ("listings", "image_hash", "TEXT DEFAULT ''"),
            ("listings", "location", "TEXT DEFAULT ''"),
            ("listings", "seller", "TEXT DEFAULT ''"),
            ("listings", "seller_rating", "TEXT DEFAULT ''"),
            ("listings", "has_delivery", "INTEGER DEFAULT 0"),
            ("listings", "posted_at", "TEXT DEFAULT ''"),
            ("listings", "score", "INTEGER DEFAULT 0"),
            ("listings", "reasons", "TEXT DEFAULT '[]'"),
            ("listings", "nuances", "TEXT DEFAULT '[]'"),
            ("listings", "note", "TEXT DEFAULT ''"),
            ("listings", "updated_at", "TEXT DEFAULT ''"),
            ("filters", "brands", "TEXT DEFAULT ''"),
            ("filters", "include_keywords", "TEXT DEFAULT ''"),
            ("filters", "exclude_keywords", "TEXT DEFAULT ''"),
            ("filters", "item_type", "TEXT DEFAULT 'both'"),
            ("filters", "min_price", "INTEGER"),
            ("filters", "max_price", "INTEGER"),
            ("filters", "size", "TEXT DEFAULT ''"),
            ("filters", "region", "TEXT DEFAULT 'all'"),
            ("filters", "condition", "TEXT DEFAULT 'any'"),
            ("filters", "only_delivery", "INTEGER DEFAULT 0"),
            ("filters", "last_run_at", "TEXT DEFAULT ''"),
            ("filters", "last_run_found", "INTEGER DEFAULT 0"),
            ("filters", "sources", "TEXT DEFAULT 'avito,youla,meshok'"),
            ("listings", "source", "TEXT DEFAULT 'avito'"),
            ("listings", "external_id", "TEXT DEFAULT ''"),
            ("listings", "deal_type", "TEXT DEFAULT 'fixed'"),
            ("listings", "bids", "INTEGER DEFAULT 0"),
            ("listings", "fake_risk", "INTEGER DEFAULT 0"),
            ("listings", "fat_score", "INTEGER DEFAULT 0"),
            ("listings", "condition_manual", "INTEGER DEFAULT 0"),
            ("listings", "clone_count", "INTEGER DEFAULT 1"),
            ("listings", "seller_type", "TEXT DEFAULT ''"),
            ("listings", "seller_since", "TEXT DEFAULT ''"),
            ("listings", "seller_reviews", "INTEGER DEFAULT -1"),
            ("listings", "catalog_photo", "INTEGER DEFAULT -1"),
            # v4.0: продавец (ступень 2), фото (ступень 3), избранное/корзина, Telegram
            ("listings", "seller_id", "TEXT DEFAULT ''"),
            ("listings", "seller_url", "TEXT DEFAULT ''"),
            ("listings", "seller_active_ads", "INTEGER DEFAULT -1"),
            ("listings", "seller_new_ads", "INTEGER DEFAULT -1"),
            ("listings", "seller_household", "INTEGER DEFAULT -1"),
            ("listings", "image_sig", "TEXT DEFAULT ''"),
            ("listings", "photo_dupes", "INTEGER DEFAULT 0"),
            ("listings", "dup_of", "INTEGER"),
            ("listings", "favorite", "INTEGER DEFAULT 0"),
            ("listings", "fav_at", "TEXT DEFAULT ''"),
            ("listings", "notified_at", "TEXT DEFAULT ''"),
            ("listings", "deep_fetched", "INTEGER DEFAULT 0"),
            # v4.3: 👁️ зрение — локальный осмотр всех фото + вердикт vision-модели (JSON)
            ("listings", "vision_json", "TEXT DEFAULT ''"),
            # v5.0: 🎯 Smart Hunter — теги/⚡ выкуп (JSON), концентрация бренда/категории в профиле продавца
            ("listings", "hunter_json", "TEXT DEFAULT ''"),
            ("listings", "instant_buy", "INTEGER DEFAULT 0"),
            ("listings", "seller_brand_ads", "INTEGER DEFAULT -1"),
            ("listings", "seller_cat_ads", "INTEGER DEFAULT -1"),
            ("listings", "seller_branded_ads", "INTEGER DEFAULT -1"),
            # v5.2: 🧾 достоверность — точное число фото (страница объявления / счётчик площадки)
            ("listings", "photo_count", "INTEGER"),
            # v5.3: 📉 трекер снижения цены — первая увиденная цена и момент последнего снижения ≥ порога
            # (предыдущая цена хранится в prev_price с v1 — в API она отдаётся и как previous_price)
            ("listings", "initial_price", "INTEGER"),
            ("listings", "price_dropped_at", "TEXT DEFAULT ''"),
            ("listings", "price_drop_pct_last", "INTEGER DEFAULT 0"),
            # v5.4: 🔎 вид вещи (куртки / кофты / футболки / штаны / джинсы / очки / аксессуары / обувь) и
            # совпадение с моделью из запроса (full / partial); у фильтров — выбранные виды через запятую
            ("listings", "kind", "TEXT DEFAULT ''"),
            ("listings", "model_match", "TEXT DEFAULT ''"),
            ("filters", "kinds", "TEXT DEFAULT ''"),
            ("scan_logs", "hunter_stats", "TEXT DEFAULT ''"),
            ("scan_logs", "fat_count", "INTEGER DEFAULT 0"),
            ("scan_logs", "sources", "TEXT DEFAULT ''"),
        )
        # v5.3: колонка добавляется, только если её ещё нет (PRAGMA table_info) — старая база data\auto_avito.db
        # любой версии (1.x–5.2) обновляется на месте, данные и статусы сохраняются; повторный запуск — без изменений
        cols_cache: dict[str, set[str]] = {}
        for table, col, typ in migrations:
            if table not in cols_cache:
                cols_cache[table] = table_columns(conn, table)
            if col in cols_cache[table]:
                continue
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
                cols_cache[table].add(col)
            except sqlite3.OperationalError:
                pass
        # v5.3: у лотов из старой базы первая цена неизвестна — берём цену до последнего изменения (или текущую)
        conn.execute("UPDATE listings SET initial_price = COALESCE(prev_price, price) "
                     "WHERE initial_price IS NULL AND price IS NOT NULL")

        conn.executescript(_INDEXES)
        conn.execute("UPDATE listings SET source = 'avito' WHERE source IS NULL OR source = ''")
        _backfill_kinds(conn)

        conn.execute(
            """
            DELETE FROM listings
            WHERE source = 'demo_stream'
               OR external_id LIKE 'demo-%'
               OR external_id LIKE 'stream-%'
               OR url LIKE 'https://www.avito.ru/example/%'
               OR image_url LIKE '/sample/%'
            """
        )

        seeded = conn.execute("SELECT value FROM meta WHERE key = 'starter_filters_v1'").fetchone()
        f_count = conn.execute("SELECT COUNT(*) AS c FROM filters").fetchone()["c"]
        if not seeded and f_count == 0:
            conn.execute(
                """
                INSERT INTO filters
                    (name, brands, include_keywords, exclude_keywords, item_type, max_price, region, condition, enabled)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'any', 1)
                """,
                (
                    "Брендовая одежда (выгодные)",
                    "Stone Island, Carhartt, The North Face, Ralph Lauren",
                    "",
                    "реплика, копия, паль, под заказ",
                    "clothing",
                    12000,
                    "all",
                ),
            )
            conn.execute(
                """
                INSERT INTO filters
                    (name, brands, include_keywords, exclude_keywords, item_type, max_price, region, condition, enabled)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'any', 1)
                """,
                (
                    "Кроссовки и обувь (оригинал)",
                    "New Balance, Nike, Salomon, Asics",
                    "",
                    "реплика, копия, паль, люкс, под заказ",
                    "footwear",
                    9500,
                    "all",
                ),
            )
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('starter_filters_v1', '1')")
        elif not seeded:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('starter_filters_v1', '1')")

        need_recalc = not conn.execute("SELECT value FROM meta WHERE key = 'assess_v3'").fetchone()
        if need_recalc:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('assess_v3', '1')")
        conn.commit()
    finally:
        conn.close()
    if need_recalc:
        try:
            recompute_assessments()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------
def insert_filter(data: dict) -> int:
    conn = _connect()
    try:
        cur = conn.execute(
            """
            INSERT INTO filters
                (name, brands, include_keywords, exclude_keywords, item_type,
                 min_price, max_price, size, region, condition, only_delivery, sources, enabled, kinds)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["name"],
                data.get("brands", ""),
                data.get("include_keywords", ""),
                data.get("exclude_keywords", ""),
                data.get("item_type", "both"),
                data.get("min_price"),
                data.get("max_price"),
                data.get("size", ""),
                data.get("region", "all") or "all",
                data.get("condition", "any"),
                1 if data.get("only_delivery", False) else 0,
                _norm_sources_str(data.get("sources")),
                1 if data.get("enabled", True) else 0,
                _norm_kinds_str(data.get("kinds")),
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _backfill_kinds(conn) -> None:
    """v5.4: вид вещи у лотов из старой базы (один раз; дальше заполняется при сохранении)."""
    try:
        if conn.execute("SELECT value FROM meta WHERE key = 'kind_backfill_v54'").fetchone():
            return
        from app.query_intent import detect_kind

        rows = conn.execute("SELECT id, title, params FROM listings WHERE kind IS NULL OR kind = ''").fetchall()
        for r in rows:
            k = detect_kind(r["title"] or "", r["params"] or "")
            if k:
                conn.execute("UPDATE listings SET kind = ? WHERE id = ?", (k, r["id"]))
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('kind_backfill_v54', '1')")
    except Exception:  # noqa: BLE001
        log.exception("v5.4: не удалось заполнить вид вещи у старых лотов")


def _norm_kinds_str(raw) -> str:
    from app.query_intent import normalize_kinds
    return ",".join(normalize_kinds(raw or ""))


def _norm_sources_str(raw) -> str:
    from app.config import normalize_sources
    return ",".join(normalize_sources(raw))


def list_filters(only_enabled: bool = False) -> list[dict]:
    conn = _connect()
    try:
        sql = "SELECT * FROM filters"
        if only_enabled:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY id DESC"
        return [dict(r) for r in conn.execute(sql).fetchall()]
    finally:
        conn.close()


def get_filter(fid: int) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM filters WHERE id = ?", (fid,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def update_filter(fid: int, data: dict) -> bool:
    conn = _connect()
    try:
        allowed = {
            "name", "brands", "include_keywords", "exclude_keywords", "item_type",
            "min_price", "max_price", "size", "region", "condition", "only_delivery", "enabled", "sources", "kinds",
        }
        fields = {}
        for k, v in data.items():
            if k in allowed:
                if k in ("enabled", "only_delivery") and isinstance(v, bool):
                    fields[k] = 1 if v else 0
                elif k == "sources":
                    fields[k] = _norm_sources_str(v)
                elif k == "kinds":
                    fields[k] = _norm_kinds_str(v)
                else:
                    fields[k] = v
        if not fields:
            return False
        sets = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [fid]
        cur = conn.execute(f"UPDATE filters SET {sets} WHERE id = ?", vals)
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def update_filter_run(fid: int, found: int) -> None:
    conn = _connect()
    try:
        conn.execute(
            "UPDATE filters SET last_run_at = ?, last_run_found = ? WHERE id = ?",
            (_now(), found, fid),
        )
        conn.commit()
    finally:
        conn.close()


def delete_filter(fid: int) -> bool:
    conn = _connect()
    try:
        conn.execute("DELETE FROM filters WHERE id = ?", (fid,))
        conn.execute("UPDATE listings SET filter_id = NULL WHERE filter_id = ?", (fid,))
        conn.commit()
        return True
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Scan Logs
# ---------------------------------------------------------------------------
def _redact(text) -> str:
    from app.privacy import redact

    return redact(text or "")


def add_scan_log(entry: dict) -> None:
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO scan_logs
                (mode, query_label, engine, raw_found, junk_filtered, stored,
                 clothing_count, footwear_count, fat_count, sources, blocked, warning_text, hunter_stats)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry.get("mode", "manual"),
                entry.get("query_label", ""),
                entry.get("engine", ""),
                int(entry.get("raw_found", 0)),
                int(entry.get("junk_filtered", 0)),
                int(entry.get("stored", 0)),
                int(entry.get("clothing_count", 0)),
                int(entry.get("footwear_count", 0)),
                int(entry.get("fat_count", 0)),
                str(entry.get("sources", "")),
                1 if entry.get("blocked") else 0,
                _redact(entry.get("warning_text", "")),  # v5.10 🛡️ без паролей прокси / токенов в журнале сканов
                str(entry.get("hunter_stats", "") or ""),
            ),
        )
        conn.execute("DELETE FROM scan_logs WHERE id NOT IN (SELECT id FROM scan_logs ORDER BY id DESC LIMIT 100)")
        conn.commit()
    finally:
        conn.close()


def list_scan_logs(limit: int = 25) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute("SELECT * FROM scan_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Listings + Авто-оценка состояния, точная маржа и срок продажи
# ---------------------------------------------------------------------------
def _find_existing(conn: sqlite3.Connection, source: str, external_id: str, url: str) -> sqlite3.Row | None:
    cols = (
        "id, price, prev_price, target_price, prep_cost, condition_grade, "
        "image_hash, images, description, params, size, brand, seller, seller_rating, has_delivery, "
        "condition_manual, seller_type, seller_since, seller_reviews, catalog_photo, title, location, posted_at, category, "
        "initial_price, price_dropped_at"
    )  # v4-поля добираются отдельно в _apply_v4_fields
    if external_id:
        row = conn.execute(
            f"SELECT {cols} FROM listings WHERE source = ? AND external_id = ? LIMIT 1",
            (source, external_id),
        ).fetchone()
        if row:
            return row
    if url:
        row = conn.execute(
            f"SELECT {cols} FROM listings WHERE url = ? LIMIT 1",
            (url,),
        ).fetchone()
        if row:
            return row
    return None


def _resolve_condition(d: dict) -> dict:
    """
    Оценка состояния: ручная (если пользователь сам выставил грейд) или автоматическая.
    Исправление v3.0: авто-грейд, сохранённый при скане, больше не «замораживается» как ручной —
    улучшенная авто-оценка применяется и к старым лотам.
    """
    saved_grade = (d.get("condition_grade") or "").strip()
    auto_cond = assess_condition(
        d.get("title") or "",
        d.get("description") or "",
        d.get("params") or "",
        nuances=d.get("nuances") if isinstance(d.get("nuances"), list) else None,
        price=d.get("price"),
        photos=len(d.get("images") or []) if isinstance(d.get("images"), list) else None,
        seller_type=d.get("seller_type") or "",
    )
    if saved_grade in CONDITION_GRADES and int(d.get("condition_manual") or 0):
        info = dict(CONDITION_GRADES[saved_grade])
        info["grade"] = saved_grade
        info["confidence"] = 100
        info["estimated"] = False
        info["signals"] = ["оценка выставлена вручную"]
        if saved_grade == auto_cond["grade"]:
            info["prep_cost"] = auto_cond["prep_cost"]
            info["score_10"] = auto_cond["score_10"]
            info["mult"] = auto_cond["mult"]
            info["label"] = auto_cond["label"].split(" — ")[0].replace("≈", "")
            info["short"] = auto_cond["short"].replace("≈", "")
        return info
    return auto_cond


# v4.1: кэш гидратации — полная оценка лота (состояние, экономика, ИИ, сезон) считается ~1.5 мс, а лента
# перерисовывается после каждого действия. Ключ — все поля строки + настройки + комиссия + текущий месяц,
# поэтому любое изменение лота/настроек автоматически даёт пересчёт.
_HYDRATE_CACHE: dict = {}
_HYDRATE_CACHE_MAX = 6000


def _cfg_signature(cfg: dict | None) -> str:
    try:
        return json.dumps(cfg or {}, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        return repr(cfg)


def _hydrate_listing(row: sqlite3.Row | dict, commission_pct: float = 7.0, cfg: dict | None = None,
                     cfg_sig: str | None = None) -> dict:
    try:
        key = (tuple(row) if isinstance(row, sqlite3.Row) else tuple(sorted((k, repr(v)) for k, v in dict(row).items())),
               float(commission_pct), cfg_sig if cfg_sig is not None else _cfg_signature(cfg), datetime.now().strftime("%Y-%m"))
        hit = _HYDRATE_CACHE.get(key)
    except Exception:  # noqa: BLE001
        key, hit = None, None
    if hit is not None:
        d = pickle.loads(hit)  # независимая копия (в ~5 раз быстрее deepcopy)
    else:
        d = _hydrate_listing_raw(row, commission_pct, cfg)
        if key is not None:
            if len(_HYDRATE_CACHE) >= _HYDRATE_CACHE_MAX:
                # v5.4.1: выкидываем старую половину, а не весь кэш (иначе большая база пересчитывалась целиком)
                for k in list(_HYDRATE_CACHE)[: _HYDRATE_CACHE_MAX // 2]:
                    _HYDRATE_CACHE.pop(k, None)
            try:
                _HYDRATE_CACHE[key] = pickle.dumps(d, protocol=pickle.HIGHEST_PROTOCOL)
            except Exception:  # noqa: BLE001
                pass
    # v5.3 📉 «свежесть» снижения зависит от текущего времени — считаем вне кэша
    d["price_drop_fresh"] = bool(d.get("price_drop") and is_fresh_drop(d.get("price_dropped_at"), cfg or {}))
    return d


def _hydrate_listing_raw(row: sqlite3.Row | dict, commission_pct: float = 7.0, cfg: dict | None = None) -> dict:
    d = dict(row)
    d["reasons"] = _parse_json(d.get("reasons"))
    d["nuances"] = _parse_json(d.get("nuances"))
    d["vision"] = parse_vision(d.pop("vision_json", ""))
    try:
        stored_h = json.loads(d.pop("hunter_json", "") or "{}")
    except (TypeError, ValueError):
        stored_h = {}
    stored_h = stored_h if isinstance(stored_h, dict) else {}
    imgs = _parse_json(d.get("images"))
    if not imgs and d.get("image_url"):
        imgs = [d["image_url"]]
    d["images"] = imgs
    d["has_delivery"] = bool(d.get("has_delivery"))
    d["source"] = d.get("source") or "avito"
    d["source_label"] = (SOURCES.get(d["source"]) or {}).get("label", d["source"])
    d["deal_type"] = d.get("deal_type") or "fixed"

    price = d.get("price")
    prev = d.get("prev_price")
    if price and prev and prev > price:
        d["price_drop"] = prev - price
        d["price_drop_pct"] = round((prev - price) / prev * 100)
    else:
        d["price_drop"] = 0
        d["price_drop_pct"] = 0
    # v5.3 📉 трекер: previous_price — то же, что prev_price (имя из ТЗ); «свежее» снижение ≥ порога — наверх ленты
    d["previous_price"] = prev
    d["price_dropped_at"] = d.get("price_dropped_at") or ""
    init = d.get("initial_price")
    d["price_drop_total_pct"] = round((init - price) / init * 100) if (init and price and init > price) else 0

    cond = _resolve_condition(d)
    d["condition_grade"] = cond["grade"]
    d["condition_score"] = cond["score_10"]
    d["condition_label"] = cond["label"]
    d["condition_short"] = cond["short"]
    d["condition_confidence"] = cond.get("confidence", 50)
    d["condition_estimated"] = bool(cond.get("estimated"))
    d["condition_signals"] = cond.get("signals") or []

    analysis = full_assessment(d, commission_pct=commission_pct, cfg=cfg, condition=cond)
    d.update(analysis["econ"])
    auth = analysis["auth"]
    fat = analysis["fat"]
    d["fake_risk"] = auth["risk"]
    d["fake_level"] = auth["level"]
    d["fake_flags"] = auth["flags"]
    d["seller_type"] = d.get("seller_type") or auth.get("seller_type") or ""
    d["is_fat"] = fat["is_fat"]
    d["fat_score"] = fat["fat_score"]
    d["fat_reasons"] = fat["fat_reasons"]
    # v3.5: сезон, светофор легитности, «ЗА / ПРОТИВ»
    if cond.get("downgraded"):
        d["condition_downgraded"] = cond["downgraded"]
    d["season"] = {k: analysis["season"].get(k) for k in ("status", "tag", "note", "freeze", "profile_label", "until")}
    legit = analysis["legit"]
    d["legit"] = legit["light"]
    d["legit_label"] = legit["label"]
    d["legit_reasons"] = legit["reasons"]
    d["tag_hint"] = legit.get("tag_hint") or ""
    d["verdict"] = analysis["verdict"]
    d["account_months"] = auth.get("account_months")
    # v3.6: 🤖 ИИ-антиреплика
    ai = analysis.get("ai") or {}
    d["ai"] = ai
    d["ai_verdict"] = ai.get("verdict") or ""
    d["ai_prob"] = ai.get("prob") or 0
    d["ai_tags"] = ai.get("tags") or []
    # v4.0: ступень 1 конвейера, траст продавца, единая размерная сетка, избранное
    d["stage1"] = ai.get("stage1") or {"hit": False, "rule": "", "text": ""}
    trust = ai.get("trust") or {}
    d["trust"] = trust
    d["trust_score"] = trust.get("score")
    d["trust_level"] = trust.get("level") or "unknown"
    try:
        d["size_norm"] = normalize_size(d.get("size") or "", d.get("category") or "", d.get("brand") or "", d.get("title") or "")
    except Exception:  # noqa: BLE001
        d["size_norm"] = None
    d["favorite"] = bool(d.get("favorite"))
    d["photo_dupes"] = int(d.get("photo_dupes") or 0)
    d.pop("image_sig", None)
    # v5.0 🎯 Smart Hunter: теги по свежим данным + ⚡/нижняя граница рынка, сохранённые при скане
    try:
        from app import hunter

        h = hunter.annotate(d, cfg, trust)
        for k in ("instant", "floor", "floor_n", "floor_kind", "discount", "total", "ship", "blind", "blind_web"):
            if k in stored_h:
                h[k] = stored_h[k]
        d["hunter"] = h
        d["instant_buy"] = bool(h.get("instant"))
        if hunter.blocks_fat(h):
            d["is_fat"] = False
            d["fat_score"] = min(int(d.get("fat_score") or 0), 49)
    except Exception:  # noqa: BLE001
        d["hunter"] = stored_h
        d["instant_buy"] = bool(stored_h.get("instant"))
    # v5.2 🧾 достоверность: число фото, противоречия, приманки, мошеннические схемы, вердикт ИИ-зрения
    try:
        from app import credibility

        cred = credibility.check(d, cfg, d.get("brand") or "", d.get("category") or "")
    except Exception as e:  # noqa: BLE001
        cred_err = str(e)[:120]
        cred = {"score": None, "level": "ok", "reject": False, "label": "", "issues": [], "photos": None,
                "error": cred_err}
    d["cred"] = cred
    d["cred_score"] = cred.get("score")
    d["cred_level"] = cred.get("level")
    d["cred_reject"] = bool(cred.get("reject"))
    return d


def _load_cfg() -> dict:
    try:
        from app import settings
        return settings.load_settings()
    except Exception:
        return {}


DEFAULT_DROP_TOP_HOURS = 24


def _drop_cutoff(cfg: dict | None = None) -> str:
    """Граница «свежего» снижения: лоты, подешевевшие позже неё, стоят первыми в ленте."""
    cfg = cfg if cfg is not None else _load_cfg()
    try:
        hours = max(1, min(168, int(cfg.get("price_drop_top_hours", DEFAULT_DROP_TOP_HOURS))))
    except (TypeError, ValueError):
        hours = DEFAULT_DROP_TOP_HOURS
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


def is_fresh_drop(dropped_at: str | None, cfg: dict | None = None) -> bool:
    return bool(dropped_at) and str(dropped_at) >= _drop_cutoff(cfg)


def _drop_threshold(data: dict | None = None) -> float:
    """Порог события «📉 цена упала» в % (настройка price_drop_pct, по умолчанию 10)."""
    v = (data or {}).get("drop_threshold_pct")
    if v is None:
        v = _load_cfg().get("price_drop_pct", DEFAULT_DROP_PCT)
    try:
        return max(1.0, min(90.0, float(v)))
    except (TypeError, ValueError):
        return float(DEFAULT_DROP_PCT)


def _int_or(v, default: int) -> int:
    if v is None or v == "":
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def upsert_listing(data: dict) -> tuple[int, bool]:
    """
    Вставляет объявление или обновляет данные, бережно сохраняя статус, заметки,
    ручную оценку/маржу и фиксируя снижение цены!
    """
    conn = _connect()
    try:
        source = data.get("source", "avito")
        ext_id = str(data.get("external_id") or "").strip()
        url = str(data.get("url") or "").strip()
        new_price = data.get("price")
        imgs = data.get("images") or ([] if not data.get("image_url") else [data["image_url"]])
        image_url = data.get("image_url") or (imgs[0] if imgs else "")

        existing = _find_existing(conn, source, ext_id, url)
        if existing:
            old_price = existing["price"]
            prev_price = existing["prev_price"]
            initial_price = existing["initial_price"] or prev_price or old_price or new_price
            dropped_at = existing["price_dropped_at"] or ""
            drop_event = None
            if old_price and new_price and new_price != old_price:
                prev_price = old_price
                # v5.3 📉 трекер: снижение на ≥ порог (10 %) относительно прошлой цены — событие «упала цена»
                thr = _drop_threshold(data)
                if new_price <= old_price * (1 - thr / 100.0):
                    dropped_at = _now()
                    drop_event = {"old": int(old_price), "new": int(new_price), "initial": initial_price,
                                  "pct": int(round((old_price - new_price) / old_price * 100)), "at": dropped_at}
                elif new_price > old_price:
                    dropped_at = ""  # цену подняли — лот больше не «упавший»
            data["price_drop_event"] = drop_event

            keep_hash = data.get("image_hash") or existing["image_hash"] or ""
            old_imgs = _parse_json(existing["images"])
            merged_imgs = imgs if len(imgs) >= len(old_imgs) else old_imgs
            # v3.6: главное фото = первое из оставленного набора (раньше могло не совпадать с галереей)
            merged_img_url = (merged_imgs[0] if merged_imgs else "") or image_url
            # v3.6: короткий сниппет из выдачи больше не затирает полное описание, догруженное со страницы
            new_desc = data.get("description") or ""
            old_desc = existing["description"] or ""
            desc = old_desc if (old_desc and len(old_desc) > len(new_desc)) else (new_desc or old_desc)
            nuances_val = detect_nuances(data.get("title") or existing["title"] or "", desc) if desc != new_desc else (data.get("nuances") or [])
            params_val = data.get("params") or existing["params"] or ""
            size_val = data.get("size") or existing["size"] or ""
            brand_val = data.get("brand") or existing["brand"] or ""
            seller_val = data.get("seller") or existing["seller"] or ""
            rating_val = data.get("seller_rating") or existing["seller_rating"] or ""
            deliv_val = 1 if (data.get("has_delivery") or existing["has_delivery"]) else 0
            since_val = data.get("seller_since") or existing["seller_since"] or ""
            reviews_val = _int_or(data.get("seller_reviews"), _int_or(existing["seller_reviews"], -1))
            catalog_val = _int_or(data.get("catalog_photo"), _int_or(existing["catalog_photo"], -1))
            if data.get("image_hash") and existing["image_hash"] and data.get("image_hash") != existing["image_hash"] and data.get("catalog_photo") is None:
                catalog_val = -1  # сменилось главное фото — каталожность пересчитаем
            # Ручной грейд пользователя сохраняем, авто-грейд — обновляем свежей оценкой
            if int(existing["condition_manual"] or 0):
                cond_val = existing["condition_grade"] or ""
            else:
                cond_val = data.get("condition_grade") or existing["condition_grade"] or ""

            score = int(data.get("score") or 0)
            reasons = list(data.get("reasons") or [])
            if prev_price and new_price and new_price < prev_price:
                drop_pct = round((prev_price - new_price) / prev_price * 100)
                score = min(100, score + 12)
                drop_msg = f"📉 Цена снижена: {prev_price} → {new_price} ₽ (-{drop_pct}%)"
                if drop_msg not in reasons:
                    reasons.insert(0, drop_msg)

            conn.execute(
                """
                UPDATE listings
                SET title=?, description=?, params=?, price=?, prev_price=?, condition_grade=?,
                    brand=?, category=?, size=?, url=?, image_url=?, images=?, image_hash=?,
                    location=?, seller=?, seller_rating=?, has_delivery=?, posted_at=?,
                    score=?, reasons=?, nuances=?, filter_id=COALESCE(?, filter_id),
                    deal_type=?, bids=?, fake_risk=?, fat_score=?, clone_count=?, seller_type=?,
                    seller_since=?, seller_reviews=?, catalog_photo=?, updated_at=?,
                    initial_price=?, price_dropped_at=?, price_drop_pct_last=COALESCE(?, price_drop_pct_last)
                WHERE id=?
                """,
                (
                    data.get("title") or existing["title"] or "",
                    desc,
                    params_val,
                    new_price,
                    prev_price,
                    cond_val,
                    brand_val,
                    data.get("category") or existing["category"] or "",
                    size_val,
                    url,
                    merged_img_url,
                    json.dumps(merged_imgs, ensure_ascii=False),
                    keep_hash,
                    data.get("location") or existing["location"] or "",
                    seller_val,
                    rating_val,
                    deliv_val,
                    data.get("posted_at") or existing["posted_at"] or "",
                    score,
                    json.dumps(reasons, ensure_ascii=False),
                    json.dumps(nuances_val, ensure_ascii=False),
                    data.get("filter_id"),
                    data.get("deal_type") or "fixed",
                    int(data.get("bids") or 0),
                    int(data.get("fake_risk") or 0),
                    int(data.get("fat_score") or 0),
                    int(data.get("clone_count") or 1),
                    data.get("seller_type") or existing["seller_type"] or "",
                    since_val,
                    reviews_val,
                    catalog_val,
                    _now(),
                    initial_price,
                    dropped_at,
                    drop_event["pct"] if drop_event else (0 if not dropped_at else None),
                    existing["id"],
                ),
            )
            _apply_v4_fields(conn, int(existing["id"]), data)
            conn.commit()
            return int(existing["id"]), False

        cur = conn.execute(
            """
            INSERT INTO listings
                (filter_id, source, external_id, title, description, params, price, prev_price,
                 target_price, prep_cost, condition_grade, currency, brand, category, size, url,
                 image_url, images, image_hash, location, seller, seller_rating, has_delivery,
                 posted_at, score, reasons, nuances, deal_type, bids, fake_risk, fat_score,
                 clone_count, seller_type, seller_since, seller_reviews, catalog_photo,
                 condition_manual, status, updated_at, initial_price, price_dropped_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'new', ?, ?, '')
            """,
            (
                data.get("filter_id"),
                source,
                ext_id,
                data.get("title", ""),
                data.get("description", ""),
                data.get("params", ""),
                new_price,
                data.get("target_price"),
                data.get("prep_cost"),
                data.get("condition_grade", ""),
                data.get("currency", "RUB"),
                data.get("brand", ""),
                data.get("category", ""),
                data.get("size", ""),
                url,
                image_url,
                json.dumps(imgs, ensure_ascii=False),
                data.get("image_hash", ""),
                data.get("location", ""),
                data.get("seller", ""),
                data.get("seller_rating", ""),
                1 if data.get("has_delivery") else 0,
                data.get("posted_at", ""),
                int(data.get("score") or 0),
                json.dumps(data.get("reasons", []), ensure_ascii=False),
                json.dumps(data.get("nuances", []), ensure_ascii=False),
                data.get("deal_type") or "fixed",
                int(data.get("bids") or 0),
                int(data.get("fake_risk") or 0),
                int(data.get("fat_score") or 0),
                int(data.get("clone_count") or 1),
                data.get("seller_type") or "",
                data.get("seller_since") or "",
                _int_or(data.get("seller_reviews"), -1),
                _int_or(data.get("catalog_photo"), -1),
                _now(),
                new_price,
            ),
        )
        data["price_drop_event"] = None
        _apply_v4_fields(conn, int(cur.lastrowid), data)
        conn.commit()
        return int(cur.lastrowid), True
    finally:
        conn.close()


_V4_INT_FIELDS = ("seller_active_ads", "seller_new_ads", "seller_household",
                  "seller_brand_ads", "seller_cat_ads", "seller_branded_ads")
_V4_TEXT_FIELDS = ("seller_id", "seller_url", "image_sig", "kind", "model_match")  # v5.4: вид вещи и модель


def _apply_v4_fields(conn: sqlite3.Connection, lid: int, data: dict) -> None:
    """v4.0: дописывает новые поля (продавец, сигнатура фото, дубли) — только если они пришли в data."""
    sets, vals = [], []
    for k in _V4_INT_FIELDS:
        v = _int_or(data.get(k), -1)
        if v >= 0:
            sets.append(f"{k}=?")
            vals.append(v)
    for k in _V4_TEXT_FIELDS:
        v = str(data.get(k) or "").strip()
        if v:
            sets.append(f"{k}=?")
            vals.append(v)
    if _int_or(data.get("photo_dupes"), 0) > 0:
        sets.append("photo_dupes=MAX(COALESCE(photo_dupes,0), ?)")
        vals.append(int(data["photo_dupes"]))
    if data.get("deep_fetched"):
        sets.append("deep_fetched=1")
    pc = _int_or(data.get("photo_count"), -1)
    if pc > 0:
        # страница объявления надёжнее выдачи: после догрузки берём её число, иначе — максимум из известных
        sets.append("photo_count=?" if data.get("deep_fetched") else "photo_count=MAX(COALESCE(photo_count,0), ?)")
        vals.append(pc)
    if isinstance(data.get("hunter"), dict):
        h = {k: v for k, v in data["hunter"].items() if k != "enrich"}
        sets.append("hunter_json=?")
        vals.append(json.dumps(h, ensure_ascii=False))
        sets.append("instant_buy=?")
        vals.append(1 if h.get("instant") else 0)
    if isinstance(data.get("vision_local"), dict) and data["vision_local"].get("photos"):
        cur = conn.execute("SELECT vision_json FROM listings WHERE id=?", (lid,)).fetchone()
        vis = parse_vision(cur["vision_json"] if cur else "")
        vis["local"] = data["vision_local"]
        sets.append("vision_json=?")
        vals.append(json.dumps(vis, ensure_ascii=False))
    if sets:
        conn.execute(f"UPDATE listings SET {', '.join(sets)} WHERE id=?", (*vals, lid))


def get_listing(lid: int, commission_pct: float = 7.0) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM listings WHERE id = ?", (lid,)).fetchone()
        return _hydrate_listing(row, commission_pct, _load_cfg()) if row else None
    finally:
        conn.close()


def _is_saved_row(r) -> bool:
    try:
        return bool(r["favorite"]) or (r["status"] or "new") in PROTECTED_STATUSES
    except (IndexError, KeyError):
        return False


def _is_saved(x: dict) -> bool:
    return bool(x.get("favorite")) or (x.get("status") or "new") in PROTECTED_STATUSES


def list_listings(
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
    commission_pct: float = 7.0,
    source: str | None = None,
    fat_only: bool = False,
    deal_type: str | None = None,
    hide_fakes: bool = False,
    ai_verdict: str | None = None,
    size: str | None = None,
    favorite: bool = False,
    trust: str | None = None,
    include_banned: bool = False,
    hunter: str | None = None,
    cred: str | None = None,
    kind: str | None = None,
) -> list[dict]:
    from app import blacklist

    try:
        limit = max(1, min(int(limit or 300), 5000))  # v5.4.1: ?limit=10^9 больше не гидратирует всю базу
    except (TypeError, ValueError):
        limit = 300
    conn = _connect()
    try:
        sql = "SELECT * FROM listings WHERE 1=1"
        params: list = []
        if favorite:
            sql += " AND COALESCE(favorite, 0) = 1"
        if status:
            sql += " AND status = ?"
            params.append(status)
        if category:
            sql += " AND category = ?"
            params.append(category)
        if kind == "model":
            sql += " AND model_match = 'full'"  # v5.4: только точные совпадения с моделью из запроса
        elif kind:
            sql += " AND kind = ?"  # v5.4: вид вещи (куртки / джинсы / очки / аксессуары …)
            params.append(kind)
        if brand:
            sql += " AND brand = ?"
            params.append(brand)
        if source and source != "all":
            srcs = [s.strip() for s in source.split(",") if s.strip() in ALL_SOURCES or s.strip() == "manual"]
            if srcs:
                sql += f" AND COALESCE(NULLIF(source, ''), 'avito') IN ({','.join('?' * len(srcs))})"
                params.extend(srcs)
        if deal_type in ("auction", "fixed"):
            sql += " AND COALESCE(deal_type, 'fixed') = ?"
            params.append(deal_type)
        if filter_id is not None:
            sql += " AND filter_id = ?"
            params.append(filter_id)
        if only_delivery:
            sql += " AND has_delivery = 1"
        if hunter == "instant":
            sql += " AND COALESCE(instant_buy, 0) = 1"
        if only_price_drop:
            sql += " AND prev_price IS NOT NULL AND price < prev_price"
        if fat_only:
            # Предфильтр по сохранённой при скане «жирности»; точная проверка — после гидратации
            sql += " AND fat_score >= 40 AND status NOT IN ('fake', 'skipped', 'sold')"
        if q:
            sql += (" AND (ulower(title) LIKE ? ESCAPE '\\' OR ulower(description) LIKE ? ESCAPE '\\'"
                    " OR ulower(brand) LIKE ? ESCAPE '\\' OR ulower(location) LIKE ? ESCAPE '\\'"
                    " OR ulower(size) LIKE ? ESCAPE '\\' OR ulower(seller) LIKE ? ESCAPE '\\')")
            q_esc = q.strip().lower().replace("ё", "е")
            # v5.4.1: «%» и «_» в поиске — обычные символы («100%», «air_max»), а не шаблоны LIKE
            q_esc = q_esc.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like = f"%{q_esc}%"
            params.extend([like] * 6)

        cfg = _load_cfg()
        # v5.3 📉 подешевевшие на ≥ порог за последние сутки — первыми в ленте (сортировки «по баллу» и «новые»)
        drop_first = sort not in ("price_asc", "price_desc", "fat", "fav", "profit", "fast_sell", "roi")
        cutoff = _drop_cutoff(cfg)
        order = {
            "score": "score DESC, id DESC",
            "price_asc": "CASE WHEN price IS NULL THEN 1 ELSE 0 END, price ASC, id DESC",
            "price_desc": "CASE WHEN price IS NULL THEN 1 ELSE 0 END, price DESC, id DESC",
            "new": "id DESC",
            "fat": "fat_score DESC, score DESC, id DESC",
            "fav": "fav_at DESC, id DESC",
        }.get(sort, "score DESC, id DESC")
        if drop_first:
            order = ("CASE WHEN COALESCE(price_dropped_at, '') >= ? AND prev_price IS NOT NULL AND price < prev_price "
                     "THEN 0 ELSE 1 END, " + order)
            params.append(cutoff)
        sql += f" ORDER BY {order} LIMIT ?"
        # Исправление v3.0: сортировки/фильтры, считаемые в Python, больше не обрезаются на 400 строках
        # v3.6: при включённом «отсеивать реплики» явные реплики скрыты из ленты (видны только фильтром «🔴 ИИ»)
        auto_hide_replicas = bool(cfg.get("replica_ai_enabled", True)) and bool(cfg.get("replica_ai_drop", True))
        # v5.2 🧾 недостоверные (1 фото, приманка ценой, предоплата на карту, противоречия) скрыты из ленты;
        # посмотреть их можно фильтром «🧾 Недостоверные» (cred=bad) или «все» (cred=all)
        auto_hide_unreliable = bool(cfg.get("cred_enabled", True)) and cred not in ("bad", "all")
        size = (size or "").strip()
        banned_any = bool(blacklist.list_entries()) and not include_banned
        needs_python = (bool(min_condition) or fat_only or hide_fakes or bool(ai_verdict) or auto_hide_replicas
                        or bool(size) or bool(trust) or banned_any or bool(hunter) or auto_hide_unreliable
                        or cred in ("bad", "ok", "warn")
                        or sort in ("profit", "fast_sell", "fat", "roi", "hunter"))
        params.append(max(limit, 2000) if needs_python else limit)

        rows = conn.execute(sql, params).fetchall()
        if banned_any:
            # v4.1: ⭐ «На выкуп» не прячем даже у забаненного продавца — пользователь сам его сохранил
            rows = [r for r in rows if _is_saved_row(r) or not blacklist.is_blocked(dict(r))]
        sig = _cfg_signature(cfg)
        out = [_hydrate_listing(r, commission_pct, cfg, cfg_sig=sig) for r in rows]

        # v4.0: фильтр «мой размер» в единой сетке (48 = M, Lacoste 4 = M, 24.5 см = EU 39 …).
        # Лоты без распознанного размера остаются (size_matches → None) — их размер уточняют у продавца.
        if size:
            out = [x for x in out if size_matches(size, x.get("size_norm")) is not False]
        if trust in ("green", "yellow", "red", "unknown"):
            out = [x for x in out if x.get("trust_level") == trust]
        elif trust == "not_red":
            out = [x for x in out if x.get("trust_level") != "red"]

        if min_condition == "new_only":
            out = [x for x in out if x.get("condition_grade") in ("new_tag", "like_new")]
        elif min_condition == "excellent_plus":
            out = [x for x in out if x.get("condition_grade") in ("new_tag", "like_new", "excellent")]
        elif min_condition == "no_nuances":
            out = [x for x in out if x.get("condition_grade") != "fair"]
        if fat_only:
            out = [x for x in out if x.get("is_fat")]
        # v5.0: 🎯 Smart Hunter — ⚡ выкуп / ❄ арбитраж / 💎 опечатки / 🏠 бытовой профиль / 📍 регионы / 🧾 слив
        if hunter in ("arbitrage", "gem", "household", "geo", "sliv", "uninformed", "blind"):
            out = [x for x in out if (x.get("hunter") or {}).get(hunter)]
        if hide_fakes:
            # v3.5/3.6: прячем всё «красное»: вердикт ИИ «явная реплика», стоп-фразы, каталожные фото на хайпе
            # v4.1: кроме сохранённых пользователем (⭐ «На выкуп», Закуп / Слежу / Оригинал) — они не «исчезают» после скана
            out = [x for x in out if _is_saved(x) or (x.get("legit") != "red" and x.get("ai_verdict") != "replica"
                   and not (x.get("fake_level") == "high" and not x.get("ai_verdict")))]
        if cred == "bad":
            out = [x for x in out if x.get("cred_reject")]
        elif cred in ("ok", "warn"):
            out = [x for x in out if x.get("cred_level") == cred]
        elif auto_hide_unreliable and not favorite:
            out = [x for x in out if _is_saved(x) or not x.get("cred_reject")]
        if ai_verdict in ("replica", "check", "original"):
            out = [x for x in out if x.get("ai_verdict") == ai_verdict]
        elif auto_hide_replicas and not favorite:
            # v4.0: копии одного снимка у других продавцов (dup_of) тоже скрыты — в ленте остаётся самый ранний
            out = [x for x in out if _is_saved(x) or (x.get("ai_verdict") != "replica" and not x.get("dup_of"))]

        if sort == "profit":
            out.sort(key=lambda x: (x.get("est_profit") is not None, x.get("est_profit") or -999999), reverse=True)
        elif sort == "roi":
            out.sort(key=lambda x: (x.get("est_roi") is not None, x.get("est_roi") or -999999), reverse=True)
        elif sort == "fast_sell":
            out.sort(key=lambda x: (x.get("sell_days_max") or 99, -(x.get("est_profit") or -999999)))
        elif sort == "fat":
            out.sort(key=lambda x: (x.get("is_fat", False), x.get("fat_score") or 0, x.get("est_profit") or -999999), reverse=True)
        elif sort == "hunter":
            # v5.0: ⚡ сначала, дальше по Enrichment_Score (прибыль × ликвидность + незнающий продавец − риск)
            out.sort(key=lambda x: (bool((x.get("hunter") or {}).get("instant")), (x.get("hunter") or {}).get("enrich") or -999999),
                     reverse=True)
        if drop_first:
            out.sort(key=lambda x: not x.get("price_drop_fresh"))  # стабильная: внутри групп порядок сохраняется

        return out[:limit]
    finally:
        conn.close()


def recompute_assessments(commission_pct: float | None = None) -> int:
    """
    Пересчитывает сохранённые fat_score / fake_risk / seller_type для всех лотов
    (после обновления до v3.0 или смены порогов «Весь жир», комиссии и стоимости пересылки).
    """
    cfg = _load_cfg()
    comm = float(commission_pct if commission_pct is not None else cfg.get("commission_pct", 7.0) or 7.0)
    conn = _connect()
    try:
        rows = conn.execute("SELECT * FROM listings").fetchall()
        updates = []
        for r in rows:
            h = _hydrate_listing(r, comm, cfg)
            updates.append((int(h.get("fat_score") or 0), int(h.get("fake_risk") or 0), h.get("seller_type") or "", r["id"]))
        conn.executemany("UPDATE listings SET fat_score = ?, fake_risk = ?, seller_type = ? WHERE id = ?", updates)
        conn.commit()
        return len(updates)
    finally:
        conn.close()


def refresh_photo_dupes(max_distance: int = 4) -> dict:
    """
    v4.0 (ступень 3): одно и то же фото у РАЗНЫХ продавцов/объявлений по всей базе.
    Каждому лоту пишется photo_dupes = число других продавцов с тем же снимком; у копий (не самой ранней)
    — dup_of = id «оригинала» группы. Копии скрываются из ленты, если включено «отсеивать реплики».

    v5.4.1 ⚡: кандидаты в «корни» ищутся по индексу блоков хэша (принцип Дирихле: при расстоянии ≤ d хотя бы
    один из d+1 блоков совпадает целиком) — вместо сравнения с КАЖДЫМ корнем (O(n²), на 10–20 тыс. лотов —
    секунды после каждого скана). Результат тот же: самый ранний подходящий корень. В базу пишутся только
    изменившиеся строки (раньше — вся таблица дважды за скан).
    """
    conn = _connect()
    try:
        from app.vision import DUPE_GROUP_MAX, informative_hash

        rows = conn.execute("SELECT id, image_hash, seller, source, brand, photo_dupes, dup_of FROM listings").fetchall()
        current = {int(r["id"]): (int(r["photo_dupes"] or 0), r["dup_of"]) for r in rows}
        items = []
        for r in rows:
            hx = r["image_hash"] or ""
            if not hx or not informative_hash(hx) or not _is_hex(hx):
                continue
            items.append((int(r["id"]), int(hx, 16), (r["source"] or "") + ":" + (r["seller"] or "").strip().lower(),
                          (r["brand"] or "").strip().lower()))
        items.sort(key=lambda x: x[0])
        # v4.5: группировка «звездой» вокруг самого раннего лота (без цепочек A≈B≈C≈…, которые склеивали сотни
        # разных фото в одну группу и прятали их из ленты) + только один и тот же бренд
        d = max(0, int(max_distance))
        nblocks = d + 1
        bits = max([64] + [x[1].bit_length() for x in items])
        width = -(-bits // nblocks)
        mask = (1 << width) - 1
        index: dict[tuple[int, int], list[int]] = {}
        root_info: dict[int, tuple[int, str, int]] = {}  # id корня → (хэш, бренд, порядковый номер)
        groups: dict[int, list[tuple[int, str]]] = {}
        for lid, h, seller, brand in items:
            keys = [(bi, (h >> (bi * width)) & mask) for bi in range(nblocks)]
            best = None
            for k in keys:
                for rid in index.get(k, ()):
                    rh, rbrand, order = root_info[rid]
                    if best is not None and order >= best[1]:
                        continue
                    if (h ^ rh).bit_count() <= d and (not brand or not rbrand or brand == rbrand):
                        best = (rid, order)
            if best is not None:
                groups[best[0]].append((lid, seller))
                continue
            root_info[lid] = (h, brand, len(root_info))
            groups[lid] = [(lid, seller)]
            for k in keys:
                index.setdefault(k, []).append(lid)
        desired: dict[int, tuple[int, int | None]] = {}
        hidden = 0
        for root, members in groups.items():
            sellers = {s for _, s in members}
            n_other = len(sellers) - 1
            if n_other <= 0 or len(members) > DUPE_GROUP_MAX:
                # одиночки и «заглушки» (одна картинка у 7+ лотов) — ничего не прячем
                for lid, _ in members:
                    desired[lid] = (max(0, n_other), None)
                continue
            for lid, _s in members:
                is_root = lid == root
                desired[lid] = (n_other, None if is_root else root)
                hidden += 0 if is_root else 1
        updates = []
        for lid, cur in current.items():
            want = desired.get(lid, (0, None))
            if (cur[0], cur[1]) != want:
                updates.append((want[0], want[1], lid))
        if updates:
            conn.executemany("UPDATE listings SET photo_dupes = ?, dup_of = ? WHERE id = ?", updates)
            conn.commit()
        return {"checked": len(items), "groups": sum(1 for m in groups.values() if len({s for _, s in m}) > 1),
                "copies": hidden, "updated": len(updates)}
    finally:
        conn.close()


def _is_hex(s: str) -> bool:
    try:
        int(s, 16)
        return True
    except (TypeError, ValueError):
        return False


def visual_candidates(limit: int = 5000) -> list[dict]:
    """Лоты с pHash/цветовой сигнатурой — для «Подбора по фото»."""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM listings WHERE (image_hash <> '' AND image_hash IS NOT NULL) "
            "OR (image_sig <> '' AND image_sig IS NOT NULL) ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def mark_notified(ids: list[int]) -> None:
    if not ids:
        return
    conn = _connect()
    try:
        conn.executemany("UPDATE listings SET notified_at = ? WHERE id = ?", [(_now(), i) for i in ids])
        conn.commit()
    finally:
        conn.close()


def distinct_feed_brands() -> list[str]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT DISTINCT brand FROM listings WHERE brand <> '' ORDER BY brand ASC"
        ).fetchall()
        return [r["brand"] for r in rows]
    finally:
        conn.close()


def update_listing(lid: int, data: dict) -> bool:
    conn = _connect()
    try:
        allowed = {
            "status", "note", "brand", "category", "size", "price", "prev_price",
            "target_price", "prep_cost", "condition_grade", "title", "description",
            "params", "image_url", "images", "image_hash", "seller", "seller_rating",
            "has_delivery", "nuances", "filter_id", "deal_type", "bids", "location",
            "fake_risk", "fat_score", "seller_type", "seller_since", "seller_reviews", "catalog_photo",
            # v4.0
            "seller_id", "seller_url", "seller_active_ads", "seller_new_ads", "seller_household",
            "image_sig", "photo_dupes", "dup_of", "favorite", "deep_fetched", "notified_at",
        }
        fields = {}
        for k, v in data.items():
            if k in allowed:
                if k in ("images", "nuances") and isinstance(v, list):
                    fields[k] = json.dumps(v, ensure_ascii=False)
                elif k == "has_delivery" and isinstance(v, bool):
                    fields[k] = 1 if v else 0
                elif v is not None or k in ("target_price", "prep_cost"):
                    fields[k] = v
        if not fields:
            return False
        if "favorite" in fields:
            fields["favorite"] = 1 if fields["favorite"] else 0
            fields["fav_at"] = _now() if fields["favorite"] else ""
        if "condition_grade" in data and data.get("condition_grade") is not None:
            # Пользователь сам выставил грейд -> фиксируем как ручной; пустая строка -> снова авто
            fields["condition_manual"] = 1 if (data.get("condition_grade") or "") in CONDITION_GRADES else 0
        fields["updated_at"] = _now()
        sets = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [lid]
        cur = conn.execute(f"UPDATE listings SET {sets} WHERE id = ?", vals)
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def market_floor_rows(brand: str, category: str, days: int = 30, limit: int = 120) -> list[tuple[int, str, str]]:
    """
    v5.0 (Smart Hunter, этап 5): актуальные предложения бренда + категории в базе — [(цена, заголовок, ключ)],
    без «реплик», копий фото, проданных/скрытых, обновлённые за последние `days` дней, самые дешёвые первыми.
    """
    if not brand:
        return []
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT price, title, COALESCE(NULLIF(source, ''), 'avito') || ':' || COALESCE(NULLIF(external_id, ''), url) AS k
            FROM listings
            WHERE brand = ? AND category = ? AND price > 0 AND dup_of IS NULL
              AND status NOT IN ('fake', 'skipped', 'sold') AND COALESCE(fake_risk, 0) < 70
              AND updated_at >= datetime('now', ?)
            ORDER BY price ASC LIMIT ?
            """,
            (brand, category or "", f"-{int(days)} days", int(limit)),
        ).fetchall()
        return [(int(r["price"]), r["title"] or "", r["k"] or "") for r in rows]
    finally:
        conn.close()


def similar_listings(brand: str, category: str = "", kind: str = "", exclude_id=None, exclude_key: str = "",
                     days: int = 60, limit: int = 40) -> list[dict]:
    """
    v5.6 🎯: похожие лоты для ИИ-охотника и «Похожих» — тот же бренд и вид вещи (если вида мало — та же категория),
    без реплик, копий фото, скрытых и проданных, за последние `days` дней. Самые дешёвые первыми.
    """
    if not brand:
        return []
    conn = _connect()
    try:
        base = """
            SELECT id, source, external_id, url, title, price, kind, category
            FROM listings
            WHERE brand = ? AND price > 0 AND dup_of IS NULL
              AND status NOT IN ('fake', 'skipped', 'sold') AND COALESCE(fake_risk, 0) < 70
              AND updated_at >= datetime('now', ?)
        """
        args: list = [brand, f"-{int(days)} days"]
        rows: list = []
        if kind:
            rows = conn.execute(base + " AND kind = ? ORDER BY price ASC LIMIT ?", (*args, kind, int(limit) + 1)).fetchall()
        if len(rows) < 3:
            q, a = base, list(args)
            if category:
                q += " AND category = ?"
                a.append(category)
            rows = conn.execute(q + " ORDER BY price ASC LIMIT ?", (*a, int(limit) + 1)).fetchall()
        out = []
        for r in rows:
            key = f"{r['source'] or 'avito'}:{r['external_id'] or r['url'] or ''}"
            if (exclude_id is not None and r["id"] == exclude_id) or (exclude_key and key == exclude_key):
                continue
            out.append({k: r[k] for k in ("id", "source", "external_id", "url", "title", "price", "kind", "category")})
        return out[: int(limit)]
    finally:
        conn.close()


def attach_market_floors(items: list[dict], cfg: dict | None = None) -> int:
    """
    v5.0 (этап 5): нижняя граница рынка (средняя 5 самых дешёвых того же бренда и вида вещи) → ⚡ Мгновенный выкуп.
    Пишет в лот hunter_floor (dict) и hunter_instant (bool). Возвращает число ⚡.
    """
    from app import hunter
    from app.config import BRAND_EST_RESALE

    hc = hunter.hcfg(cfg)
    if not hc.get("hunter_enabled", True):
        return 0
    cache: dict[tuple[str, str], list] = {}
    n_instant = 0
    for it in items:
        brand, cat = it.get("brand") or "", it.get("category") or ""
        if not brand or cat not in ("clothing", "footwear"):
            continue
        key = (brand, cat)
        if key not in cache:
            try:
                cache[key] = market_floor_rows(brand, cat)
            except Exception:  # noqa: BLE001
                cache[key] = []
        fl = hunter.floor_from_rows(cache[key], it, int(hc["hunter_floor_samples"]), BRAND_EST_RESALE.get(brand))
        info = hunter.instant_check(it, fl, cfg)
        if info:
            it["hunter_floor"] = info
            it["hunter_instant"] = bool(info.get("instant"))
            n_instant += 1 if info.get("instant") else 0
    return n_instant


def purge_part_listings() -> int:
    """
    v4.6: удалить из базы уже сохранённые «детали отдельно» и «не одежду» (бирки, патчи, бегунки, коробки, носки,
    постельное…), которые попали туда до новых фильтров. Избранное не трогаем.
    """
    from app.matcher import non_clothing_title, part_title

    conn = _connect()
    try:
        rows = conn.execute("SELECT id, title FROM listings WHERE COALESCE(favorite, 0) = 0").fetchall()
        ids = [int(r["id"]) for r in rows if part_title(r["title"] or "") or non_clothing_title(r["title"] or "")]
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            conn.execute(f"DELETE FROM listings WHERE id IN ({','.join('?' * len(chunk))})", chunk)
        conn.commit()
        return len(ids)
    finally:
        conn.close()


def delete_listing(lid: int) -> bool:
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM listings WHERE id = ?", (lid,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def delete_listings_by_seller(seller: str, seller_id: str = "") -> int:
    """Удаляет лоты продавца (кроме ⭐ избранного). Ник сравнивается без учёта регистра, в т.ч. кириллица."""
    seller = (seller or "").strip()
    seller_id = (seller_id or "").strip()
    if not seller and not seller_id:
        return 0
    conn = _connect()
    try:
        n = 0
        if seller:
            n += conn.execute(
                "DELETE FROM listings WHERE ulower(TRIM(seller)) = ? AND COALESCE(favorite,0)=0",
                (seller.lower().replace("ё", "е"),),
            ).rowcount
        if seller_id:
            n += conn.execute("DELETE FROM listings WHERE seller_id = ? AND COALESCE(favorite,0)=0", (seller_id,)).rowcount
        conn.commit()
        return n
    finally:
        conn.close()


# v4.1: лоты, которые пользователь сохранил руками — «🗑️ Очистить ленту» их больше не стирает
PROTECTED_STATUSES = ("bought", "watch", "authentic", "sold")


def clear_listings(status: str | None = None, keep_saved: bool = True) -> int:
    """
    Очистка ленты. По умолчанию НЕ трогает ⭐ «На выкуп» (favorite=1) и лоты со статусами
    «🛒 Закуп / 👀 Слежу / ✅ Оригинал / 💸 Продано» — раньше они пропадали вместе с лентой.
    """
    conn = _connect()
    try:
        guard = ""
        params: list = []
        if keep_saved:
            guard = (" AND COALESCE(favorite, 0) = 0 AND COALESCE(status, 'new') NOT IN ("
                     + ",".join("?" * len(PROTECTED_STATUSES)) + ")")
        if status:
            if keep_saved and status in PROTECTED_STATUSES:
                guard = " AND COALESCE(favorite, 0) = 0"  # явная очистка статуса — но ⭐ «На выкуп» не трогаем
            else:
                params.extend(PROTECTED_STATUSES if keep_saved else ())
            cur = conn.execute("DELETE FROM listings WHERE status = ?" + guard, (status, *params))
        else:
            params.extend(PROTECTED_STATUSES if keep_saved else ())
            cur = conn.execute("DELETE FROM listings WHERE 1=1" + guard, params)
        conn.commit()
        _HYDRATE_CACHE.clear()
        return cur.rowcount
    finally:
        conn.close()


def count_saved_listings() -> int:
    """Сколько лотов пользователь сохранил руками (⭐ «На выкуп» или статус Закуп / Слежу / Оригинал / Продано)."""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM listings WHERE COALESCE(favorite, 0) = 1 OR COALESCE(status, 'new') IN ("
            + ",".join("?" * len(PROTECTED_STATUSES)) + ")",
            PROTECTED_STATUSES,
        ).fetchone()
        return int(row["c"])
    finally:
        conn.close()


def count_listings_without_hash() -> int:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM listings WHERE (image_hash IS NULL OR image_hash = '') AND image_url LIKE 'http%'"
        ).fetchone()
        return int(row["c"])
    finally:
        conn.close()


def export_listings_csv(commission_pct: float = 7.0) -> str:
    rows = list_listings(limit=100000, commission_pct=commission_pct)
    buf = io.StringIO()
    buf.write("\ufeff")
    w = csv.writer(buf, delimiter=";")
    w.writerow([
        "ID", "Дата", "Площадка", "Категория", "Бренд", "Размер", "Состояние", "Название",
        "Цена (₽)", "Тип торгов", "Ожид. продажа (₽)", "Вложения (₽)", "Чистая маржа (₽)", "ROI (%)",
        "Прогноз продажи", "Риск подделки (%)", "Весь жир", "Доставка", "Город", "Продавец", "Оценка",
        "Статус", "Заметка", "Ссылка",
    ])
    for r in rows:
        cat_label = "Одежда" if r.get("category") == "clothing" else ("Обувь" if r.get("category") == "footwear" else "")
        w.writerow([
            r["id"],
            r["created_at"],
            r.get("source_label", ""),
            cat_label,
            r["brand"],
            r.get("size", ""),
            r.get("condition_label", ""),
            r["title"],
            r["price"],
            "Аукцион" if r.get("deal_type") == "auction" else "Фикс",
            r.get("calc_target") or "",
            (r.get("total_invested") or r.get("prep_cost") or 0),
            r.get("est_profit") if r.get("est_profit") is not None else "",
            r.get("est_roi") if r.get("est_roi") is not None else "",
            r.get("sell_time_label", ""),
            r.get("fake_risk", 0),
            "🔥" if r.get("is_fat") else "",
            "Да" if r.get("has_delivery") else "Нет",
            r["location"],
            r.get("seller", ""),
            r["score"],
            r["status"],
            r["note"],
            r["url"],
        ])
    return buf.getvalue()


def get_stats(commission_pct: float = 7.0) -> dict:
    conn = _connect()
    try:
        total = conn.execute("SELECT COUNT(*) AS c FROM listings").fetchone()["c"]
        by_status = {
            row["status"]: row["c"]
            for row in conn.execute("SELECT status, COUNT(*) AS c FROM listings GROUP BY status")
        }
        by_category = {
            (row["category"] or "other"): row["c"]
            for row in conn.execute("SELECT category, COUNT(*) AS c FROM listings GROUP BY category")
        }
        top_brands = [
            {"brand": row["brand"], "count": row["c"]}
            for row in conn.execute(
                "SELECT brand, COUNT(*) AS c FROM listings WHERE brand <> '' GROUP BY brand ORDER BY c DESC LIMIT 10"
            )
        ]
        by_source = {
            (row["src"] or "avito"): row["c"]
            for row in conn.execute(
                "SELECT COALESCE(NULLIF(source, ''), 'avito') AS src, COUNT(*) AS c FROM listings GROUP BY src"
            )
        }
        avg_score = conn.execute("SELECT AVG(score) AS s FROM listings").fetchone()["s"] or 0
        cfg = _load_cfg()
        bought_sum = conn.execute(
            "SELECT SUM(price) AS s FROM listings WHERE status IN ('bought', 'sold')"
        ).fetchone()["s"] or 0

        deal_rows = conn.execute(
            "SELECT * FROM listings WHERE status IN ('sold', 'bought')"
        ).fetchall()
        realized_profit = 0
        sold_revenue = 0
        potential_bought_profit = 0
        for dr in deal_rows:
            hyd = _hydrate_listing(dr, commission_pct, cfg)
            prof = hyd.get("est_profit") or 0
            if dr["status"] == "sold":
                sold_revenue += hyd.get("net_payout") or 0
                realized_profit += prof
            elif dr["status"] == "bought":
                potential_bought_profit += prof

        price_drops = conn.execute(
            "SELECT COUNT(*) AS c FROM listings WHERE prev_price IS NOT NULL AND price < prev_price"
        ).fetchone()["c"]

        fat_rows = conn.execute(
            "SELECT * FROM listings WHERE fat_score >= 40 AND status IN ('new', 'watch', 'authentic')"
        ).fetchall()
        fat_items = [h for h in (_hydrate_listing(r, commission_pct, cfg) for r in fat_rows) if h.get("is_fat")]
        fat_by_source: dict[str, int] = {}
        for h in fat_items:
            fat_by_source[h["source"]] = fat_by_source.get(h["source"], 0) + 1

        return {
            "total": total,
            "by_source": by_source,
            "fat_count": len(fat_items),
            "fat_by_source": fat_by_source,
            "fat_profit_sum": sum(int(h.get("est_profit") or 0) for h in fat_items),
            "by_status": by_status,
            "by_category": by_category,
            "top_brands": top_brands,
            "clothing": by_category.get("clothing", 0),
            "footwear": by_category.get("footwear", 0),
            "new_to_review": by_status.get("new", 0),
            "watch_count": by_status.get("watch", 0) + by_status.get("authentic", 0),
            "favorite_count": conn.execute("SELECT COUNT(*) AS c FROM listings WHERE COALESCE(favorite,0)=1").fetchone()["c"],
            "price_drops": price_drops,
            "avg_score": round(avg_score, 1),
            "bought_sum": bought_sum,
            "sold_revenue": sold_revenue,
            "realized_profit": realized_profit,
            "potential_bought_profit": potential_bought_profit,
            "filters": len(list_filters()),
            "enabled_filters": len(list_filters(only_enabled=True)),
        }
    finally:
        conn.close()


def _parse_json(value):
    if not value:
        return []
    if isinstance(value, list):
        return value
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return []


# ---------------------------------------------------------------------------
# v4.3: 👁️ зрение (локальный осмотр фото + ИИ-зрение) и повторное использование догруженных данных
# ---------------------------------------------------------------------------
def parse_vision(value) -> dict:
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    try:
        v = json.loads(value)
        return v if isinstance(v, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def save_vision(lid: int, patch: dict) -> bool:
    """Дописывает в vision_json ключи patch ({"local": ...} и/или {"ai": ...}), остальное сохраняет."""
    conn = _connect()
    try:
        row = conn.execute("SELECT vision_json FROM listings WHERE id=?", (lid,)).fetchone()
        if not row:
            return False
        vis = parse_vision(row["vision_json"])
        for k, v in (patch or {}).items():
            if v is None:
                vis.pop(k, None)
            else:
                vis[k] = v
        conn.execute("UPDATE listings SET vision_json=?, updated_at=? WHERE id=?",
                     (json.dumps(vis, ensure_ascii=False), _now(), lid))
        conn.commit()
        return True
    finally:
        conn.close()


def known_photo_hashes(limit: int = 20000) -> list[tuple]:
    """[(id, image_hash, seller_key, title, "source:external_id")] — для поиска «чужих» фото (тот же снимок у другого продавца)."""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, image_hash, seller_id, seller_url, seller, title, source, external_id FROM listings "
            "WHERE image_hash <> '' AND image_hash IS NOT NULL ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [(r["id"], r["image_hash"], str(r["seller_id"] or r["seller_url"] or r["seller"] or "").strip().lower(),
                 r["title"] or "", f"{r['source'] or 'avito'}:{r['external_id'] or ''}") for r in rows]
    finally:
        conn.close()


_DEEP_REUSE_FIELDS = ("description", "params", "images", "image_url", "seller", "seller_rating", "seller_since",
                      "seller_reviews", "seller_type", "seller_id", "seller_url", "seller_active_ads", "seller_new_ads",
                      "seller_household", "has_delivery", "vision_json", "photo_count", "id")


def deep_fetched_rows(items: list[dict]) -> dict[tuple[str, str], dict]:
    """
    v4.3: для лотов, уже догруженных раньше, — сохранённые полные данные (описание, все фото, продавец, зрение).
    Раньше повторный скан оценивал такие лоты по короткому сниппету выдачи и мог ошибочно выкинуть их как реплику.
    """
    keys = [((it.get("source") or "avito"), str(it.get("external_id") or "")) for it in items if it.get("external_id")]
    if not keys:
        return {}
    conn = _connect()
    try:
        out: dict[tuple[str, str], dict] = {}
        for i in range(0, len(keys), 400):
            ids = [k[1] for k in keys[i:i + 400]]
            rows = conn.execute(
                f"SELECT source, external_id, {', '.join(_DEEP_REUSE_FIELDS)} FROM listings "
                f"WHERE COALESCE(deep_fetched,0)=1 AND external_id IN ({','.join('?' * len(ids))})", ids).fetchall()
            for r in rows:
                d = {k: r[k] for k in _DEEP_REUSE_FIELDS}
                d["images"] = _parse_json(d.get("images"))
                d["vision"] = parse_vision(d.pop("vision_json", ""))
                d["listing_id"] = d.pop("id")
                out[((r["source"] or "avito"), r["external_id"])] = d
        return out
    finally:
        conn.close()
