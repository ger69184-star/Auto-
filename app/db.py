"""
Слой работы с SQLite (WAL + busy_timeout).
Хранит фильтры, объявления, историю изменения цены, авто-оценку состояния,
точный расчёт чистой маржи с расходами на уход, прогноз срока продажи и журнал сканов.
"""
import csv
import io
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app.config import DB_PATH
from app.matcher import CONDITION_GRADES, assess_condition, evaluate_resale_economics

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
"""


def _connect() -> sqlite3.Connection:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=10000;")
    return conn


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
        )
        for table, col, typ in migrations:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
            except sqlite3.OperationalError:
                pass

        conn.executescript(_INDEXES)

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

        conn.commit()
    finally:
        conn.close()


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
                 min_price, max_price, size, region, condition, only_delivery, enabled)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                1 if data.get("enabled", True) else 0,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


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
            "min_price", "max_price", "size", "region", "condition", "only_delivery", "enabled",
        }
        fields = {}
        for k, v in data.items():
            if k in allowed:
                if k in ("enabled", "only_delivery") and isinstance(v, bool):
                    fields[k] = 1 if v else 0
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
def add_scan_log(entry: dict) -> None:
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO scan_logs
                (mode, query_label, engine, raw_found, junk_filtered, stored,
                 clothing_count, footwear_count, blocked, warning_text)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                1 if entry.get("blocked") else 0,
                entry.get("warning_text", ""),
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
        "image_hash, images, description, params, size, brand, seller, seller_rating, has_delivery"
    )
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
    """Возвращает оценку состояния: ручную (если задана пользователем) или автоматическую."""
    saved_grade = (d.get("condition_grade") or "").strip()
    auto_cond = assess_condition(
        d.get("title") or "",
        d.get("description") or "",
        d.get("params") or "",
        nuances=d.get("nuances") if isinstance(d.get("nuances"), list) else None,
    )
    if saved_grade in CONDITION_GRADES:
        info = dict(CONDITION_GRADES[saved_grade])
        info["grade"] = saved_grade
        if saved_grade == auto_cond["grade"]:
            info["prep_cost"] = auto_cond["prep_cost"]
        return info
    return auto_cond


def _hydrate_listing(row: sqlite3.Row | dict, commission_pct: float = 7.0) -> dict:
    d = dict(row)
    d["reasons"] = _parse_json(d.get("reasons"))
    d["nuances"] = _parse_json(d.get("nuances"))
    imgs = _parse_json(d.get("images"))
    if not imgs and d.get("image_url"):
        imgs = [d["image_url"]]
    d["images"] = imgs
    d["has_delivery"] = bool(d.get("has_delivery"))

    price = d.get("price")
    prev = d.get("prev_price")
    if price and prev and prev > price:
        d["price_drop"] = prev - price
        d["price_drop_pct"] = round((prev - price) / prev * 100)
    else:
        d["price_drop"] = 0
        d["price_drop_pct"] = 0

    cond = _resolve_condition(d)
    d["condition_grade"] = cond["grade"]
    d["condition_score"] = cond["score_10"]
    d["condition_label"] = cond["label"]
    d["condition_short"] = cond["short"]

    econ = evaluate_resale_economics(
        brand=d.get("brand") or "",
        title=d.get("title") or "",
        category=d.get("category") or "",
        size=d.get("size") or "",
        buy_price=price,
        condition=cond,
        has_delivery=d["has_delivery"],
        user_target_price=d.get("target_price"),
        user_prep_cost=d.get("prep_cost"),
        commission_pct=commission_pct,
    )
    d.update(econ)
    return d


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
            if old_price and new_price and new_price != old_price:
                prev_price = old_price

            keep_hash = data.get("image_hash") or existing["image_hash"] or ""
            old_imgs = _parse_json(existing["images"])
            merged_imgs = imgs if len(imgs) >= len(old_imgs) else old_imgs
            merged_img_url = image_url or (merged_imgs[0] if merged_imgs else "")
            desc = data.get("description") or existing["description"] or ""
            params_val = data.get("params") or existing["params"] or ""
            size_val = data.get("size") or existing["size"] or ""
            brand_val = data.get("brand") or existing["brand"] or ""
            seller_val = data.get("seller") or existing["seller"] or ""
            rating_val = data.get("seller_rating") or existing["seller_rating"] or ""
            deliv_val = 1 if (data.get("has_delivery") or existing["has_delivery"]) else 0
            # Сохраняем пользовательский грейд состояния, если он уже был выставлен
            cond_val = existing["condition_grade"] or data.get("condition_grade") or ""

            score = int(data.get("score") or 0)
            reasons = list(data.get("reasons") or [])
            if prev_price and new_price and new_price < prev_price:
                drop_pct = round((prev_price - new_price) / prev_price * 100)
                score = min(100, score + 12)
                drop_msg = f"Цена снижена: {prev_price} → {new_price} ₽ (-{drop_pct}%)"
                if drop_msg not in reasons:
                    reasons.insert(0, drop_msg)

            conn.execute(
                """
                UPDATE listings
                SET title=?, description=?, params=?, price=?, prev_price=?, condition_grade=?,
                    brand=?, category=?, size=?, url=?, image_url=?, images=?, image_hash=?,
                    location=?, seller=?, seller_rating=?, has_delivery=?, posted_at=?,
                    score=?, reasons=?, nuances=?, filter_id=COALESCE(?, filter_id), updated_at=?
                WHERE id=?
                """,
                (
                    data.get("title", ""),
                    desc,
                    params_val,
                    new_price,
                    prev_price,
                    cond_val,
                    brand_val,
                    data.get("category", ""),
                    size_val,
                    url,
                    merged_img_url,
                    json.dumps(merged_imgs, ensure_ascii=False),
                    keep_hash,
                    data.get("location", ""),
                    seller_val,
                    rating_val,
                    deliv_val,
                    data.get("posted_at", ""),
                    score,
                    json.dumps(reasons, ensure_ascii=False),
                    json.dumps(data.get("nuances", []), ensure_ascii=False),
                    data.get("filter_id"),
                    _now(),
                    existing["id"],
                ),
            )
            conn.commit()
            return int(existing["id"]), False

        cur = conn.execute(
            """
            INSERT INTO listings
                (filter_id, source, external_id, title, description, params, price, prev_price,
                 target_price, prep_cost, condition_grade, currency, brand, category, size, url,
                 image_url, images, image_hash, location, seller, seller_rating, has_delivery,
                 posted_at, score, reasons, nuances, status, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?)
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
                _now(),
            ),
        )
        conn.commit()
        return int(cur.lastrowid), True
    finally:
        conn.close()


def get_listing(lid: int, commission_pct: float = 7.0) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM listings WHERE id = ?", (lid,)).fetchone()
        return _hydrate_listing(row, commission_pct) if row else None
    finally:
        conn.close()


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
) -> list[dict]:
    conn = _connect()
    try:
        sql = "SELECT * FROM listings WHERE 1=1"
        params: list = []
        if status:
            sql += " AND status = ?"
            params.append(status)
        if category:
            sql += " AND category = ?"
            params.append(category)
        if brand:
            sql += " AND brand = ?"
            params.append(brand)
        if filter_id is not None:
            sql += " AND filter_id = ?"
            params.append(filter_id)
        if only_delivery:
            sql += " AND has_delivery = 1"
        if only_price_drop:
            sql += " AND prev_price IS NOT NULL AND price < prev_price"
        if q:
            sql += " AND (title LIKE ? OR description LIKE ? OR brand LIKE ? OR location LIKE ? OR size LIKE ?)"
            like = f"%{q}%"
            params.extend([like, like, like, like, like])

        order = {
            "score": "score DESC, id DESC",
            "price_asc": "CASE WHEN price IS NULL THEN 1 ELSE 0 END, price ASC, id DESC",
            "price_desc": "CASE WHEN price IS NULL THEN 1 ELSE 0 END, price DESC, id DESC",
            "new": "id DESC",
        }.get(sort, "score DESC, id DESC")
        sql += f" ORDER BY {order} LIMIT ?"
        params.append(max(limit, 400) if min_condition or sort in ("profit", "fast_sell") else limit)

        rows = conn.execute(sql, params).fetchall()
        out = [_hydrate_listing(r, commission_pct) for r in rows]

        if min_condition == "new_only":
            out = [x for x in out if x.get("condition_grade") in ("new_tag", "like_new")]
        elif min_condition == "excellent_plus":
            out = [x for x in out if x.get("condition_grade") in ("new_tag", "like_new", "excellent")]
        elif min_condition == "no_nuances":
            out = [x for x in out if x.get("condition_grade") != "fair"]

        if sort == "profit":
            out.sort(key=lambda x: (x.get("est_profit") is not None, x.get("est_profit") or -999999), reverse=True)
        elif sort == "fast_sell":
            out.sort(key=lambda x: (x.get("sell_days_max") or 99, -(x.get("est_profit") or -999999)))

        return out[:limit]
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
            "has_delivery", "nuances", "filter_id",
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
        fields["updated_at"] = _now()
        sets = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [lid]
        cur = conn.execute(f"UPDATE listings SET {sets} WHERE id = ?", vals)
        conn.commit()
        return cur.rowcount > 0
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


def delete_listings_by_seller(seller: str) -> int:
    if not seller.strip():
        return 0
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM listings WHERE LOWER(seller) = LOWER(?)", (seller.strip(),))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def clear_listings(status: str | None = None) -> int:
    conn = _connect()
    try:
        if status:
            cur = conn.execute("DELETE FROM listings WHERE status = ?", (status,))
        else:
            cur = conn.execute("DELETE FROM listings")
        conn.commit()
        return cur.rowcount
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
        "ID", "Дата", "Категория", "Бренд", "Размер", "Состояние", "Название",
        "Цена (₽)", "Ожид. продажа (₽)", "Вложения (₽)", "Чистая маржа (₽)", "ROI (%)",
        "Прогноз продажи", "Доставка", "Город", "Продавец", "Оценка", "Статус", "Заметка", "Ссылка Avito",
    ])
    for r in rows:
        cat_label = "Одежда" if r.get("category") == "clothing" else ("Обувь" if r.get("category") == "footwear" else "")
        w.writerow([
            r["id"],
            r["created_at"],
            cat_label,
            r["brand"],
            r.get("size", ""),
            r.get("condition_label", ""),
            r["title"],
            r["price"],
            r.get("calc_target") or "",
            r.get("prep_cost") or 0,
            r.get("est_profit") if r.get("est_profit") is not None else "",
            r.get("est_roi") if r.get("est_roi") is not None else "",
            r.get("sell_time_label", ""),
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
        avg_score = conn.execute("SELECT AVG(score) AS s FROM listings").fetchone()["s"] or 0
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
            hyd = _hydrate_listing(dr, commission_pct)
            prof = hyd.get("est_profit") or 0
            if dr["status"] == "sold":
                sold_revenue += hyd.get("net_payout") or 0
                realized_profit += prof
            elif dr["status"] == "bought":
                potential_bought_profit += prof

        price_drops = conn.execute(
            "SELECT COUNT(*) AS c FROM listings WHERE prev_price IS NOT NULL AND price < prev_price"
        ).fetchone()["c"]

        return {
            "total": total,
            "by_status": by_status,
            "by_category": by_category,
            "top_brands": top_brands,
            "clothing": by_category.get("clothing", 0),
            "footwear": by_category.get("footwear", 0),
            "new_to_review": by_status.get("new", 0),
            "watch_count": by_status.get("watch", 0),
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
