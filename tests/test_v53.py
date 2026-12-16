"""
Тесты Auto-Avito v5.3 «Archive & Smart Drop Edition»:
  * 💎 Архив и Люкс — режим скана archive: ротация строго по пулу из 21 бренда, «народные» запросы принудительно
    (даже при выключенной настройке folk_queries), бренды не вытесняют «народные» и наоборот;
  * 📉 трекер снижения цены — initial_price / prev_price (previous_price) / price_dropped_at, событие при снижении
    ≥ 10 %, пересчёт прибыли, подъём наверх ленты, Telegram-алерт даже без порога прибыли;
  * миграция старой базы (любой версии) на месте — данные сохраняются, повторный запуск ничего не ломает;
  * ⚖️ «Охотник» — частник с бытовым профилем, аккаунтом > 1 года и домашними фото не понижается до 🟡;
  * 👁 Слепая охота — разбор ответа модели, отбор кандидатов, находки в ленте с бейджем;
  * 🔥 пик-тайм снайпера — 30–45 с с Пт 16:00 до Вс 23:59, 180–300 с в будни, ночью — как раньше.
"""
import json
import logging
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from app import (avito, blind_hunt, common, config, db, fetcher, hunter, matcher, peak_time, replica_ai, scanner,
                 scheduler, settings, telegram)

logging.disable(logging.CRITICAL)
THREE = ["https://img/1.jpg", "https://img/2.jpg", "https://img/3.jpg"]


def _item(title="Куртка Stone Island", desc="Носил сезон, состояние отличное", price=9000, eid="100", **kw):
    x = {"source": "avito", "external_id": eid, "title": title, "description": desc, "params": "",
         "price": price, "url": f"https://www.avito.ru/moskva/odezhda/x_{eid}", "images": list(THREE),
         "seller": "Иван", "location": "Москва", "has_delivery": True}
    x.update(kw)
    x["image_url"] = x["images"][0] if x["images"] else ""
    common.enrich_item(x)
    return x


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.base = base
        self.patches = [
            patch.object(db, "DB_PATH", base / "test.db"),
            patch.object(settings, "SETTINGS_PATH", base / "settings.json"),
            patch.object(config, "COOKIES_PATH", base / "cookies.json"),
            patch.object(fetcher, "COOKIES_PATH", base / "cookies.json"),
        ]
        for p in self.patches:
            p.start()
        db.init_db()
        settings.save_settings({"photo_check_scan": False, "deep_fetch": False, "tg_enabled": False,
                                "vision_local": False})
        hunter.reset_cfg_cache()
        scheduler.pipeline_reset()
        blind_hunt.reset_cache()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()


# ---------------------------------------------------------------------------
# 💎 Архив и Люкс
# ---------------------------------------------------------------------------
class ArchiveLuxTests(Base):
    def test_pool_has_all_brands_from_spec(self):
        pool = config.ARCHIVE_LUX_QUERIES
        self.assertEqual(len(pool), 21)
        for b in ("Rick Owens", "DRKSHDW", "Raf Simons", "Maison Margiela", "MM6", "Balenciaga", "Vetements",
                  "Undercover", "Number Nine", "Yohji Yamamoto", "Comme des Garcons", "Stone Island", "C.P. Company",
                  "Arc'teryx", "Acne Studios", "Our Legacy", "Martine Rose", "Enfants Riches Deprimes", "Lanvin",
                  "Givenchy", "Marcelo Burlon"):
            self.assertIn(b, pool)
        # бренды пула распознаются детектором — лоты получают бренд и рыночную оценку
        for q in pool:
            self.assertTrue(matcher.detect_brand(q), q)
        for fq in ("кофта с компасом", "кофта с очками", "кроссовки таби", "худи с крыльями", "штаны карго авангард"):
            self.assertIn(fq, config.ARCHIVE_FOLK_QUERIES)

    def test_rotation_covers_whole_pool_and_stays_inside(self):
        seen = set()
        for step in range(8):
            brands, folk = scanner.archive_pick(step)
            self.assertEqual(len(brands), config.ARCHIVE_BRANDS_PER_SCAN)
            self.assertEqual(len(folk), config.ARCHIVE_FOLK_PER_SCAN)
            self.assertTrue(set(brands) <= set(config.ARCHIVE_LUX_QUERIES))
            self.assertTrue(set(folk) <= set(config.ARCHIVE_FOLK_QUERIES))
            seen.update(brands)
        self.assertEqual(seen, set(config.ARCHIVE_LUX_QUERIES))
        # mass-market ротация (Lacoste, Fila …) в режим не попадает
        self.assertNotIn("Lacoste свитер", seen)

    def test_effective_query_ignores_user_query(self):
        with patch.object(scanner, "_archive_step", return_value=0):
            q = scanner.effective_query({"query": "Lacoste, Fila"}, "archive")
        self.assertNotIn("Lacoste", q)
        self.assertEqual(q.split(", "), config.ARCHIVE_LUX_QUERIES[:config.ARCHIVE_BRANDS_PER_SCAN])

    def test_folk_forced_even_when_setting_off(self):
        settings.save_settings({"folk_queries": False})
        brands, folk = scanner.archive_pick(0)
        qs = avito._plan_queries(", ".join(brands), "both", forced_extra=folk)
        self.assertEqual(len(qs), 6)
        for b in brands:
            self.assertIn(b, qs)
        for f in folk:
            self.assertIn(f, qs)
        # без forced_extra при выключенной настройке народных запросов нет
        self.assertFalse(set(folk) & set(avito._plan_queries(", ".join(brands), "both")))

    def test_forced_folk_not_pushed_out_by_cyrillic_expansion(self):
        brands, folk = scanner.archive_pick(2)
        qs = avito._plan_queries(", ".join(brands), "both", expand_cyrillic=True, forced_extra=folk)
        for f in folk:
            self.assertIn(f, qs)
        self.assertLessEqual(len(qs), 6)

    def test_scan_marketplaces_archive_mode(self):
        calls = []

        def fake_pipeline(**kw):
            calls.append(kw)
            return {"items": [], "raw_found": 0, "junk_filtered": 0, "engine": "http", "blocked": False, "warnings": []}

        with patch("app.avito.scan_avito_pipeline", side_effect=fake_pipeline), \
                patch("app.avito.advance_rotation", return_value=1), patch.object(scanner, "_archive_step", return_value=1):
            res = scanner.scan_marketplaces({"query": "Lacoste"}, ["avito"], "archive")
        self.assertEqual(res["mode"], "archive")
        kw = calls[0]
        brands, folk = scanner.archive_pick(1)
        self.assertEqual(kw["query"], ", ".join(brands))
        self.assertEqual(kw["forced_extra"], folk)
        self.assertFalse(kw["expand_cyrillic"])
        self.assertIn(folk[0], res["query_used"])

    def test_tabi_slang_detects_margiela_but_not_socks_alone(self):
        self.assertIn(("Maison Margiela", "«кроссовки таби»"), matcher.detect_slang("Кроссовки таби черные 41"))
        self.assertFalse([s for s in matcher.detect_slang("носки таби") if s[0] == "Maison Margiela"])

    def test_manual_scan_archive_filter_has_no_brand_penalty(self):
        captured = {}

        def fake_store(items, f, deep_limit=None):
            captured.update(f)
            return 0, 0, 0, 0, 0, {}, 0

        fake = {"items": [], "raw_found": 0, "junk_filtered": 0, "engine": "http", "blocked": False, "warnings": [],
                "by_source": {}, "sources": ["avito"], "query_used": "Rick Owens"}
        import asyncio

        with patch.object(scheduler, "scan_marketplaces", return_value=fake), \
                patch.object(scheduler, "store_items_for_filter", side_effect=fake_store):
            res = asyncio.run(scheduler.run_manual_scan({"query": "Lacoste", "mode": "archive", "sources": ["avito"]}))
        self.assertEqual(captured["brands"], "")
        self.assertEqual(res["query_used"], "Rick Owens")


# ---------------------------------------------------------------------------
# 📉 Трекер снижения цены
# ---------------------------------------------------------------------------
class PriceDropTests(Base):
    def test_columns_exist(self):
        conn = sqlite3.connect(db.DB_PATH)
        cols = db.table_columns(conn, "listings")
        conn.close()
        for c in ("initial_price", "prev_price", "price_dropped_at", "price_drop_pct_last"):
            self.assertIn(c, cols)

    def test_initial_price_kept_and_drop_event(self):
        lid, new = db.upsert_listing(_item(price=10000, eid="1"))
        self.assertTrue(new)
        row = db.get_listing(lid)
        self.assertEqual(row["initial_price"], 10000)
        self.assertEqual(row["price_dropped_at"], "")
        # снижение на 5 % — не событие
        it = _item(price=9500, eid="1")
        db.upsert_listing(it)
        self.assertIsNone(it["price_drop_event"])
        self.assertFalse(db.get_listing(lid)["price_drop_fresh"])
        # снижение ещё на 15 % относительно прошлой цены — событие
        it = _item(price=8000, eid="1")
        db.upsert_listing(it)
        ev = it["price_drop_event"]
        self.assertEqual((ev["old"], ev["new"], ev["pct"], ev["initial"]), (9500, 8000, 16, 10000))
        row = db.get_listing(lid)
        self.assertEqual(row["initial_price"], 10000)
        self.assertEqual(row["prev_price"], 9500)
        self.assertEqual(row["previous_price"], 9500)
        self.assertTrue(row["price_dropped_at"])
        self.assertTrue(row["price_drop_fresh"])
        self.assertEqual(row["price_drop_pct"], 16)
        self.assertEqual(row["price_drop_total_pct"], 20)

    def test_exact_threshold_and_price_raise(self):
        lid, _ = db.upsert_listing(_item(price=10000, eid="2"))
        it = _item(price=9000, eid="2")  # ровно −10 %
        db.upsert_listing(it)
        self.assertIsNotNone(it["price_drop_event"])
        it = _item(price=9900, eid="2")  # подняли — больше не «упавший»
        db.upsert_listing(it)
        self.assertIsNone(it["price_drop_event"])
        self.assertEqual(db.get_listing(lid)["price_dropped_at"], "")

    def test_threshold_from_settings(self):
        settings.save_settings({"price_drop_pct": 25})
        db.upsert_listing(_item(price=10000, eid="3"))
        it = _item(price=8000, eid="3")
        db.upsert_listing(it)
        self.assertIsNone(it["price_drop_event"])

    def test_fresh_drop_goes_to_top_of_feed(self):
        a, _ = db.upsert_listing({**_item(price=9000, eid="10"), "score": 95})
        b, _ = db.upsert_listing({**_item(price=10000, eid="11", title="Куртка Stone Island Ghost"), "score": 40})
        db.upsert_listing({**_item(price=8000, eid="11", title="Куртка Stone Island Ghost"), "score": 40})
        ids = [x["id"] for x in db.list_listings(sort="score")]
        self.assertEqual(ids[0], b)
        self.assertIn(a, ids)
        ids_new = [x["id"] for x in db.list_listings(sort="new")]
        self.assertEqual(ids_new[0], b)
        # сортировка по цене — без подъёма
        ids_price = [x["id"] for x in db.list_listings(sort="price_desc")]
        self.assertEqual(ids_price[0], a)
        # «свежесть» истекает
        conn = sqlite3.connect(db.DB_PATH)
        conn.execute("UPDATE listings SET price_dropped_at='2020-01-01 00:00:00' WHERE id=?", (b,))
        conn.commit()
        conn.close()
        ids = [x["id"] for x in db.list_listings(sort="score")]
        self.assertEqual(ids[0], a)

    def test_store_pipeline_recomputes_profit_and_notifies(self):
        settings.save_settings({"tg_enabled": True, "tg_token": "t", "tg_chat_id": "1", "tg_min_profit": 999999})
        it1 = _item(price=14000, eid="20", desc="Носил сезон, состояние отличное. Размер L")
        scheduler.store_items_for_filter([it1], {"id": None, "brands": "", "item_type": "both"})
        old = db.list_listings()[0]
        sent = []

        def fake_call(token, method, payload, timeout=12):
            sent.append((method, payload))
            return {"ok": True}

        with patch.object(telegram, "_call", side_effect=fake_call):
            it2 = _item(price=9000, eid="20", desc="Носил сезон, состояние отличное. Размер L")
            scheduler.store_items_for_filter([it2], {"id": None, "brands": "", "item_type": "both"})
        new = db.get_listing(old["id"])
        self.assertEqual(new["price"], 9000)
        if old.get("est_profit") is not None:
            self.assertGreater(new["est_profit"], old["est_profit"])
        drops = [p for m, p in sent if "Цена упала" in (p.get("caption") or p.get("text") or "")]
        self.assertEqual(len(drops), 1, sent)
        self.assertIn("−36%", drops[0].get("caption") or drops[0].get("text"))
        rep = scheduler.pipeline_report(0)
        self.assertEqual(rep["price_drops"], 1)
        self.assertEqual(rep["drop_notified"], 1)

    def test_drop_alert_skips_replicas_and_respects_toggle(self):
        cfg = {"tg_enabled": True, "tg_token": "t", "tg_chat_id": "1", "price_drop_tg": True}
        base = {"price_drop": 2000, "price_dropped_at": "2026-12-01 10:00:00", "status": "new"}
        self.assertTrue(telegram.drop_qualifies(base, cfg))
        self.assertFalse(telegram.drop_qualifies({**base, "ai_verdict": "replica"}, cfg))
        self.assertFalse(telegram.drop_qualifies({**base, "cred_reject": True}, cfg))
        self.assertFalse(telegram.drop_qualifies({**base, "legit": "red"}, cfg))
        self.assertFalse(telegram.drop_qualifies(base, {**cfg, "price_drop_tg": False}))
        # уже уведомлённый раньше лот при новом снижении — снова шлём (порог прибыли не проверяется)
        self.assertTrue(telegram.drop_qualifies({**base, "notified_at": "2026-11-30", "est_profit": 100}, cfg))

    def test_drop_message(self):
        text, markup = telegram.build_drop_message({"title": "Куртка <b>", "prev_price": 10000, "price": 8000,
                                                    "price_drop_pct": 20, "initial_price": 12000, "est_profit": 3500,
                                                    "est_roi": 40, "url": "https://www.avito.ru/x"})
        self.assertIn("−20%", text)
        self.assertIn("&lt;b&gt;", text)
        self.assertIn("12 000", text)
        self.assertIn("−33%", text)
        self.assertEqual(markup["inline_keyboard"][0][0]["url"], "https://www.avito.ru/x")


# ---------------------------------------------------------------------------
# Миграция старой базы
# ---------------------------------------------------------------------------
class MigrationTests(Base):
    OLD_SCHEMA = """
    CREATE TABLE filters (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, enabled INTEGER DEFAULT 1,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE listings (id INTEGER PRIMARY KEY AUTOINCREMENT, filter_id INTEGER, title TEXT, price INTEGER,
        url TEXT, status TEXT DEFAULT 'new', created_at TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE scan_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    """

    def _old_db(self, path):
        conn = sqlite3.connect(path)
        conn.executescript(self.OLD_SCHEMA)
        conn.execute("INSERT INTO listings (title, price, url, status) VALUES ('Куртка Stone Island', 12000, "
                     "'https://www.avito.ru/moskva/odezhda/kurtka_777', 'buy')")
        conn.execute("INSERT INTO meta (key, value) VALUES ('starter_filters_v1', '1')")
        conn.commit()
        conn.close()

    def test_old_db_upgraded_in_place(self):
        path = self.base / "old.db"
        self._old_db(path)
        with patch.object(db, "DB_PATH", path):
            db.init_db()
            db.init_db()  # повторный запуск (второй старт start.bat) — без ошибок
            conn = sqlite3.connect(path)
            cols = db.table_columns(conn, "listings")
            conn.close()
            for c in ("initial_price", "price_dropped_at", "prev_price", "photo_count", "hunter_json", "source"):
                self.assertIn(c, cols)
            rows = db.list_listings(cred="all", include_banned=True)
            self.assertEqual(len(rows), 1)
            old = rows[0]
            self.assertEqual(old["status"], "buy")
            self.assertEqual(old["initial_price"], 12000)
            self.assertEqual(old["source"], "avito")
            # повторный парсинг старого лота по URL — снижение цены отслеживается
            it = _item(price=9000, eid="", url="https://www.avito.ru/moskva/odezhda/kurtka_777")
            it["external_id"] = ""
            lid, is_new = db.upsert_listing(it)
            self.assertFalse(is_new)
            self.assertEqual(lid, old["id"])
            self.assertIsNotNone(it["price_drop_event"])
            got = db.get_listing(lid)
            self.assertEqual(got["status"], "buy")  # статус пользователя не затёрт
            self.assertEqual((got["initial_price"], got["prev_price"], got["price"]), (12000, 12000, 9000))

    def test_v52_db_with_data(self):
        """База 5.2 (без колонок 5.3) с лотами, в т.ч. со старым снижением цены."""
        path = self.base / "v52.db"
        with patch.object(db, "DB_PATH", path):
            db.init_db()
            lid, _ = db.upsert_listing(_item(price=10000, eid="5"))
            db.upsert_listing(_item(price=9500, eid="5"))
            conn = sqlite3.connect(path)
            try:
                for c in ("initial_price", "price_dropped_at", "price_drop_pct_last"):
                    conn.execute("DROP INDEX IF EXISTS idx_listings_dropped")
                    conn.execute(f"ALTER TABLE listings DROP COLUMN {c}")
                conn.commit()
            except sqlite3.OperationalError:
                conn.close()
                self.skipTest("SQLite без DROP COLUMN")
            conn.close()
            db.init_db()
            got = db.get_listing(lid)
            self.assertEqual(got["initial_price"], 10000)  # из prev_price
            self.assertEqual(got["price"], 9500)
            self.assertEqual(got["price_dropped_at"], "")


# ---------------------------------------------------------------------------
# ⚖️ «Охотник»
# ---------------------------------------------------------------------------
def _private(**kw):
    x = {"source": "avito", "external_id": "1", "title": "Свитшот Stone Island", "description": "Размер L",
         "price": 3500, "url": "https://www.avito.ru/x_1", "images": list(THREE), "seller": "Иван",
         "location": "Тверь", "has_delivery": True, "seller_since": "2023-05", "seller_household": 4,
         "seller_branded_ads": 1, "catalog_photo": 0, "photo_dupes": 1, "clone_count": 2, "seller_rating": "3.9",
         "seller_reviews": 3}
    x.update(kw)
    x["image_url"] = x["images"][0]
    common.enrich_item(x)
    return x


class HunterStrictnessTests(Base):
    def test_setting_accepts_hunter(self):
        self.assertEqual(settings.save_settings({"replica_ai_strictness": "hunter"})["replica_ai_strictness"], "hunter")
        self.assertEqual(settings.save_settings({"replica_ai_strictness": "bogus"})["replica_ai_strictness"], "max")
        self.assertIn("hunter", replica_ai.STRICTNESS_LEVELS)

    def test_private_seller_detection(self):
        f = replica_ai.hunter_private_seller
        self.assertTrue(f({"seller_household": 3}, {}, 24, 0, {}))
        self.assertTrue(f({}, {"household_profile": True}, 13, None, {"live": 3, "studio": 0}))
        self.assertFalse(f({"seller_household": 3}, {}, 11, 0, {}))           # аккаунт < 1 года
        self.assertFalse(f({"seller_household": 0}, {}, 24, 0, {}))           # нет бытового профиля
        self.assertFalse(f({"seller_household": 3}, {}, 24, 1, {}))           # каталожные фото
        self.assertFalse(f({"seller_household": 3}, {}, 24, None, {"live": 1, "studio": 3}))
        self.assertFalse(f({"seller_household": 3}, {"reseller_profile": True}, 24, 0, {}))
        self.assertFalse(f({"seller_household": 3}, {}, None, 0, {}))

    def test_hunter_is_softer_than_max(self):
        it = _private(seller_household=0)
        mx = matcher.full_assessment(dict(it), cfg={"replica_ai_strictness": "max"})
        hu = matcher.full_assessment(dict(it), cfg={"replica_ai_strictness": "hunter"})
        self.assertEqual(mx["ai"]["verdict"], "check")
        self.assertEqual(hu["ai"]["verdict"], "original")
        self.assertEqual(hu["legit"]["light"], "green")

    def test_home_photo_weight_boosted(self):
        it = _private()
        mx = replica_ai.analyze(dict(it), cfg={"replica_ai_strictness": "max"}, brand="Stone Island", category="clothing")
        hu = replica_ai.analyze(dict(it), cfg={"replica_ai_strictness": "hunter"}, brand="Stone Island", category="clothing")
        w = lambda r: min(x["weight"] for x in r["reasons"] if "домашние фото" in x["text"])  # noqa: E731
        self.assertAlmostEqual(w(hu), w(mx) * replica_ai.HUNTER_HOME_PHOTO_MULT, places=1)
        self.assertTrue(hu["private_ok"])
        self.assertIn("private_ok", [t["id"] for t in hu["tags"]])

    def test_private_seller_not_downgraded_without_receipt(self):
        # жёсткие пороги: без правила «Охотника» любой хайп ушёл бы в 🟡
        it = _private()
        with patch.dict(replica_ai.STRICTNESS_LEVELS, {"hunter": (0.99, 0.01)}):
            r = replica_ai.analyze(dict(it), cfg={"replica_ai_strictness": "hunter"}, brand="Stone Island",
                                   category="clothing")
            self.assertEqual(r["verdict"], "original")
            young = replica_ai.analyze(dict(_private(seller_since="2026-06")), cfg={"replica_ai_strictness": "hunter"},
                                       brand="Stone Island", category="clothing")
            self.assertEqual(young["verdict"], "check")

    def test_real_replica_still_red_in_hunter(self):
        it = _private(description="Реплика 1:1, люкс качество", price=2500)
        r = replica_ai.analyze(dict(it), cfg={"replica_ai_strictness": "hunter"}, brand="Stone Island", category="clothing")
        self.assertEqual(r["verdict"], "replica")


# ---------------------------------------------------------------------------
# 👁 Слепая охота
# ---------------------------------------------------------------------------
class BlindHuntTests(Base):
    def test_defaults(self):
        s = settings.load_settings()
        self.assertFalse(s["blind_hunt_enabled"])
        self.assertEqual(s["blind_max_price"], 6000)
        self.assertEqual(blind_hunt.queries(s), config.BLIND_HUNT_QUERIES)
        self.assertIn("Определи, является ли вещь на фото дизайнерским архивом", blind_hunt.BLIND_PROMPT)

    def test_parse_answer(self):
        r = blind_hunt.parse_answer('{"answer": "ДА", "brand": "Rick Owens", "style": "авангард", "confidence": 80}')
        self.assertEqual((r["yes"], r["brand"], r["confidence"]), (True, "Rick Owens", 80))
        self.assertFalse(blind_hunt.parse_answer('{"answer": "НЕТ", "brand": ""}')["yes"])
        self.assertTrue(blind_hunt.parse_answer("ДА, похоже на Yohji Yamamoto — объёмный крой")["yes"])
        self.assertFalse(blind_hunt.parse_answer("Нет, масс-маркет")["yes"])
        self.assertFalse(blind_hunt.parse_answer("")["yes"])
        self.assertFalse(blind_hunt.parse_answer("Данных мало")["yes"])  # «Да» внутри слова — не ответ
        self.assertEqual(blind_hunt.guess_label({"brand": "Rick Owens", "style": "DRKSHDW"}), "Rick Owens — DRKSHDW")

    def test_candidates(self):
        a = _item(title="Худи оверсайз плотное черное", desc="Носил пару раз", price=3000, eid="b1")
        b = _item(title="Худи Stone Island", price=3000, eid="b2")                     # бренд есть — не «слепая»
        c = _item(title="Худи оверсайз плотное", price=9000, eid="b3")                 # выше потолка
        d = _item(title="Худи оверсайз плотное серое", price=2000, eid="b4", images=THREE[:1])  # 1 фото
        got = blind_hunt.candidates([a, b, c, d], {"blind_max_price": 6000})
        self.assertEqual([x["external_id"] for x in got], ["b1"])

    def test_judge_and_store_in_feed(self):
        a = _item(title="Худи оверсайз плотное черное", desc="Носил пару раз, отдам", price=3000, eid="b10")
        b = _item(title="Джинсы клеш черные", desc="Носил пару раз", price=2500, eid="b11")
        answers = iter(['{"answer":"ДА","brand":"Rick Owens","style":"DRKSHDW","confidence":82}',
                        '{"answer":"НЕТ","brand":"","confidence":10}'])
        with patch("app.vision_ai._download", return_value=[(0, "b64")]), \
                patch("app.vision_ai.call_model", side_effect=lambda *a, **k: next(answers)):
            found, st = blind_hunt.judge([a, b], {"vision_ai_base_url": "x", "vision_ai_model": "m"})
        self.assertEqual([x["external_id"] for x in found], ["b10"])
        self.assertEqual((st["asked"], st["yes"]), (2, 1))
        stored, *_ = scheduler.store_items_for_filter(found, {"id": None, "brands": "", "item_type": "both",
                                                              "max_price": 6000})
        self.assertEqual(stored, 1)
        feed = db.list_listings(hunter="blind")
        self.assertEqual(len(feed), 1)
        self.assertEqual(feed[0]["hunter"]["blind"], "Rick Owens — DRKSHDW")
        self.assertTrue(any("👁 Находка ИИ" in r for r in feed[0]["reasons"]))
        # повторно тот же лот модели не отправляется (кэш)
        self.assertEqual(blind_hunt.candidates([a], {}), [])

    def test_errors_stop_early(self):
        items = [_item(title=f"Худи оверсайз плотное {i}", price=3000, eid=f"e{i}") for i in range(6)]
        with patch("app.vision_ai._download", return_value=[(0, "b64")]), \
                patch("app.vision_ai.call_model", side_effect=RuntimeError("сервер недоступен")):
            found, st = blind_hunt.judge(items, {})
        self.assertEqual(found, [])
        self.assertEqual(st["asked"], 3)
        self.assertIn("недоступен", st["last_error"])

    def test_run_requires_vision(self):
        import asyncio

        res = asyncio.run(scheduler.run_blind_hunt(settings.load_settings()))
        self.assertTrue(res["skipped"])
        self.assertIn("ИИ-зрение", res["message"])

    def test_run_blind_hunt_flow(self):
        import asyncio

        cfg = settings.save_settings({"vision_ai_enabled": True, "vision_ai_base_url": "http://localhost:11434",
                                      "vision_ai_model": "qwen3-vl:8b"})
        a = _item(title="Куртка мембрана черная", desc="Носил сезон", price=4000, eid="r1")
        calls = {}

        def fake_pipeline(**kw):
            calls.update(kw)
            return {"items": [a], "raw_found": 1, "junk_filtered": 0, "engine": "http", "blocked": False, "warnings": []}

        with patch("app.avito.scan_avito_pipeline", side_effect=fake_pipeline), \
                patch("app.youla.scan_youla", return_value={"items": [], "raw_found": 0, "warnings": []}), \
                patch("app.hunt_ai._http", return_value=""), \
                patch("app.ollama_setup.blind_ready", return_value=(True, "")), \
                patch("app.vision_ai._download", return_value=[(0, "b64")]), \
                patch("app.vision_ai.call_model", return_value='{"answer":"ДА","brand":"Arc\'teryx Veilance","confidence":77}'):
            res = asyncio.run(scheduler.run_blind_hunt(cfg))
        self.assertEqual(calls["sort_avito"], "date")  # s=104
        self.assertEqual(calls["max_price"], 6000)
        self.assertEqual(calls["query"], ", ".join(config.BLIND_HUNT_QUERIES))
        self.assertEqual((res["candidates"], res["yes"], res["stored"]), (1, 1, 1))
        self.assertFalse(scheduler.STATE["running"])
        self.assertEqual(avito._build_avito_search_url("all", "куртка мембрана", "date", 1, None, 6000).count("s=104"), 1)


# ---------------------------------------------------------------------------
# 🔥 Пик-тайм снайпера
# ---------------------------------------------------------------------------
class PeakTimeTests(unittest.TestCase):
    CFG = {"sniper_peak_mode": True, "sniper_night_mode": True, "sniper_interval_sec": 45}

    def test_peak_window(self):
        self.assertFalse(peak_time.is_peak(datetime(2026, 12, 4, 15, 59)))   # пятница 15:59
        self.assertTrue(peak_time.is_peak(datetime(2026, 12, 4, 16, 0)))     # пятница 16:00
        self.assertTrue(peak_time.is_peak(datetime(2026, 12, 5, 12, 0)))     # суббота
        self.assertTrue(peak_time.is_peak(datetime(2026, 12, 6, 23, 59)))    # воскресенье 23:59
        self.assertFalse(peak_time.is_peak(datetime(2026, 12, 7, 0, 0)))     # понедельник
        self.assertFalse(peak_time.is_peak(datetime(2026, 12, 2, 13, 0)))    # среда

    def test_intervals(self):
        for _ in range(30):
            self.assertTrue(30 <= peak_time.sniper_interval(self.CFG, datetime(2026, 12, 5, 14, 0)) <= 45)
            self.assertTrue(180 <= peak_time.sniper_interval(self.CFG, datetime(2026, 12, 2, 14, 0)) <= 300)
            self.assertTrue(240 <= peak_time.sniper_interval(self.CFG, datetime(2026, 12, 5, 3, 0)) <= 420)
            manual = {**self.CFG, "sniper_peak_mode": False}
            self.assertTrue(30 <= peak_time.sniper_interval(manual, datetime(2026, 12, 2, 14, 0)) <= 52)
        self.assertEqual(peak_time.phase({**self.CFG, "sniper_night_mode": False}, datetime(2026, 12, 5, 3, 0)), "peak")

    def test_setting_default_on(self):
        with tempfile.TemporaryDirectory() as d, patch.object(settings, "SETTINGS_PATH", Path(d) / "s.json"):
            s = settings.load_settings()
            self.assertTrue(s["sniper_peak_mode"])
            self.assertEqual(s["settings_rev"], 53)
            (Path(d) / "s.json").write_text(json.dumps({"settings_rev": 52, "folk_queries": True}), encoding="utf-8")
            s = settings.load_settings()
            self.assertTrue(s["folk_queries"])  # rev 53 не трогает пользовательские настройки
            self.assertEqual(s["price_drop_pct"], 10)


if __name__ == "__main__":
    unittest.main()
