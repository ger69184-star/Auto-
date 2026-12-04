"""
Тесты Auto-Avito v3.5 «Smart Analyst Edition»:
  * Seasonality Engine: в сезон / предсезонье / несезон и «Заморозка денег»;
  * Decision Explainer: списки «✅ ЗА / ⚠️ ПРОТИВ»;
  * светофор легитности 🔴/🟡/🟢, стоп-фразы, новый аккаунт, «новое» дешевле 15% ритейла;
  * детектор каталожного фото (белый студийный фон) на Pillow;
  * кросс-проверка «Новое» → 7/10, потолок массовых линеек NB, сленг незнающих продавцов;
  * полная экономика: доставка до ПВЗ + упаковка; фильтр «Без пали» прячет красные лоты.
"""
import io
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from app import common, config, db, fetcher, matcher, season, settings, vision

DEC = {"season_month_override": 12}


def assess(_cfg=None, **kw):
    base = {"source": "avito", "description": "", "price": 5000}
    base.update(kw)
    cfg = dict(DEC)
    cfg.update(_cfg or {})
    return matcher.full_assessment(base, commission_pct=7.0, cfg=cfg)


class SeasonTest(unittest.TestCase):
    def test_01_statuses(self):
        self.assertEqual(season.season_info("Пуховик The North Face", month=12)["status"], "in")
        self.assertEqual(season.season_info("Шапка Stone Island", month=1)["status"], "in")
        self.assertEqual(season.season_info("Ветровка Nike", month=2)["status"], "pre")
        self.assertEqual(season.season_info("Олимпийка Adidas", month=3)["status"], "pre")
        self.assertEqual(season.season_info("Кроссовки New Balance", category="footwear", month=2)["status"], "pre")
        shorts = season.season_info("Шорты Stone Island", month=12, price=3500)
        self.assertEqual(shorts["status"], "off")
        self.assertTrue(shorts["freeze"])
        self.assertIn("Заморозка денег до весны", shorts["tag"])
        cheap = season.season_info("Футболка", month=12, price=400)
        self.assertEqual(cheap["status"], "off")
        self.assertFalse(cheap["freeze"])  # копеечная вещь — не «заморозка»
        # Джинсы / обычная «куртка» — всесезонные
        self.assertEqual(season.season_info("Джинсы Levi's 501", month=12)["status"], "all")
        self.assertEqual(season.season_info("Куртка Stone Island", month=12)["status"], "all")
        # «Майкл Корс» — не «майка»
        self.assertEqual(season.classify_profile("Майкл Корс сумка"), "")

    def test_02_sell_days_and_fat(self):
        hot = assess(title="Пуховик Moncler Maya", brand="Moncler", category="clothing", price=15000, size="L")
        cold = assess(title="Пуховик Moncler Maya", brand="Moncler", category="clothing", price=15000, size="L",
                      _cfg={"season_month_override": 6})
        self.assertLess(hot["econ"]["sell_days_max"], cold["econ"]["sell_days_max"])
        self.assertGreaterEqual(cold["econ"]["sell_days_min"], 45)
        self.assertTrue(cold["econ"]["season_freeze"])
        self.assertFalse(cold["fat"]["is_fat"])  # заморозка денег никогда не «жир»
        self.assertTrue(any("Несезон" in c for c in cold["verdict"]["cons"]))
        self.assertTrue(any("Пик сезона" in p for p in hot["verdict"]["pros"]))

    def test_03_season_can_be_disabled(self):
        r = assess(title="Шорты Stone Island", brand="Stone Island", category="clothing", price=3500,
                   _cfg={"season_enabled": False})
        self.assertEqual(r["season"]["status"], "all")
        self.assertFalse(r["econ"]["season_freeze"])


class VerdictAndLegitTest(unittest.TestCase):
    def test_04_mass_line_ceiling_and_size(self):
        r = assess(title="Кроссовки New Balance X-90", brand="New Balance", category="footwear", price=1800, size="47")
        self.assertLessEqual(r["econ"]["market_est"], 3500)
        cons = " | ".join(r["verdict"]["cons"])
        self.assertIn("потолок ~3 500 ₽", cons)
        self.assertIn("Узкий размер", cons)
        r2 = assess(title="New Balance 574", brand="New Balance", category="footwear", price=2000, size="42")
        self.assertTrue(any("Ходовой размер" in p for p in r2["verdict"]["pros"]))
        # Made in USA — без потолка
        r3 = assess(title="New Balance 990v5 Made in USA", brand="New Balance", category="footwear", price=6000, size="43")
        self.assertGreater(r3["econ"]["market_est"], 7000)

    def test_05_unknowing_seller_and_slang(self):
        self.assertEqual(matcher.detect_brand("Кофта с очками мужская"), "CP Company")
        self.assertEqual(matcher.detect_brand("Толстовка с акулой"), "BAPE")
        self.assertEqual(matcher.detect_brand("стоник куртка"), "Stone Island")
        self.assertEqual(matcher.detect_brand("Кроссовки со смайликом"), "Comme des Garcons")
        r = assess(title="Кофта с очками", description="вещи сына, разбираю шкаф", category="clothing", price=1500, size="L")
        self.assertEqual(r["brand"], "CP Company")
        pros = " | ".join(r["verdict"]["pros"])
        self.assertIn("незнающего продавца", pros)
        self.assertIn("ниже медианной", pros)
        cons = " | ".join(r["verdict"]["cons"])
        self.assertIn("Certilogo", cons)
        score, reasons, ok = matcher.score_against_filter(
            {"title": "Кофта с очками", "description": "вещи сына", "price": 1500, "source": "avito"}, {}, cfg=dict(DEC))
        self.assertTrue(ok)
        self.assertTrue(any("Незнающий продавец" in x for x in reasons))

    def test_06_red_stop_phrases(self):
        for desc in ("фабричный китай, отличное качество", "пиши размер в лс", "привезу любой размер"):
            self.assertTrue(matcher.is_junk_listing({"title": "Худи BAPE", "description": desc, "price": 3000})[0], desc)
            r = assess(title="Худи BAPE", description=desc, brand="BAPE", category="clothing", price=3000)
            self.assertEqual(r["legit"]["light"], "red", desc)
            self.assertFalse(r["fat"]["is_fat"])

    def test_07_new_account_and_new_tag_below_retail(self):
        r = assess(title="Свитшот Stone Island", description="новое с биркой", brand="Stone Island", category="clothing",
                   price=1500, seller_since="2026-11", seller_reviews=0)
        self.assertEqual(r["legit"]["light"], "red")
        flags = " ".join(r["auth"]["red_flags"])
        self.assertIn("новый аккаунт", flags)
        # v4.2: «дешевле 15% ритейла» само по себе больше не красный флаг — только подсказка в общих флагах
        self.assertIn("15% ритейла", " ".join(r["auth"]["flags"]))
        # Старый аккаунт с отзывами, личный гардероб, домашнее фото, честная цена -> 🟢
        g = assess(title="Свитшот Stone Island", description="из личного гардероба, не подошел размер", brand="Stone Island",
                   category="clothing", price=9000, seller_since="2019-05", seller_reviews=37, catalog_photo=0,
                   seller_rating="4.9")
        self.assertEqual(g["legit"]["light"], "green")
        self.assertTrue(any("легита" in p for p in g["verdict"]["pros"]))
        # Хайп-бренд от обычного продавца -> 🟡 + подсказка, какую бирку запросить
        y = assess(title="Худи BAPE shark", brand="BAPE", category="clothing", price=7000)
        self.assertEqual(y["legit"]["light"], "yellow")
        self.assertIn("Gold Tag", y["legit"]["tag_hint"])
        sneaker = assess(title="Кроссовки Jordan 1", brand="Jordan", category="footwear", price=6000)
        self.assertIn("языке", sneaker["legit"]["tag_hint"])

    def test_08_catalog_photo_flag(self):
        r = assess(title="Куртка Arc'teryx Beta", brand="Arc'teryx", category="clothing", price=9000, catalog_photo=1)
        self.assertEqual(r["legit"]["light"], "red")

    def test_09_condition_cross_check(self):
        c = matcher.assess_condition("Футболка Nike", "носил пару раз", "Состояние: Новое с биркой", price=900)
        self.assertEqual(c["score_10"], 7.0)
        self.assertEqual(c["grade"], "good")
        self.assertIn("носил", c["downgraded"])
        c2 = matcher.assess_condition("Футболка Nike новая", "не носил", "", price=500)
        self.assertEqual(c2["score_10"], 7.0)
        self.assertEqual(matcher.assess_condition("Футболка Nike новая с биркой", "не носил", "", price=500)["grade"], "new_tag")
        self.assertEqual(matcher.assess_condition("Куртка новая с биркой", "ни разу не носил", "", price=5000)["grade"], "new_tag")

    def test_10_full_economics(self):
        r = assess(title="Куртка Stone Island", brand="Stone Island", category="clothing", price=9000)
        e = r["econ"]
        self.assertEqual(e["inbound_cost"], config.DEFAULT_PVZ_COST)
        self.assertEqual(e["packaging_cost"], config.DEFAULT_PACKAGING_COST)
        self.assertEqual(e["total_invested"], 9000 + e["prep_cost"] + 180 + 30)
        y = assess(title="Куртка Stone Island", brand="Stone Island", category="clothing", price=9000, source="youla",
                   _cfg={"pvz_cost": 250, "packaging_cost": 50})
        self.assertEqual(y["econ"]["inbound_cost"], config.SOURCES["youla"]["ship_cost"])  # своя пересылка Юлы
        self.assertEqual(y["econ"]["packaging_cost"], 50)


class VisionAndParsingTest(unittest.TestCase):
    def _png(self, img):
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()

    def test_11_catalog_detector(self):
        studio = Image.new("RGB", (400, 400), (255, 255, 255))
        ImageDraw.Draw(studio).rectangle((110, 90, 290, 330), fill=(30, 30, 40))
        res = vision.photo_check_bytes(self._png(studio))
        self.assertEqual(res["catalog_photo"], 1)
        self.assertEqual(len(res["image_hash"]), 16)

        rnd = random.Random(7)
        home = Image.new("RGB", (400, 400))
        px = home.load()
        for y in range(400):
            for x in range(400):
                v = 120 + rnd.randint(-40, 40)
                px[x, y] = (v, v - 10, v - 25)
        ImageDraw.Draw(home).rectangle((110, 90, 290, 330), fill=(30, 30, 40))
        self.assertEqual(vision.photo_check_bytes(self._png(home))["catalog_photo"], 0)
        blank = Image.new("RGB", (200, 200), (255, 255, 255))
        self.assertEqual(vision.photo_check_bytes(self._png(blank))["catalog_photo"], 0)  # пустая картинка — не каталог

    def test_12_seller_meta(self):
        m = common.parse_seller_meta("Иван · На Авито с марта 2024 · 12 отзывов")
        self.assertEqual(m, {"seller_since": "2024-03", "seller_reviews": 12})
        self.assertEqual(common.parse_seller_meta("На Авито с мая 2025. Нет отзывов"), {"seller_since": "2025-05", "seller_reviews": 0})
        self.assertEqual(common.parse_seller_meta("На сайте с 2019")["seller_since"], "2019-01")
        self.assertEqual(common.parse_seller_meta(""), {})
        self.assertIsNone(matcher.seller_account_months(""))
        from datetime import datetime
        self.assertEqual(matcher.seller_account_months("2025-12", now=datetime(2026, 12, 2)), 12)


class DbV35Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.patches = [
            patch.object(db, "DB_PATH", base / "test.db"),
            patch.object(settings, "SETTINGS_PATH", base / "settings.json"),
            patch.object(config, "COOKIES_PATH", base / "cookies.json"),
            patch.object(fetcher, "COOKIES_PATH", base / "cookies.json"),
        ]
        for p in self.patches:
            p.start()
        db.init_db()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_13_hide_red_and_persist_seller_meta(self):
        good = {"source": "avito", "external_id": "1", "title": "Куртка Stone Island", "price": 9000,
                "url": "https://www.avito.ru/x_1", "brand": "Stone Island", "category": "clothing",
                "seller_since": "2018-04", "seller_reviews": 40, "catalog_photo": 0}
        red = {"source": "avito", "external_id": "2", "title": "Куртка Arc'teryx Beta", "price": 9000,
               "url": "https://www.avito.ru/x_2", "brand": "Arc'teryx", "category": "clothing", "catalog_photo": 1}
        db.upsert_listing(good)
        db.upsert_listing(red)
        all_items = db.list_listings()
        self.assertEqual(len(all_items), 2)
        by_ext = {x["external_id"]: x for x in all_items}
        self.assertEqual(by_ext["2"]["legit"], "red")
        self.assertEqual(by_ext["1"]["seller_reviews"], 40)
        self.assertIn("verdict", by_ext["1"])
        self.assertIn("pros", by_ext["1"]["verdict"])
        visible = db.list_listings(hide_fakes=True)
        self.assertEqual([x["external_id"] for x in visible], ["1"])
        # Повторный скан без мета-данных не затирает сохранённые
        db.upsert_listing({**good, "seller_since": "", "seller_reviews": None, "catalog_photo": None, "price": 8500})
        again = {x["external_id"]: x for x in db.list_listings()}["1"]
        self.assertEqual(again["seller_since"], "2018-04")
        self.assertEqual(again["catalog_photo"], 0)
        self.assertEqual(again["price_drop"], 500)

    def test_14_settings_roundtrip(self):
        s = settings.save_settings({"pvz_cost": "220", "packaging_cost": -5, "season_enabled": "0"})
        self.assertEqual(s["pvz_cost"], 220)
        self.assertEqual(s["packaging_cost"], 0)
        self.assertFalse(s["season_enabled"])
        self.assertTrue(settings.load_settings()["photo_check_scan"])


if __name__ == "__main__":
    unittest.main()
