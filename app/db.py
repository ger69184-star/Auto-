"""
Слой работы с SQLite.
База хранит фильтры (алерты) и найденные объявления (лоты).
"""
import csv
import io
import json
import random
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from app.config import DB_PATH

_SCHEMA = """
CREATE TABLE IF NOT EXISTS filters (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    brands          TEXT DEFAULT '',
    include_keywords TEXT DEFAULT '',
    exclude_keywords TEXT DEFAULT '',
    min_price       INTEGER,
    max_price       INTEGER,
    size            TEXT DEFAULT '',
    region          TEXT DEFAULT '',
    condition       TEXT DEFAULT 'any',   -- any | new | used
    enabled         INTEGER DEFAULT 1,
    last_run_at     TEXT DEFAULT '',
    last_run_found  INTEGER DEFAULT 0,
    created_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS listings (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    filter_id       INTEGER,
    source          TEXT DEFAULT 'avito',   -- avito | manual | demo_stream
    external_id     TEXT DEFAULT '',
    title           TEXT DEFAULT '',
    description     TEXT DEFAULT '',
    price           INTEGER,
    currency        TEXT DEFAULT 'RUB',
    brand           TEXT DEFAULT '',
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
    created_at      TEXT DEFAULT (datetime('now')),
    UNIQUE(source, external_id)
);

CREATE INDEX IF NOT EXISTS idx_listings_status ON listings(status);
CREATE INDEX IF NOT EXISTS idx_listings_filter ON listings(filter_id);
CREATE INDEX IF NOT EXISTS idx_listings_url ON listings(url);
CREATE INDEX IF NOT EXISTS idx_listings_created ON listings(created_at);
"""


def _connect() -> sqlite3.Connection:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_db() -> None:
    conn = _connect()
    try:
        conn.executescript(_SCHEMA)
        # миграции для старых баз
        for col, typ in (
            ("image_hash", "TEXT DEFAULT ''"),
            ("last_run_at", "TEXT DEFAULT ''"),
            ("last_run_found", "INTEGER DEFAULT 0"),
        ):
            try:
                conn.execute(f"ALTER TABLE listings ADD COLUMN {col} {typ}")
            except sqlite3.OperationalError:
                pass
            try:
                conn.execute(f"ALTER TABLE filters ADD COLUMN {col} {typ}")
            except sqlite3.OperationalError:
                pass
        conn.commit()
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------
def insert_filter(data: dict) -> int:
    conn = _connect()
    try:
        cur = conn.execute(
            """
            INSERT INTO filters
                (name, brands, include_keywords, exclude_keywords,
                 min_price, max_price, size, region, condition, enabled)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["name"],
                data.get("brands", ""),
                data.get("include_keywords", ""),
                data.get("exclude_keywords", ""),
                data.get("min_price"),
                data.get("max_price"),
                data.get("size", ""),
                data.get("region", ""),
                data.get("condition", "any"),
                1 if data.get("enabled", True) else 0,
            ),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def list_filters(only_enabled: bool = False) -> list[dict]:
    conn = _connect()
    try:
        sql = "SELECT * FROM filters"
        if only_enabled:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY id DESC"
        rows = conn.execute(sql).fetchall()
        return [dict(r) for r in rows]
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
        fields = {k: v for k, v in data.items() if k in {
            "name", "brands", "include_keywords", "exclude_keywords",
            "min_price", "max_price", "size", "region", "condition", "enabled",
        }}
        if not fields:
            return False
        sets = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values())
        vals.append(fid)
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
def listing_exists(source: str, external_id: str, url: str = "") -> int | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id FROM listings WHERE (source = ? AND external_id = ?) OR url = ? LIMIT 1",
            (source, external_id or "", url or ""),
        ).fetchone()
        return row["id"] if row else None
    finally:
        conn.close()


def upsert_listing(data: dict) -> int:
    """Вставляет лот или обновляет цену/оценку, если уже есть (по source+external_id / url)."""
    conn = _connect()
    try:
        existing = listing_exists(
            data.get("source", "avito"), data.get("external_id", ""), data.get("url", "")
        )
        if existing:
            conn.execute(
                """
                UPDATE listings
                SET title=?, description=?, price=?, brand=?, url=?, image_url=?,
                    image_hash=?, location=?, seller=?, posted_at=?, score=?, reasons=?, filter_id=?
                WHERE id=?
                """,
                (
                    data.get("title", ""),
                    data.get("description", ""),
                    data.get("price"),
                    data.get("brand", ""),
                    data.get("url", ""),
                    data.get("image_url", ""),
                    data.get("image_hash", ""),
                    data.get("location", ""),
                    data.get("seller", ""),
                    data.get("posted_at", ""),
                    data.get("score", 0),
                    json.dumps(data.get("reasons", []), ensure_ascii=False),
                    data.get("filter_id"),
                    existing,
                ),
            )
            conn.commit()
            return existing
        cur = conn.execute(
            """
            INSERT INTO listings
                (filter_id, source, external_id, title, description, price, currency,
                 brand, url, image_url, image_hash, location, seller, posted_at, score, reasons, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new')
            """,
            (
                data.get("filter_id"),
                data.get("source", "avito"),
                data.get("external_id", ""),
                data.get("title", ""),
                data.get("description", ""),
                data.get("price"),
                data.get("currency", "RUB"),
                data.get("brand", ""),
                data.get("url", ""),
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
        return cur.lastrowid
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
    filter_id: int | None = None,
    q: str | None = None,
    sort: str = "score",
    limit: int = 200,
    since: str | None = None,
) -> list[dict]:
    conn = _connect()
    try:
        sql = "SELECT * FROM listings WHERE 1=1"
        params: list = []
        if status:
            sql += " AND status = ?"
            params.append(status)
        if filter_id is not None:
            sql += " AND filter_id = ?"
            params.append(filter_id)
        if q:
            sql += " AND (title LIKE ? OR description LIKE ? OR brand LIKE ?)"
            like = f"%{q}%"
            params.extend([like, like, like])
        if since:
            sql += " AND created_at >= ?"
            params.append(since)
        order = {
            "score": "score DESC, id DESC",
            "price_asc": "price ASC, id DESC",
            "price_desc": "price DESC, id DESC",
            "new": "created_at DESC, id DESC",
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
        allowed = {"status", "note", "brand", "price", "title", "filter_id", "image_hash"}
        fields = {k: v for k, v in data.items() if k in allowed}
        if not fields:
            return False
        sets = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values())
        vals.append(lid)
        cur = conn.execute(f"UPDATE listings SET {sets} WHERE id = ?", vals)
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def count_listings_without_hash() -> int:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM listings WHERE (image_hash IS NULL OR image_hash = '') AND image_url <> ''"
        ).fetchone()
        return row["c"]
    finally:
        conn.close()


def export_listings_csv() -> str:
    rows = list_listings(limit=100000)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "created_at", "title", "brand", "price", "location",
                "url", "score", "status", "note", "filter_id"])
    for r in rows:
        w.writerow([r["id"], r["created_at"], r["title"], r["brand"], r["price"],
                    r["location"], r["url"], r["score"], r["status"], r["note"], r["filter_id"]])
    return buf.getvalue()


def insert_demo_stream_listing() -> int:
    """Генерирует 1–2 synthetic-лота, имитирующих живое поступление (для демо/превью)."""
    brands = ["Stone Island", "Nike", "Adidas", "Canada Goose", "Supreme",
              "CP Company", "The North Face", "Carhartt", "New Balance", "Bape", "Arc'teryx"]
    items = ["куртка", "худи", "джинсы", "пуховик", "сникеры", "толстовка",
             "футболка", "рюкзак", "палатка", "ветровка"]
    cities = ["Москва", "СПб", "Казань", "Екатеринбург", "Новосибирск",
              "Краснодар", "Самара", "Красноярск"]
    sizes = ["S", "M", "L", "XL", "42", "44", "48", "52"]
    n = random.randint(1, 2)
    added = 0
    for _ in range(n):
        brand = random.choice(brands)
        item = random.choice(items)
        price = random.randint(800, 12000)
        title = f"{brand} {item} размер {random.choice(sizes)}"
        ext = f"stream-{int(time.time() * 1000)}-{random.randint(0, 9999)}"
        upsert_listing({
            "source": "demo_stream",
            "external_id": ext,
            "title": title,
            "description": "Авто-поток (демо-симуляция живого поступления).",
            "price": price,
            "brand": brand,
            "url": "",
            "image_url": "",
            "image_hash": "",
            "location": random.choice(cities),
            "seller": "",
            "posted_at": "",
            "score": random.randint(45, 95),
            "reasons": ["демо-поток"],
            "filter_id": None,
        })
        added += 1
    return added


def get_stats() -> dict:
    conn = _connect()
    try:
        total = conn.execute("SELECT COUNT(*) AS c FROM listings").fetchone()["c"]
        by_status = {}
        for row in conn.execute("SELECT status, COUNT(*) AS c FROM listings GROUP BY status"):
            by_status[row["status"]] = row["c"]
        avg_score = conn.execute("SELECT AVG(score) AS s FROM listings").fetchone()["s"] or 0
        total_price = conn.execute(
            "SELECT SUM(price) AS s FROM listings WHERE status='bought'"
        ).fetchone()["s"] or 0
        return {
            "total": total,
            "by_status": by_status,
            "avg_score": round(avg_score, 1),
            "bought_sum": total_price,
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


def seed_demo() -> int:
    """Создаёт демо-лоты с локальными фото (по seed), чтобы сразу потренироваться
    и в проверке подлинности, и в поиске по фото — полностью офлайн."""
    from app import vision

    samples = [
        ("Stone Island", "Куртка Stone Island ломаный камуфляж, размер L",
         "Оригинал, состояние отличное, арт не стирался. Продаю недорого, цена занижена.",
         4500, "Москва", 92, ["Бренд: stone island", "Цена ≤ порога", "Цена значительно ниже порога"]),
        ("Nike", "Nike Air Max 90 белые, новые, размер 42",
         "Кроссовки новые, без коробки. Бренд Nike. Торг у капота.",
         3200, "СПб", 78, ["Бренд: nike", "Цена ≤ порога"]),
        ("Canada Goose", "Пуховик Canada Goose Expedition, M",
         "Подлинник, чек прилагается. Редкая расцветка. Цена ниже рынка.",
         9800, "Екатеринбург", 85, ["Бренд: canada goose", "Цена ≤ порога"]),
        ("Adidas", "Adidas Originals толстовка, S",
         "Б/у, хорошее состояние. Adidas. Копия не интересует, только оригинал.",
         1500, "Казань", 64, ["Бренд: adidas", "Цена ≤ порога"]),
        ("Supreme", "Supreme Box Logo худи (РЕПЛИКА)",
         "Качественная реплика, не оригинал. Дешево отдам.",
         1200, "Новосибирск", 0, ["Стоп-слово: реплика"]),
    ]
    count = 0
    for i, (brand, title, desc, price, loc, score, reasons) in enumerate(samples, start=1):
        img = vision.make_sample_image(i)
        db_hash = vision.phash_bytes(img)
        upsert_listing({
            "source": "manual",
            "external_id": f"demo-{i}",
            "title": title,
            "description": desc,
            "price": price,
            "brand": brand,
            "url": f"https://www.avito.ru/example/{i}",
            "image_url": f"/sample/{i}",
            "image_hash": db_hash,
            "location": loc,
            "seller": f"user{i}",
            "posted_at": _now(),
            "score": score,
            "reasons": reasons,
            "filter_id": None,
        })
        count += 1
    return count
