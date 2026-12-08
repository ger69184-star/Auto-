"""
Тесты Auto-Avito v5.4 «🔎 Любой бренд, любая модель, любая вещь»:
  * разбор запроса: бренд с опечаткой («rebook» → Reebok), модель по словарю («instant pump» → instapump),
    вид вещи из запроса («Diesel джинсы»), любой бренд не из словаря;
  * проверка объявления: точная модель / похожая / не та (транслит «Бейп акула миньоны», «форсы» = Air Force 1);
  * виды вещей (чипы «Что ищем»): куртки, кофты, футболки, штаны, джинсы, очки, аксессуары, обувь;
  * очки и аксессуары больше не отсеиваются, если их ищут (носки, бельё, часы, очки для плавания — мусор);
  * запросы для площадок: бренд + слова вида, пустой запрос + вид → ротация брендовых запросов вида;
  * сохранение вида и совпадения модели в базе, фильтр ленты, сохранённые фильтры, миграция старой базы.
"""
import asyncio
import logging
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import common, config, db, fetcher, hunter, matcher, query_intent as qi, scanner, scheduler, settings

logging.disable(logging.CRITICAL)
TWO = ["https://img/1.jpg", "https://img/2.jpg"]


def _card(title, eid, price=6000, desc="Носил аккуратно, состояние отличное"):
    c = {"source": "avito", "external_id": str(eid), "title": title, "description": desc, "params": "", "price": price,
         "url": f"https://www.avito.ru/moskva/odezhda/x_{eid}", "images": list(TWO), "seller": f"user{eid}",
         "location": "Москва", "has_delivery": True}
    c["image_url"] = c["images"][0]
    return c


def _item(title, eid=1, **kw):
    x = _card(title, eid, **kw)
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

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()


# ---------------------------------------------------------------------------
# Разбор запроса
# ---------------------------------------------------------------------------
class ParseTests(unittest.TestCase):
    def test_brand_typo_and_model_alias(self):
        p = qi.parse_part("rebook instant pump")
        self.assertEqual(p["brand"], "Reebok")
        self.assertEqual(p["model"], ["instapump"])
        self.assertEqual(p["query"], "Reebok instapump")
        self.assertIn("rebook → Reebok", p["fixes"])
        self.assertIn("instant pump → instapump", p["fixes"])
        for q, brand in (("addidas samba", "Adidas"), ("balenciga triple s", "Balenciaga"),
                         ("Carhatt штаны карго", "Carhartt")):
            self.assertEqual(qi.parse_part(q)["brand"], brand, q)
        self.assertEqual(qi.parse_part("Stone Islend куртка")["query"], "Stone Island куртка")

    def test_collab_model(self):
        p = qi.parse_part("Bape shark x minion")
        self.assertEqual((p["brand"], p["model"], p["kind"]), ("BAPE", ["shark", "minion"], ""))
        self.assertEqual(p["query"], "Bape shark x minion")  # без исправлений — запрос не трогаем

    def test_kind_from_query_and_model_words(self):
        self.assertEqual(qi.parse_part("Diesel джинсы")["kind"], "jeans")
        self.assertEqual(qi.parse_part("Стон Айленд худи")["kind"], "sweaters")
        self.assertEqual(qi.parse_part("очки рейбен")["brand"], "Ray-Ban")
        # слова-модели не превращаются в вид вещи
        self.assertEqual(qi.parse_part("Margiela tabi")["model"], ["tabi"])
        self.assertEqual(qi.parse_part("TNF Nuptse")["model"], ["nuptse"])
        self.assertEqual(qi.parse_part("Nike Dunk Low")["model"], ["dunk", "low"])
        self.assertEqual(qi.parse_part("Nike Air Force 1 белые")["soft"], ["белые"])

    def test_plain_brands_are_not_strict(self):
        d = qi.describe("Raf Simons, Rick Owens, Stone Island")
        self.assertFalse(d["strict"])
        self.assertTrue(qi.describe("Raf Simons", ["jeans"])["strict"])

    def test_no_false_brand_from_ordinary_words(self):
        for w in ("куртка зимняя", "свитер шерстяной", "винтажная кофта", "сумка кожаная", "рюкзак городской",
                  "rare archive", "vintage jacket", "leather jacket", "techwear", "streetwear", "workwear",
                  "coach jacket"):
            p = qi.parse_part(w)
            self.assertEqual((p["brand"], p["fixes"]), ("", []), w)

    def test_new_brands(self):
        for t, b in (("Ray-Ban Wayfarer", "Ray-Ban"), ("Gentle Monster", "Gentle Monster"),
                     ("Porter Yoshida", "Porter Yoshida"), ("Persol 714", "Persol"), ("Tom Ford", "Tom Ford")):
            self.assertEqual(matcher.detect_brand(t), b)
        self.assertEqual(matcher.detect_brand("Куртка coach jacket"), "")


# ---------------------------------------------------------------------------
# Проверка объявления
# ---------------------------------------------------------------------------
class MatchTests(unittest.TestCase):
    def _lvl(self, query, title, kinds=None):
        a = qi.assess(_item(title), qi.parse_query(query), kinds)
        return a["level"] if a["ok"] else "drop"

    def test_reebok_instapump(self):
        q = "rebook instant pump"
        self.assertEqual(self._lvl(q, "Reebok Instapump Fury OG 42"), "full")
        self.assertEqual(self._lvl(q, "Рибок инстапамп фьюри"), "full")
        self.assertEqual(self._lvl(q, "Кроссовки Reebok Classic Leather"), "drop")
        self.assertEqual(self._lvl(q, "Reebok Pump Omni"), "drop")

    def test_bape_shark_minion(self):
        q = "Bape shark x minion"
        self.assertEqual(self._lvl(q, "Худи Bape x Minions shark"), "full")
        self.assertEqual(self._lvl(q, "Бейп акула миньоны худи"), "full")
        self.assertEqual(self._lvl(q, "BAPE shark hoodie"), "partial")
        self.assertEqual(self._lvl(q, "Bape camo tee"), "drop")

    def test_model_numbers_strict(self):
        self.assertEqual(self._lvl("New Balance 990v5", "New Balance 990 v5 grey"), "full")
        self.assertEqual(self._lvl("New Balance 990v5", "New Balance 991"), "drop")
        self.assertEqual(self._lvl("Nike Air Force 1", "Форсы найк белые"), "full")
        self.assertEqual(self._lvl("Nike Air Force 1", "Nike AF1 low"), "full")
        self.assertEqual(self._lvl("Nike Air Force 1", "Nike Air Max 90"), "drop")

    def test_kind_in_query(self):
        self.assertEqual(self._lvl("Diesel джинсы", "Джинсы Diesel Zatiny"), "full")
        self.assertEqual(self._lvl("Diesel джинсы", "Diesel jeans thavar"), "full")
        self.assertEqual(self._lvl("Diesel джинсы", "Джинсовая куртка Diesel"), "drop")

    def test_brand_only_query_untouched(self):
        self.assertEqual(self._lvl("Stone Island", "Куртка с патчем на рукаве"), "")
        # …но если выбраны виды — нужен бренд из запроса
        self.assertEqual(self._lvl("Stone Island", "Куртка Stone Island Ghost", ["jackets"]), "")
        self.assertEqual(self._lvl("Stone Island", "Куртка Carhartt Detroit", ["jackets"]), "drop")

    def test_kinds_chips(self):
        self.assertEqual(self._lvl("", "Джинсы Levi's 501", ["jeans"]), "")
        self.assertEqual(self._lvl("", "Куртка Levi's", ["jeans"]), "drop")
        self.assertEqual(self._lvl("", "Очки Ray-Ban Wayfarer", ["glasses"]), "")
        self.assertEqual(self._lvl("", "Очки для плавания Arena", ["glasses"]), "drop")
        self.assertEqual(self._lvl("", "Reebok Instapump Fury", ["footwear"]), "")

    def test_detect_kind(self):
        for t, k in (("Джинсовая куртка Levis", "jackets"), ("Штаны карго Carhartt", "pants"), ("Джинсы Levis 501", "jeans"),
                     ("Кофта с очками CP", "sweaters"), ("Футболка Nike", "tshirts"), ("Очки Gucci", "glasses"),
                     ("Сумка Prada", "accessories"), ("Кепка Stone Island", "accessories"),
                     ("Nike Dunk Low Panda", "footwear"), ("Polo Ralph Lauren", ""), ("Jordan hoodie", "sweaters")):
            self.assertEqual(qi.detect_kind(t), k, t)


# ---------------------------------------------------------------------------
# Запросы для площадок
# ---------------------------------------------------------------------------
class ExpandTests(unittest.TestCase):
    def test_brand_plus_kinds(self):
        self.assertEqual(qi.expand_query("Stone Island", ["jackets"]),
                         "Stone Island куртка, Stone Island пуховик, Stone Island ветровка")
        q = qi.expand_query("Prada", ["glasses", "accessories"]).split(", ")
        self.assertEqual(q[0], "очки Prada")
        self.assertIn("Prada сумка", q)
        self.assertLessEqual(len(qi.expand_query("A, B, C", ["jackets", "sweaters"]).split(", ")), 6)

    def test_model_parts_keep_their_text(self):
        self.assertEqual(qi.expand_query("rebook instant pump, Diesel", ["jeans"]), "Reebok instapump, Diesel джинсы")
        self.assertEqual(qi.expand_query("Bape shark x minion"), "Bape shark x minion")

    def test_empty_query_rotates_kind_pool(self):
        a = qi.expand_query("", ["jeans"], 0).split(", ")
        b = qi.expand_query("", ["jeans"], 1).split(", ")
        self.assertEqual(len(a), 6)
        self.assertFalse(set(a) & set(b))
        self.assertTrue(set(a) <= set(config.KIND_QUERIES["jeans"]))
        both = qi.expand_query("", ["glasses", "accessories"], 0).split(", ")
        self.assertEqual(sum(1 for x in both if x.startswith("очки")), 3)
        # все брендовые запросы видов действительно узнаются как бренды
        for k, pool in config.KIND_QUERIES.items():
            for x in pool:
                self.assertTrue(matcher.detect_brand(x) or "Coach" in x, f"{k}: {x}")

    def test_item_type(self):
        self.assertEqual(qi.kinds_item_type([]), "both")
        self.assertEqual(qi.kinds_item_type(["jeans", "jackets"]), "clothing")
        self.assertEqual(qi.kinds_item_type(["footwear"]), "footwear")
        self.assertEqual(qi.kinds_item_type(["jeans", "footwear"]), "both")
        self.assertEqual(qi.kinds_item_type(["glasses"]), "all")
        self.assertEqual(qi.normalize_kinds("jeans, bogus,glasses,jeans"), ["jeans", "glasses"])


# ---------------------------------------------------------------------------
# Очки и аксессуары
# ---------------------------------------------------------------------------
class AccessoryTests(Base):
    def test_accessories_pass_only_when_wanted(self):
        ok = ["Очки Ray-Ban Wayfarer оригинал", "Сумка Prada Re-Edition", "Кепка Stone Island", "Ремень Gucci кожаный",
              "Рюкзак Arc'teryx Arro 22", "Шапка Carhartt"]
        bad = ["Носки Stone Island", "Очки для плавания Arena", "Часы Casio", "Трусы Calvin Klein"]
        for i, t in enumerate(ok):
            self.assertEqual(len(common.enrich_and_filter([_card(t, i)], item_type="all")[0]), 1, t)
            self.assertEqual(len(common.enrich_and_filter([_card(t, i)], item_type="both")[0]), 0, t)
        for i, t in enumerate(bad):
            self.assertEqual(len(common.enrich_and_filter([_card(t, 100 + i)], item_type="all")[0]), 0, t)
        # одежда и обувь в режиме «all» по-прежнему проходят
        self.assertEqual(len(common.enrich_and_filter([_card("Куртка Stone Island", 50)], item_type="all")[0]), 1)

    def test_accessory_economics(self):
        self.assertEqual(matcher._item_subtype_multiplier("Очки Ray-Ban", "other"), 0.75)
        self.assertEqual(matcher._item_subtype_multiplier("Кепка Stone Island", "other"), 0.35)
        self.assertEqual(matcher._item_subtype_multiplier("Сумка Prada", "other"), 0.85)
        a = matcher.full_assessment({**_item("Очки Ray-Ban Wayfarer", price=2500), "brand": "Ray-Ban"})
        self.assertTrue(4000 <= (a["econ"]["market_est"] or 0) <= 6500)
        # мерч-калибровка футболок аксессуары не задевает
        self.assertIsNone(matcher.light_category_profile("Ray-Ban", "Очки Ray-Ban", "", "other"))


# ---------------------------------------------------------------------------
# Скан целиком
# ---------------------------------------------------------------------------
TITLES = ["Reebok Instapump Fury OG 42", "Кроссовки Reebok Classic Leather", "Рибок инстапамп фьюри 43",
          "Худи Bape x Minions shark", "Бейп акула миньоны худи L", "Bape camo tee", "BAPE shark hoodie",
          "Очки Ray-Ban Wayfarer", "Сумка Prada Re-Edition", "Носки Nike", "Джинсы Diesel Zatiny", "Куртка Diesel"]


class ScanTests(Base):
    def _scan(self, query, kinds=(), mode="normal"):
        calls = []

        def fake(**kw):
            calls.append(kw)
            cards = [_card(t, i) for i, t in enumerate(TITLES)]
            clean, junk = common.enrich_and_filter(cards, query=kw["query"], item_type=kw["item_type"])
            return {"items": clean, "raw_found": len(cards), "junk_filtered": junk, "engine": "fake", "blocked": False,
                    "warnings": []}

        with patch("app.avito.scan_avito_pipeline", side_effect=fake):
            res = asyncio.run(scheduler.run_manual_scan({"query": query, "kinds": list(kinds), "sources": ["avito"],
                                                         "item_type": "both", "mode": mode}))
        return calls[0], res

    def test_model_scan(self):
        call, res = self._scan("rebook instant pump")
        self.assertEqual(call["query"], "Reebok instapump")
        self.assertEqual((res["stored"], res["model_full"]), (2, 2))
        self.assertGreaterEqual(res["intent_dropped"], 5)
        feed = db.list_listings()
        self.assertEqual({x["title"] for x in feed}, {"Reebok Instapump Fury OG 42", "Рибок инстапамп фьюри 43"})
        self.assertTrue(all(x["model_match"] == "full" and x["kind"] == "footwear" for x in feed))
        self.assertTrue(any(r.startswith("🎯 Модель") for r in feed[0]["reasons"]))

    def test_collab_scan_partial_is_lower(self):
        _call, res = self._scan("Bape shark x minion")
        self.assertEqual(res["stored"], 3)
        feed = db.list_listings(sort="score")
        self.assertEqual(feed[-1]["title"], "BAPE shark hoodie")
        self.assertEqual(feed[-1]["model_match"], "partial")
        self.assertEqual(len(db.list_listings(kind="model")), 2)

    def test_kinds_scan_with_accessories(self):
        call, res = self._scan("", ["glasses", "accessories"])
        self.assertEqual(call["item_type"], "all")
        self.assertTrue(call["query"].startswith("очки "))
        titles = {x["title"] for x in db.list_listings()}
        self.assertEqual(titles, {"Очки Ray-Ban Wayfarer", "Сумка Prada Re-Edition"})
        self.assertEqual([x["title"] for x in db.list_listings(kind="glasses")], ["Очки Ray-Ban Wayfarer"])
        self.assertEqual(res["kinds"], ["glasses", "accessories"])

    def test_brand_plus_kind_scan(self):
        call, res = self._scan("Diesel", ["jeans"])
        self.assertEqual(call["query"], "Diesel джинсы")
        self.assertEqual(call["item_type"], "clothing")
        self.assertEqual([x["title"] for x in db.list_listings()], ["Джинсы Diesel Zatiny"])

    def test_plain_brand_scan_unchanged(self):
        _call, res = self._scan("Stone Island, Diesel")
        self.assertEqual(res["intent_dropped"], 0)
        self.assertGreaterEqual(res["stored"], 7)  # как раньше: без моделей и видов ничего не сужаем

    def test_archive_mode_ignores_kinds(self):
        call, res = self._scan("", ["glasses"], mode="archive")
        self.assertNotEqual(call["item_type"], "all")
        self.assertEqual(res["kinds"], [])


# ---------------------------------------------------------------------------
# Фильтры и база
# ---------------------------------------------------------------------------
class FilterDbTests(Base):
    def test_filter_kinds_roundtrip(self):
        fid = db.insert_filter({"name": "Мои джинсы и очки", "brands": "Diesel", "kinds": "jeans, glasses, bogus"})
        f = db.get_filter(fid)
        self.assertEqual(f["kinds"], "jeans,glasses")
        db.update_filter(fid, {"kinds": "jackets"})
        self.assertEqual(db.get_filter(fid)["kinds"], "jackets")
        p = scanner.filter_to_params(db.get_filter(fid))
        self.assertEqual((p["kinds"], p["intent_query"]), ("jackets", "Diesel"))
        # имя фильтра (без брендов) не становится «моделью»
        fid2 = db.insert_filter({"name": "Мой фильтр выходного дня", "brands": ""})
        p2 = scanner.filter_to_params(db.get_filter(fid2))
        self.assertEqual(scanner.intent_query(p2, "normal"), "")

    def test_old_db_gets_kind_columns_and_backfill(self):
        path = self.base / "old.db"
        conn = sqlite3.connect(path)
        conn.executescript("""
            CREATE TABLE filters (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, enabled INTEGER DEFAULT 1);
            CREATE TABLE listings (id INTEGER PRIMARY KEY AUTOINCREMENT, filter_id INTEGER, title TEXT, price INTEGER,
                url TEXT, status TEXT DEFAULT 'new', created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE scan_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO listings (title, price, url, status) VALUES ('Джинсы Evisu', 7000, 'https://www.avito.ru/a_1', 'watch');
            INSERT INTO listings (title, price, url) VALUES ('Очки Persol', 6000, 'https://www.avito.ru/a_2');
            INSERT INTO meta (key, value) VALUES ('starter_filters_v1', '1');
        """)
        conn.commit()
        conn.close()
        with patch.object(db, "DB_PATH", path):
            db.init_db()
            db.init_db()
            got = {x["title"]: x for x in db.list_listings(cred="all", include_banned=True)}
            self.assertEqual(got["Джинсы Evisu"]["kind"], "jeans")
            self.assertEqual(got["Джинсы Evisu"]["status"], "watch")
            self.assertEqual(got["Очки Persol"]["kind"], "glasses")
            self.assertEqual(len(db.list_listings(kind="jeans", cred="all", include_banned=True)), 1)
            c = sqlite3.connect(path)
            self.assertIn("kinds", db.table_columns(c, "filters"))
            c.close()

    def test_score_bonus_for_model(self):
        it = _item("Reebok Instapump Fury OG 42")
        base, _r, _ok = matcher.score_against_filter(dict(it), {"brands": "rebook instant pump"})
        it2 = {**it, "model_match": "full", "model_label": "🎯 Модель: Reebok instapump"}
        sc, reasons, ok = matcher.score_against_filter(it2, {"brands": "rebook instant pump"})
        self.assertTrue(ok)
        self.assertEqual(reasons[0], "🎯 Модель: Reebok instapump")
        self.assertGreater(sc, base)
        self.assertTrue(any(r.startswith("Бренд: Reebok") for r in reasons))  # опечатка в бренде фильтра не штрафует


if __name__ == "__main__":
    unittest.main()
