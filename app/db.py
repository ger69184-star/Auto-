"""
Слой работы с SQLite.
Хранит сохранённые фильтры и реальные объявления с Avito (без каких-либо демо-заглушек).
"""
import csv
import io
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app.config import DB_PATH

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
    item_type        TEXT DEFAULT 'both',  -- both | clothing | footwear
    min_price        INTEGER,
    max_price        INTEGER,
    size             TEXT DEFAULT '',
    region           TEXT DEFAULT 'all',
    condition        TEXT DEFAULT 'any',   -- any | new | used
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
    price           INTEGER,
    currency        TEXT DEFAULT 'RUB',
    brand           TEXT DEFAULT '',
    category        TEXT DEFAULT '',       -- clothing | footwear
    size            TEXT DEFAULT '',
    url             TEXT DEFAULT '',
    image_url       TEXT DEFAULT '',
    image_hash      TEXT DEFAULT '',
    location        TEXT DEFAULT '',
    seller          TEXT DEFAULT '',
    posted_at       TEXT DEFAULT '',
    score           INTEGER DEFAULT 0,
    reasons         TEXT DEFAULT '[]',
    status          TEXT DEFAULT 'new',
    note            TEXT DEFAULT '',
    created_at      TEXT DEFAULT (datetime('now'))
);
"""

_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_listings_status ON listings(status);
CREATE INDEX IF NOT EXISTS idx_listings_category ON listings(category);
CREATE INDEX IF NOT EXISTS idx_listings_filter ON listings(filter_id);
CREATE INDEX IF NOT EXISTS idx_listings_url ON listings(url);
CREATE INDEX IF NOT EXISTS idx_listings_created ON listings(created_at);
"""


def _connect() -> sqlite3.Connection:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def init_db() -> None:
    conn = _connect()
    try:
        conn.executescript(_SCHEMA)
        # Безопасные миграции колонок для существующих баз
        for table, col, typ in (
            ("listings", "image_hash", "TEXT DEFAULT ''"),
            ("listings", "category", "TEXT DEFAULT ''"),
            ("listings", "size", "TEXT DEFAULT ''"),
            ("filters", "item_type", "TEXT DEFAULT 'both'"),
            ("filters", "last_run_at", "TEXT DEFAULT ''"),
            ("filters", "last_run_found", "INTEGER DEFAULT 0"),
        ):
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
            except sqlite3.OperationalError:
                pass

        conn.executescript(_INDEXES)

        # Удаляем старые синтетические демо-записи, если остались с прошлых запусков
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

        # Однократно создаём 2 стартовых реальных фильтра (Одежда + Обувь), если фильтров ещё не было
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
                    "New Balance, Nike, Salomon, Adidas",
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
                 min_price, max_price, size, region, condition, enabled)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            "min_price", "max_price", "size", "region", "condition", "enabled",
        }
        fields = {}
        for k, v in data.items():
            if k in allowed:
                fields[k] = (1 if v else 0) if k == "enabled" and isinstance(v, bool) else v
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
# Listings
# ---------------------------------------------------------------------------
def _find_existing(conn: sqlite3.Connection, source: str, external_id: str, url: str) -> sqlite3.Row | None:
    if external_id:
        row = conn.execute(
            "SELECT id, image_hash FROM listings WHERE source = ? AND external_id = ? LIMIT 1",
            (source, external_id),
        ).fetchone()
        if row:
            return row
    if url:
        row = conn.execute(
            "SELECT id, image_hash FROM listings WHERE url = ? LIMIT 1",
            (url,),
        ).fetchone()
        if row:
            return row
    return None


def upsert_listing(data: dict) -> int:
    """Вставляет объявление или обновляет цену/оценку (сохраняя уже проставленный статус и заметку)."""
    conn = _connect()
    try:
        source = data.get("source", "avito")
        ext_id = str(data.get("external_id") or "").strip()
        url = str(data.get("url") or "").strip()
        existing = _find_existing(conn, source, ext_id, url)
        if existing:
            keep_hash = data.get("image_hash") or existing["image_hash"] or ""
            conn.execute(
                """
                UPDATE listings
                SET title=?, description=?, price=?, brand=?, category=?, size=?,
                    url=?, image_url=?, image_hash=?, location=?, seller=?,
                    posted_at=?, score=?, reasons=?, filter_id=COALESCE(?, filter_id)
                WHERE id=?
                """,
                (
                    data.get("title", ""),
                    data.get("description", ""),
                    data.get("price"),
                    data.get("brand", ""),
                    data.get("category", ""),
                    data.get("size", ""),
                    url,
                    data.get("image_url", ""),
                    keep_hash,
                    data.get("location", ""),
                    data.get("seller", ""),
                    data.get("posted_at", ""),
                    data.get("score", 0),
                    json.dumps(data.get("reasons", []), ensure_ascii=False),
                    data.get("filter_id"),
                    existing["id"],
                ),
            )
            conn.commit()
            return int(existing["id"])

        cur = conn.execute(
            """
            INSERT INTO listings
                (filter_id, source, external_id, title, description, price, currency,
                 brand, category, size, url, image_url, image_hash, location, seller,
                 posted_at, score, reasons, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new')
            """,
            (
                data.get("filter_id"),
                source,
                ext_id,
                data.get("title", ""),
                data.get("description", ""),
                data.get("price"),
                data.get("currency", "RUB"),
                data.get("brand", ""),
                data.get("category", ""),
                data.get("size", ""),
                url,
                data.get("image_url", ""),
                data.get("image_hash", ""),
                data.get("location", ""),
                data.get("seller", ""),
                data.get("posted_at", ""),
                data.get("score", 0),
                json.dumps(data.get("reasons", []), ensure_ascii=False),
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def get_listing(lid: int) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM listings WHERE id = ?", (lid,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["reasons"] = _parse_json(d.get("reasons"))
        return d
    finally:
        conn.close()


def list_listings(
    status: str | None = None,
    category: str | None = None,
    filter_id: int | None = None,
    q: str | None = None,
    sort: str = "score",
    limit: int = 300,
    since: str | None = None,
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
        if filter_id is not None:
            sql += " AND filter_id = ?"
            params.append(filter_id)
        if q:
            sql += " AND (title LIKE ? OR description LIKE ? OR brand LIKE ? OR location LIKE ?)"
            like = f"%{q}%"
            params.extend([like, like, like, like])
        if since:
            sql += " AND created_at >= ?"
            params.append(since)
        order = {
            "score": "score DESC, id DESC",
            "price_asc": "CASE WHEN price IS NULL THEN 1 ELSE 0 END, price ASC, id DESC",
            "price_desc": "CASE WHEN price IS NULL THEN 1 ELSE 0 END, price DESC, id DESC",
            "new": "id DESC",
        }.get(sort, "score DESC, id DESC")
        sql += f" ORDER BY {order} LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["reasons"] = _parse_json(d.get("reasons"))
            out.append(d)
        return out
    finally:
        conn.close()


def update_listing(lid: int, data: dict) -> bool:
    conn = _connect()
    try:
        allowed = {"status", "note", "brand", "category", "size", "price", "title", "filter_id", "image_hash"}
        fields = {k: v for k, v in data.items() if k in allowed and v is not None}
        if not fields:
            return False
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


def export_listings_csv() -> str:
    rows = list_listings(limit=100000)
    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM для корректного открытия кириллицы в Excel на Windows
    w = csv.writer(buf, delimiter=";")
    w.writerow([
        "id", "created_at", "category", "brand", "size", "title",
        "price", "location", "score", "status", "note", "url",
    ])
    for r in rows:
        cat_label = "Одежда" if r.get("category") == "clothing" else ("Обувь" if r.get("category") == "footwear" else "")
        w.writerow([
            r["id"], r["created_at"], cat_label, r["brand"], r.get("size", ""),
            r["title"], r["price"], r["location"], r["score"], r["status"],
            r["note"], r["url"],
        ])
    return buf.getvalue()


def get_stats() -> dict:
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
        avg_score = conn.execute("SELECT AVG(score) AS s FROM listings").fetchone()["s"] or 0
        bought_sum = conn.execute("SELECT SUM(price) AS s FROM listings WHERE status='bought'").fetchone()["s"] or 0
        return {
            "total": total,
            "by_status": by_status,
            "by_category": by_category,
            "clothing": by_category.get("clothing", 0),
            "footwear": by_category.get("footwear", 0),
            "new_to_review": by_status.get("new", 0),
            "avg_score": round(avg_score, 1),
            "bought_sum": bought_sum,
            "filters": len(list_filters()),
            "enabled_filters": len(list_filters(only_enabled=True)),
        }
    finally:
        conn.close()


def _parse_json(value):
    if not value:
        return []
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return []
