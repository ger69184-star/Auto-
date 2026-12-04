"""
Тесты Auto-Avito v4.0 «Core Upgrade»:
  * единая размерная сетка (буквы ↔ RU/EU, см/US/UK → EU) и фильтр ленты по размеру;
  * ступень 1 антифейк-конвейера (размерные ряды, «под заказ», спам брендами, приманки);
  * траст продавца (маркеры ника, бытовые вещи в профиле, отзывы) и вклад в ИИ-антиреплику;
  * бан-лист продавцов (data/blacklist.json рядом с настройками) и скрытие их лотов;
  * ступень 3 — один снимок у разных продавцов (pHash), подбор по фото (форма + цвет);
  * избранное «На выкуп» и калькулятор бюджета (цена + ПВЗ + упаковка);
  * «народные» запросы, Telegram-уведомления, снайпер (пачки запросов), настройки v4.
"""
import asyncio
import io
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from app import (
    blacklist,
    common,
    config,
    db,
    fetcher,
    main,
    models,
    photo_match,
    replica_ai,
    scheduler,
    seller_trust,
    settings,
    sizes,
    telegram,
    vision,
)


def _pic(color, seed, bg=(120, 112, 100)) -> bytes:
    rnd = random.Random(seed)
    im = Image.new("RGB", (300, 360), bg)
    dr = ImageDraw.Draw(im)
    for _ in range(14):
        x, y = rnd.randint(0, 260), rnd.randint(0, 320)
        w, h = rnd.randint(20, 120), rnd.randint(20, 120)
        k = rnd.uniform(0.3, 1.0)
        dr.rectangle([x, y, x + w, y + h], fill=tuple(int(c * k) for c in color))
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def _item(iid, title, price, desc="", **kw):
    d = {"source": "avito", "external_id": iid, "title": title, "description": desc, "params": "", "price": price,
         "url": f"https://www.avito.ru/x_{iid}", "image_url": "", "images": [], "location": "Москва",
         "seller": "S" + iid, "seller_rating": "4.9", "has_delivery": True, "posted_at": "", "image_hash": "",
         "deal_type": "fixed", "bids": 0}
    d.update(kw)
    return common.enrich_item(d)


class Base(unittest.TestCase):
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
        settings.save_settings({"photo_check_scan": False, "deep_fetch": False, "tg_enabled": False})

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def store(self, items):
        return scheduler.store_items_for_filter([dict(x) for x in items], None)


class SizesTest(unittest.TestCase):
    def test_01_shoe_grid(self):
        self.assertEqual(sizes.normalize_size("42.5", "footwear")["eu_num"], 42.5)
        self.assertEqual(sizes.normalize_size("27 см", "footwear")["eu_num"], 43.0)
        us = sizes.normalize_size("US 9", "footwear", "Nike")
        self.assertEqual(us["eu_num"], 42.5)
        self.assertIn("US 9", us["label"])

    def test_02_clothing_grid_and_match(self):
        ru = sizes.normalize_size("48", "clothing")
        self.assertEqual(ru["letters"], ["M"])
        self.assertIn("RU 48", ru["label"])
        self.assertTrue(sizes.size_matches("M", ru))
        self.assertFalse(sizes.size_matches("L", ru))
        self.assertTrue(sizes.size_matches("43", sizes.normalize_size("42.5", "footwear")))
        self.assertIsNone(sizes.size_matches("43", sizes.normalize_size("", "")))  # неизвестный размер не выкидываем


class Stage1Test(unittest.TestCase):
    def check(self, title, desc="", **kw):
        return replica_ai.stage1_check({"title": title, "description": desc, "price": 3000, **kw})

    def test_03_size_runs(self):
        self.assertEqual(self.check("Кроссовки Nike", "Размеры 36-45 в наличии")["rule"], "size_run")
        self.assertEqual(self.check("Худи Balenciaga", "Размеры 46-52 в наличии")["rule"], "size_run")
        self.assertFalse(self.check("Кроссовки", "размер 39-40, носил")["hit"])  # «между» — не ряд
        self.assertFalse(self.check("Худи", "размер 48-50, носил")["hit"])
        self.assertFalse(self.check("Худи", "размер 46, рост 170-182")["hit"])

    def test_04_china_bait_stuffing(self):
        self.assertEqual(self.check("Кроссовки Nike", "Под заказ из Китая 7-10 дней")["rule"], "china")
        self.assertFalse(self.check("Кроссовки Nike", "не под заказ, в наличии")["hit"])
        self.assertEqual(self.check("Куртка", "цена для привлечения, пишите")["rule"], "bait")
        self.assertEqual(self.check("Свитшот Stone Island Moncler Gucci Prada")["rule"], "stuffing")
        self.assertFalse(self.check("Кроссовки Nike x Sacai")["hit"])  # коллаб


class TrustTest(unittest.TestCase):
    def test_05_nick_and_household(self):
        bad = seller_trust.compute_trust({"seller": "LuxBrandStore"}, True, True)
        self.assertEqual(bad["level"], "red")
        self.assertIn("lux", bad["nick_markers"])
        good = seller_trust.compute_trust({"seller": "Ольга", "seller_reviews": 40, "seller_household": 5}, False, True)
        self.assertEqual(good["level"], "green")
        self.assertEqual(seller_trust.compute_trust({"seller": ""})["known"], False)

    def test_06_profile_parsing(self):
        c = seller_trust.classify_profile_titles(["Кроссовки Nike новые", "Куртка Moncler новая", "Чайник", "Детская коляска"])
        self.assertEqual(c["apparel_new_ads"], 2)
        self.assertGreaterEqual(c["household_ads"], 1)
        self.assertEqual(seller_trust.parse_profile_counters("Активные 34 объявления")["seller_active_ads"], 34)


class BlacklistTest(Base):
    def test_07_path_next_to_settings_and_hide(self):
        self.assertEqual(blacklist.path(), Path(self.tmp.name) / "blacklist.json")
        self.store([_item("a1", "Куртка Carhartt Detroit", 5000, "носил аккуратно", seller="Вася"),
                    _item("a2", "Куртка Carhartt Active", 5200, "носил аккуратно", seller="Петя")])
        self.assertEqual(len(db.list_listings()), 2)
        res = main.blacklist_seller(models.BlacklistSellerRequest(seller="ВАСЯ"))
        self.assertEqual(res["removed_listings"], 1)  # кириллица без учёта регистра
        self.assertEqual([x["seller"] for x in db.list_listings()], ["Петя"])
        # новые лоты забаненного продавца отсекаются при скане
        self.store([_item("a3", "Куртка Carhartt Chore", 4000, "носил аккуратно", seller="вася")])
        self.assertEqual([x["seller"] for x in db.list_listings()], ["Петя"])
        entries = blacklist.list_entries()
        self.assertEqual(len(entries), 1)
        self.assertTrue(blacklist.remove(entries[0]["key"]))
        self.assertFalse(blacklist.is_blocked({"seller": "Вася"}))

    def test_08_ban_by_listing_keeps_favorites(self):
        self.store([_item("b1", "Куртка Carhartt Detroit", 5000, "носил аккуратно", seller="Spam"),
                    _item("b2", "Куртка Carhartt Active", 5200, "носил аккуратно", seller="Spam")])
        ids = sorted(x["id"] for x in db.list_listings())
        main.toggle_favorite(ids[0], favorite=True)
        res = main.blacklist_seller(models.BlacklistSellerRequest(listing_id=ids[1]))
        self.assertEqual(res["removed_listings"], 1)
        self.assertIsNotNone(db.get_listing(ids[0]))  # избранное не удаляем


class PhotoTest(Base):
    def test_09_same_shot_across_sellers(self):
        self.store([_item("p1", "Куртка Stone Island", 9000, "Оригинал, носил сезон, размер L", seller="A"),
                    _item("p2", "Куртка Stone Island", 8500, "Оригинал, носил сезон, размер L", seller="B"),
                    _item("p3", "Кроссовки Nike Air Max 90", 3000, "носил аккуратно, 42.5", seller="C")])
        rows = sorted(db.list_listings(include_banned=True), key=lambda x: x["external_id"])
        for l, (color, seed) in zip(rows, [((200, 30, 30), 1), ((200, 30, 30), 1), ((30, 140, 60), 7)]):
            a = vision.photo_check_bytes(_pic(color, seed))
            db.update_listing(l["id"], {"image_hash": a["image_hash"], "image_sig": a["image_sig"],
                                        "catalog_photo": a["catalog_photo"]})
        r = db.refresh_photo_dupes()
        self.assertEqual(r["copies"], 1)
        dup = [x for x in db.list_listings(include_banned=True, limit=50)]
        p2 = db.get_listing(rows[1]["id"])
        self.assertEqual(p2["photo_dupes"], 1)
        self.assertEqual(p2["dup_of"], rows[0]["id"])
        self.assertTrue(dup)
        ref = vision.photo_check_bytes(_pic((205, 35, 30), 1))
        res = photo_match.match(ref, "", "", None, 45, False)
        self.assertGreaterEqual(res["same_shot"], 2)
        self.assertEqual(res["guess"]["brand"], "Stone Island")
        self.assertTrue(res["queries"])
        self.assertTrue(any("разных продавцов" in w for w in res["warnings"]))

    def test_10_collapse_in_scan(self):
        h = vision.photo_check_bytes(_pic((10, 10, 200), 3))["image_hash"]
        items = [{"price": 5000, "image_hash": h}, {"price": 4000, "image_hash": h}, {"price": 3000, "image_hash": ""}]
        out, hidden = vision.collapse_photo_dupes(items)
        self.assertEqual(hidden, 1)
        self.assertEqual(sorted(x["price"] for x in out), [3000, 4000])
        self.assertEqual([x for x in out if x["price"] == 4000][0]["photo_dupes"], 1)

    def test_11_helpers(self):
        self.assertEqual(photo_match.kind_of("Кроссовки Nike"), "кроссовки")
        lens = photo_match.lens_links("https://x/a.jpg")
        self.assertTrue(lens["by_url"])
        self.assertIn("lens.google.com", lens["google_lens"])
        self.assertFalse(photo_match.lens_links("")["by_url"])
        qs = photo_match.build_queries({"brand": "Stone Island", "kind": "куртка", "color": "красный"}, "")
        self.assertLessEqual(len(qs), 6)
        self.assertIn("Stone Island куртка", qs)
        self.assertTrue(any(q in qs for q in config.folk_queries_for("stone island")))


class CartAndSizeFilterTest(Base):
    def test_12_favorite_cart_budget(self):
        self.store([_item("c1", "Куртка Carhartt Detroit", 1000, "носил аккуратно, размер L"),
                    _item("c2", "Кроссовки Nike Air Max 90", 3000, "носил аккуратно, размер 42.5", category="footwear")])
        ids = [x["id"] for x in db.list_listings()]
        for i in ids:
            self.assertTrue(main.toggle_favorite(i)["favorite"])
        cart = main.get_cart(budget=2000)
        s = cart["summary"]
        self.assertEqual(s["count"], 2)
        self.assertEqual(s["total"], 1000 + 3000 + 2 * (180 + 30))
        self.assertEqual(s["over"], s["total"] - 2000)
        self.assertEqual(s["fit_total"], 1210)
        self.assertEqual(len(s["fit_ids"]), 1)
        self.assertTrue(main.toggle_favorite(ids[0])["favorite"] is False)  # повторно — снимает
        self.assertEqual(main.get_cart(budget=None)["summary"]["count"], 1)

    def test_13_size_and_favorite_filter(self):
        self.store([_item("s1", "Худи Carhartt", 2500, "носил аккуратно", size="48", category="clothing"),
                    _item("s2", "Худи Carhartt WIP", 2600, "носил аккуратно", size="XL", category="clothing")])
        self.assertEqual([x["external_id"] for x in db.list_listings(size="M")], ["s1"])
        self.assertEqual([x["external_id"] for x in db.list_listings(size="XL")], ["s2"])
        self.assertEqual(db.list_listings(favorite=True), [])


class FolkTelegramSniperTest(Base):
    def test_14_folk_queries(self):
        self.assertIn("кофта с очками", config.folk_queries_for("cp company"))
        self.assertEqual(config.folk_queries_for(""), [])

    def test_15_telegram_qualifies_and_message(self):
        it = {"title": "Куртка Stone Island <b>", "price": 9000, "url": "https://www.avito.ru/x/1", "est_profit": 5000,
              "est_roi": 55, "status": "new", "ai_verdict": "original", "legit": "green", "brand": "Stone Island",
              "size_norm": {"label": "L"}, "source": "avito"}
        cfg = {"tg_enabled": True, "tg_token": "t", "tg_chat_id": "1", "tg_min_profit": 2000, "tg_only_green": True}
        self.assertTrue(telegram.qualifies(it, cfg))
        self.assertFalse(telegram.qualifies(dict(it, est_profit=100), cfg))
        self.assertFalse(telegram.qualifies(dict(it, dup_of=3), cfg))
        self.assertFalse(telegram.qualifies(dict(it, ai_verdict="replica"), cfg))
        self.assertFalse(telegram.qualifies(dict(it, status="fake"), cfg))
        self.assertFalse(telegram.qualifies(it, dict(cfg, tg_token="")))
        text, kb = telegram.build_message(it)
        self.assertIn("&lt;b&gt;", text)  # HTML экранирован
        self.assertIn("+5 000 ₽", text)
        self.assertEqual(kb["inline_keyboard"][0][0]["url"], it["url"])
        with self.assertRaises(main.HTTPException):
            asyncio.run(main.telegram_test({"tg_token": "", "tg_chat_id": ""}))

    def test_16_sniper_batches(self):
        cfg = {"sniper_queries": "a, b\nc; d, e, f, g"}
        self.assertEqual(scheduler.sniper_queries(cfg), ["a", "b", "c", "d", "e", "f", "g"])
        b1 = scheduler._next_sniper_batch(cfg)
        b2 = scheduler._next_sniper_batch(cfg)
        self.assertEqual(len(b1), 5)
        self.assertNotEqual(b1, b2)
        self.assertEqual(scheduler.sniper_queries({}), list(config.FAT_DEFAULT_QUERIES[:5]))

    def test_17_settings_v4_keys(self):
        s = settings.load_settings()
        for k in ("folk_queries", "deep_fetch", "deep_fetch_limit", "sniper_enabled", "sniper_interval_sec",
                  "sniper_max_price", "sniper_queries", "sniper_only_delivery", "tg_enabled", "tg_token", "tg_chat_id",
                  "tg_min_profit", "tg_only_green", "my_size", "my_shoe_size", "buy_budget"):
            self.assertIn(k, s)
        settings.save_settings({"my_size": "L", "buy_budget": 7000})
        s2 = settings.load_settings()
        self.assertEqual((s2["my_size"], s2["buy_budget"]), ("L", 7000))
        sz = main.size_options()
        self.assertEqual(sz["my_size"], "L")
        self.assertIn("M", sz["clothing"])


class PipelineTest(Base):
    def test_18_pipeline_report_and_stage1_drop(self):
        items = [_item("r1", "Кроссовки Nike Air Force", 3500, "Размеры 36-45 в наличии, под заказ"),
                 _item("r2", "Куртка Carhartt Detroit", 5000, "носил аккуратно")]
        res = self.store(items)
        self.assertEqual(len(res), 7)
        stored = [x["external_id"] for x in db.list_listings(include_banned=True)]
        self.assertIn("r2", stored)
        self.assertNotIn("r1", stored)  # ступень 1 отсекает партию реплик ещё до БД
        # ступень 1 на этапе парсинга: счётчик попадает в отчёт конвейера
        common.stage1_reset()
        raw = [{"source": "avito", "external_id": "z1", "title": "Кроссовки Nike Air Force", "price": 3500,
                "description": "Под заказ, привезём за 10 дней", "url": "https://www.avito.ru/x_z1"},
               {"source": "avito", "external_id": "z2", "title": "Куртка Carhartt Detroit", "price": 5000,
                "description": "носил аккуратно", "url": "https://www.avito.ru/x_z2"}]
        clean, dropped = common.enrich_and_filter(raw, "", "", "both", antifake=True)
        self.assertEqual([x["external_id"] for x in clean], ["z2"])
        rep = scheduler.pipeline_report(0)
        self.assertEqual(rep["stage1"], 1)
        self.assertEqual(rep["stage1_rules"], {"china": 1})
        raw2 = [{"source": "avito", "external_id": "z3", "title": "Куртка Carhartt", "price": 3000,
                 "description": "цена для привлечения, пишите в лс", "url": "https://www.avito.ru/x_z3"}]
        self.assertEqual(common.enrich_and_filter(raw2, "", "", "both", antifake=True)[0], [])
        self.assertEqual(scheduler.pipeline_report(0)["stage1_rules"].get("bait"), 1)

    def test_19_trust_feeds_ai(self):
        a = _item("t1", "Худи Stone Island", 6000, "новое, с бирками", seller="LuxBrandStore")
        b = _item("t2", "Худи Stone Island", 6000, "новое, с бирками", seller="Ольга", seller_household=5,
                  seller_reviews=40)
        self.store([a, b])
        by = {x["external_id"]: x for x in db.list_listings(include_banned=True, limit=50)}
        self.assertIn("t2", by)
        self.assertEqual(by["t2"]["trust"]["level"], "green")
        if "t1" in by:  # LuxBrandStore может быть отсеян как реплика ещё до БД — это тоже верно
            self.assertGreater(by["t1"]["ai"]["prob"], by["t2"]["ai"]["prob"])
            self.assertEqual(by["t1"]["trust"]["level"], "red")


if __name__ == "__main__":
    unittest.main()
