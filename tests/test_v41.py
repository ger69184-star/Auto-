"""
Тесты Auto-Avito v4.1 «Resale Practice»:
  * калибровка лёгких категорий: футболка / поло / клубный мерч + потолки б/у;
  * сезон: длинный рукав → тёплая вещь, обычное поло — всесезонное;
  * ИИ-антиреплика: Ralph Lauren «городские» серии, спам брендами только в заголовке,
    «похоже на Armani / Versace» в описании — не бренд и не минус легитности;
  * casual drip: новые бренды, алиасы и «народные» запросы; резерв на уход за ношеной обувью;
  * «мой город» — ПВЗ = 0 ₽ в прибыли и корзине;
  * ⭐ «На выкуп» и статусы переживают «Очистить ленту» и не прячутся автоскрытием;
  * дедлайн скана, ротация «Весь жир», кэш гидратации, причины отсева.
"""
import time
import unittest

from app import common, config, db, fetcher, main, matcher, replica_ai, scanner, season, settings
from tests.test_v40 import Base, _item

DEC = {"season_month_override": 12}


def assess(title, desc="", price=1000, cfg=None, **kw):
    d = {"source": "avito", "title": title, "description": desc, "params": "", "price": price,
         "images": ["a", "b", "c"], "location": kw.pop("location", "Москва")}
    d.update(kw)
    common.enrich_item(d)
    return d, matcher.full_assessment(d, commission_pct=7.0, cfg={**DEC, **(cfg or {})})


class LightCategoryTest(unittest.TestCase):
    def test_01_barbour_tee_median(self):
        _, r = assess("Футболка Barbour", "носил, хорошее состояние, размер L", price=1000)
        self.assertEqual(r["brand"], "Barbour")
        self.assertGreaterEqual(r["econ"]["market_est"], 2200)
        self.assertLessEqual(r["econ"]["market_est"], 2600)
        self.assertIn("потолок", r["econ"]["mass_ceiling_note"])

    def test_02_polo_cap_and_markers(self):
        _, plain = assess("Поло Nike", "носил, размер M", price=800)
        self.assertLessEqual(plain["econ"]["market_est"], 3200)
        self.assertEqual(plain["econ"]["light_kind"], "polo")
        _, base = assess("Поло Lacoste", "носил, размер 4", price=1500)
        _, vint = assess("Поло Lacoste vintage made in France", "носил, размер 4", price=1500)
        self.assertGreater(vint["econ"]["market_est"], base["econ"]["market_est"])

    def test_03_club_merch_cap(self):
        _, r = assess("Футболка Зенит Nike", "носил", price=700)
        self.assertLessEqual(r["econ"]["market_est"], 2400)
        self.assertEqual(r["econ"]["light_kind"], "club")

    def test_04_premium_tee_not_capped(self):
        _, r = assess("Футболка Rick Owens", "носил", price=7000)
        self.assertGreater(r["econ"]["market_est"], 5000)
        self.assertEqual(r["econ"]["mass_ceiling_note"], "")

    def test_05_jacket_untouched(self):
        self.assertIsNone(matcher.light_category_profile("Barbour", "Куртка Barbour Bedale", "", "clothing"))
        self.assertIsNone(matcher.light_category_profile("Ralph Lauren", "Свитер Polo Ralph Lauren", "", "clothing"))

    def test_06_footwear_wear_reserve(self):
        _, worn = assess("Кроссовки Nike Air Max 90", "носил, есть заломы, требует чистки", price=2500, category="footwear")
        self.assertGreaterEqual(worn["econ"]["prep_cost"], 500)
        self.assertGreaterEqual(worn["econ"]["wear_reserve"], 500)
        cond = {"score_10": 6.0}
        self.assertEqual(matcher.footwear_wear_reserve("Ботинки", "пожелтела подошва", cond), 700)
        self.assertEqual(matcher.footwear_wear_reserve("Ботинки", "отличное состояние", {"score_10": 9.0}), 0)


class SeasonTest(unittest.TestCase):
    def test_07_long_sleeve_polo_december(self):
        _, r = assess("Поло Lacoste длинный рукав", "носил, размер 4", price=1500)
        self.assertEqual(r["season"]["profile"], "cold")
        self.assertNotEqual(r["season"]["status"], "off")
        info = season.season_info("Поло Lacoste", params="Предмет одежды: Футболка", month=12,
                                  description="Рукав длинный, хлопок пике")
        self.assertEqual(info["profile"], "cold")
        self.assertEqual(info["status"], "in")

    def test_08_plain_polo_all_season(self):
        self.assertEqual(season.classify_profile("Поло Fred Perry", params="Футболка"), "")
        self.assertEqual(season.classify_profile("Футболка поло Lacoste"), "summer")
        self.assertEqual(season.classify_profile("Лонгслив Stone Island"), "cold")
        self.assertEqual(season.season_info("Поло Ralph Lauren", month=12)["status"], "all")


class ReplicaAiTest(unittest.TestCase):
    def test_09_ralph_lauren_chicago(self):
        _, r = assess("Поло Polo Ralph Lauren Chicago", "Поло, размер M, носил пару раз", price=2500)
        ai = r["ai"]
        self.assertIn(ai["verdict"], ("check", "replica"))
        self.assertTrue(any(t["id"] == "hype" for t in ai["tags"]))
        self.assertIn("RN 41381", ai["tag_hint"])
        self.assertTrue(any("RN 41381" in c for c in ai["checklist"]))
        _, proof = assess("Поло Polo Ralph Lauren Chicago", "Бирка RN 41381 на месте, есть чек, носил пару раз", price=2500)
        self.assertLess(proof["ai"]["prob"], ai["prob"])

    def test_10_comparison_in_description_is_not_brand(self):
        _, r = assess("Поло Lacoste", "Оригинал, носил аккуратно, размер L. Похоже на Armani Versace Lacoste", price=1500)
        self.assertEqual(r["brand"], "Lacoste")
        self.assertEqual(r["ai"]["verdict"], "original")
        self.assertNotEqual(r["legit"]["light"], "red")
        d, r2 = assess("Рубашка поло мужская", "хорошее состояние, похоже на Armani, Versace, Levis, Lacoste, Barbour", price=500)
        self.assertEqual(r2["brand"], "")
        self.assertFalse(matcher.is_junk_listing(d)[0])
        self.assertFalse(replica_ai.stage1_check(d)["hit"])
        # «в стиле Stone Island» в описании брендовой вещи — не мусор
        d3, _ = assess("Худи CP Company", "в стиле Stone Island, носил", price=4000)
        self.assertFalse(matcher.is_junk_listing(d3)[0])

    def test_11_title_stuffing_still_caught(self):
        d = {"title": "Худи Rick Owens Margiela Balenciaga Vetements", "description": "", "price": 3000}
        self.assertEqual(replica_ai.stage1_check(d)["rule"], "stuffing")
        d2 = {"title": "Поло мужское, как Lacoste", "description": "", "price": 900}
        self.assertFalse(replica_ai.stage1_check(d2)["hit"])

    def test_12_strip_comparison(self):
        self.assertEqual(matcher.strip_comparison_mentions("Состояние как новое, размер L"), "Состояние как новое, размер L")
        out = matcher.strip_comparison_mentions("Хорошая кофта. Похоже на Stone Island и CP Company. Размер M")
        self.assertNotIn("Stone", out)
        self.assertIn("Размер M", out)


class BrandsTest(unittest.TestCase):
    def test_13_new_brands_and_aliases(self):
        cases = {"Свитшот Lyle Scott": "Lyle & Scott", "Анорак Napapijri": "Napapijri", "Куртка Berghaus": "Berghaus",
                 "Рубашка Ben Sherman": "Ben Sherman", "Кофта с орлом": "Lyle & Scott", "Поло с венком": "Fred Perry",
                 "Анорак напапири": "Napapijri", "Рубашка Brooks Brothers": "Brooks Brothers"}
        for title, brand in cases.items():
            self.assertEqual(matcher.detect_brand(title), brand, title)
        self.assertEqual(matcher.detect_brand("Костюм хантер камуфляж"), "")
        for b in config.CASUAL_DRIP_BRANDS:
            self.assertIn(b, config.BRAND_EST_RESALE, b)
        self.assertGreaterEqual(len(config.known_brands()), 300)

    def test_14_folk_and_fat_queries(self):
        self.assertIn("кофта с орлом", config.folk_queries_for("lyle & scott"))
        self.assertIn("поло с венком", config.folk_queries_for("fred perry"))
        self.assertIn("анорак напапири", config.folk_queries_for("napapijri"))
        self.assertIn("куртка барбур", config.folk_queries_for("barbour"))
        for q in ("Barbour", "Fred Perry", "Napapijri", "Adidas Originals"):
            self.assertIn(q, config.FAT_DEFAULT_QUERIES)
        q1 = scanner.effective_query({}, "fat")
        self.assertTrue(q1.startswith(", ".join(config.FAT_DEFAULT_QUERIES[:4])))
        self.assertEqual(len(q1.split(", ")), 6)
        self.assertTrue(any(b in q1 for b in config.CASUAL_DRIP_QUERIES))


class MyCityTest(Base):
    def test_15_local_listing_zero_pvz(self):
        self.assertTrue(matcher.is_local_listing("Новозыбков, ул. Ленина", "Новозыбков"))
        self.assertTrue(matcher.is_local_listing("Брянская область, г. Новозыбков", "г. Новозыбков"))
        self.assertFalse(matcher.is_local_listing("Москва", "Новозыбков"))
        self.assertFalse(matcher.is_local_listing("Новозыбковский район", "Новозыбков"))
        cfg = {"my_city": "Новозыбков", "pvz_cost": 180}
        _, far = assess("Куртка Carhartt Detroit", "носил", price=3000, cfg={**cfg, "ship_cost_avito": 0})
        _, near = assess("Куртка Carhartt Detroit", "носил", price=3000, location="Новозыбков",
                         cfg={**cfg, "ship_cost_avito": 0})
        self.assertTrue(near["econ"]["local_pickup"])
        self.assertEqual(near["econ"]["inbound_cost"], 0)
        self.assertEqual(far["econ"]["total_invested"] - near["econ"]["total_invested"], far["econ"]["inbound_cost"])
        self.assertGreater(near["econ"]["est_profit"], far["econ"]["est_profit"])

    def test_16_cart_local(self):
        settings.save_settings({"my_city": "Новозыбков"})
        self.assertEqual(settings.load_settings()["my_city"], "Новозыбков")
        self.store([_item("m1", "Куртка Carhartt Detroit", 1000, "носил аккуратно", location="Новозыбков"),
                    _item("m2", "Куртка Carhartt Detroit J97", 1200, "носил аккуратно", location="Москва")])
        for x in db.list_listings():
            main.toggle_favorite(x["id"], favorite=True)
        s = main.get_cart(budget=100000)["summary"]
        self.assertEqual(s["local_count"], 1)
        self.assertEqual(s["delivery_sum"], 180)
        self.assertEqual(s["total"], 1000 + 1200 + 180 + 2 * 30)


class PersistenceTest(Base):
    def test_17_clear_feed_keeps_saved(self):
        self.store([_item("p1", "Куртка Carhartt Detroit", 1000, "носил аккуратно"),
                    _item("p2", "Худи Stone Island", 3000, "носил аккуратно"),
                    _item("p3", "Кроссовки New Balance 991", 4000, "носил аккуратно", category="footwear"),
                    _item("p4", "Свитер Ralph Lauren", 1500, "носил аккуратно")])
        rows = {x["external_id"]: x["id"] for x in db.list_listings()}
        main.toggle_favorite(rows["p1"], favorite=True)
        db.update_listing(rows["p2"], {"status": "bought"})
        db.update_listing(rows["p3"], {"status": "watch"})
        res = main.clear_listings()
        self.assertEqual(res["deleted"], 1)
        self.assertEqual(res["kept"], 3)
        left = {x["external_id"] for x in db.list_listings()}
        self.assertEqual(left, {"p1", "p2", "p3"})
        self.assertEqual(len(main.get_cart(budget=None)["items"]), 1)
        # явная очистка статуса «Слежу» — удаляет, но ⭐ не трогает
        db.update_listing(rows["p1"], {"status": "watch"})
        self.assertEqual(db.clear_listings(status="watch"), 1)
        self.assertEqual({x["external_id"] for x in db.list_listings()}, {"p1", "p2"})

    def test_18_rescan_keeps_favorite_and_saved_not_autohidden(self):
        item = _item("r1", "Куртка Carhartt Detroit", 1000, "носил аккуратно")
        self.store([item])
        lid = db.list_listings()[0]["id"]
        main.toggle_favorite(lid, favorite=True)
        db.update_listing(lid, {"status": "bought"})
        self.store([_item("r1", "Куртка Carhartt Detroit", 950, "носил аккуратно")])  # новый парс того же лота
        got = db.get_listing(lid)
        self.assertTrue(got["favorite"])
        self.assertEqual(got["status"], "bought")
        self.assertEqual(got["price"], 950)
        # даже если позже лот попал в дубли фото — сохранённый пользователем не исчезает из ленты
        db.update_listing(lid, {"dup_of": 999999})
        self.assertIn(lid, [x["id"] for x in db.list_listings()])
        self.assertIn(lid, [x["id"] for x in db.list_listings(hide_fakes=True)])

    def test_19_hydrate_cache(self):
        self.store([_item("h1", "Куртка Carhartt Detroit", 1000, "носил аккуратно")])
        a = db.list_listings()[0]
        a["ai"]["tags"].append("MUTATED")
        b = db.list_listings()[0]
        self.assertNotIn("MUTATED", b["ai"]["tags"])  # кэш отдаёт независимые копии
        db.update_listing(b["id"], {"price": 5000})
        self.assertEqual(db.list_listings()[0]["price"], 5000)  # изменение строки = пересчёт


class SpeedAndTimeoutTest(unittest.TestCase):
    def test_20_scan_deadline(self):
        fetcher.clear_scan_deadline()
        self.assertEqual(fetcher.time_left(), float("inf"))
        self.assertFalse(fetcher.out_of_time())
        fetcher.set_scan_deadline(time.time() + 5)
        try:
            self.assertTrue(fetcher.out_of_time(10))
            self.assertLess(fetcher.time_left(), 6)
        finally:
            fetcher.clear_scan_deadline()
        self.assertLess(scanner.SOURCE_BUDGET_SEC, scanner.SOURCE_TIMEOUT_SEC)

    def test_21_junk_reasons(self):
        common.junk_reasons_reset()
        cards = [{"source": "meshok", "title": "Значок Nike", "description": "", "price": 100, "url": "u1"},
                 {"source": "meshok", "title": "Поло Nike", "description": "носил", "price": 900, "url": "u2"}]
        clean, junk = common.enrich_and_filter(cards, query="Поло Nike")
        self.assertEqual(len(clean), 1)
        self.assertEqual(junk, 1)
        reasons = common.junk_reasons_snapshot("meshok")
        self.assertEqual(reasons[0]["reason"], "цена < 200 ₽")


if __name__ == "__main__":
    unittest.main()
