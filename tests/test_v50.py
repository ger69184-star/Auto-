"""
Тесты Auto-Avito v5.0 «Smart Hunter»:
  * этап 1 — матрица запросов (🎯 свежие s=104 + коридор цены, 💎 опечатки/сленг, ❄ несезон 20 %), снайпер;
  * этап 2 — фильтр на лету (только деталь, размерная сетка, эмодзи-спам, цена магазина у «Новое»);
  * этап 3 — Enrichment_Score (ликвидность, незнающий продавец, риск «новое с биркой» без чека);
  * этап 4 — антифрод продавца (перекуп по профилю, бытовой профиль, замеры по пунктам, Hidden Gem);
  * этап 5 — нижняя граница рынка по базе → ⚡ Мгновенный выкуп, Telegram «Цена + Доставка = Итого»;
  * настройки hunter_* (нормализация), статистика триггеров в журнале сканов, отключение = план 4.5.
"""
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import avito, common, config, db, fetcher, hunter, scheduler, seller_trust, settings, telegram

logging.disable(logging.CRITICAL)


def _item(iid, title, price, desc="Носил аккуратно, состояние отличное, без дефектов.", **kw):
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
        hunter.reset_cfg_cache()
        hunter.stats_reset()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        hunter.reset_cfg_cache()
        self.tmp.cleanup()


class PlanTest(Base):
    def _plan(self, query, pages=2, mode="normal"):
        captured = []

        def fake(urls_plan, engine_mode, on_progress):
            captured.extend(urls_plan)
            return [], [], False, "test", {}

        with patch.object(avito, "classic_avito_pages", fake), patch.object(avito.guest_engine, "guest_mode", lambda: False):
            avito.scan_avito_pipeline(query, pages=pages, mode=mode, item_type="clothing")
        return captured

    def test_01_three_streams(self):
        plan = self._plan("stone island")
        labels = [lbl for _u, lbl in plan]
        fresh = [u for u, lbl in plan if lbl.startswith("🎯")]
        self.assertTrue(fresh and all("s=104" in u for u in fresh))
        self.assertIn("pmin=2600&pmax=11000", fresh[0])  # 0.15–0.65 × медианы
        self.assertTrue(any(lbl.startswith("💎 стон айленд") for lbl in labels))
        self.assertTrue(any(lbl.startswith("❄") for lbl in labels))  # декабрь → шорты/футболки
        self.assertTrue(any(lbl == "stone island (стр. 2)" for lbl in labels))  # основная глубина сохранена

    def test_02_sniper_only_fresh(self):
        plan = self._plan("stone island", mode="sniper")
        self.assertEqual(len(plan), 1)
        self.assertTrue(plan[0][1].startswith("🎯") and "s=104" in plan[0][0])

    def test_03_disabled_is_legacy(self):
        settings.save_settings({"hunter_enabled": False})
        labels = [lbl for _u, lbl in self._plan("stone island")]
        self.assertFalse(any(lbl[:1] in "🎯💎❄" for lbl in labels))
        self.assertEqual(len(labels), 2)


class PrefilterTest(Base):
    def k(self, title, desc="", price=3000, params=""):
        return hunter.prefilter({"title": title, "description": desc, "price": price, "params": params})[0]

    def test_04_parts_vs_missing_part(self):
        self.assertEqual(self.k("Stone Island патч", "патч без кофты"), "pf_parts")
        self.assertEqual(self.k("Nike Air Max 90", "коробка без кроссовок"), "pf_parts")
        self.assertEqual(self.k("Худи Stone Island", "без патча, носил сезон"), "")
        self.assertEqual(self.k("Кроссовки Nike", "только коробка помята, кроссовки идеал"), "")

    def test_05_size_grid_emoji_retail(self):
        self.assertEqual(self.k("Кроссовки Nike Air Force 1", "Размеры: 36-45 в наличии"), "pf_size_grid")
        self.assertEqual(self.k("Худи Carhartt", "S, M, L, XL"), "pf_size_grid")
        self.assertEqual(self.k("Футболка", "размер 46-54"), "pf_size_grid")
        self.assertEqual(self.k("Куртка Stone Island", "размер 48-50, носил"), "")
        self.assertEqual(self.k("Футболка Stone Island S/M"), "")
        self.assertEqual(self.k("🔥💣 Nike Air Max ✅👟"), "pf_emoji")
        self.assertEqual(self.k("Nike Air Max 🔥"), "")
        self.assertEqual(self.k("Новые кроссовки Nike Dunk", price=4990), "pf_retail_price")
        self.assertEqual(self.k("Худи Carhartt", price=2499, params="Состояние: Новое"), "pf_retail_price")
        self.assertEqual(self.k("Худи Carhartt", "носил", 2490, "Состояние: Б/у"), "")

    def test_06_no_badge_price_cut(self):
        from app.matcher import value_adjustments

        mult, tags = value_adjustments("Stone Island", "Худи Stone Island", "без патча", "clothing")
        self.assertAlmostEqual(mult, 0.7)
        self.assertIn("без патча −30%", tags)


class EnrichmentTest(Base):
    def test_07_score_and_order(self):
        base = {"brand": "Stone Island", "title": "Куртка Stone Island", "size": "L", "est_profit": 6000, "price": 5000,
                "market_est": 15000, "description": "носил"}
        plain, _ = hunter.enrichment_score(dict(base))
        unin, _ = hunter.enrichment_score({**base, "description": "вещи мужа, разбираю гардероб"})
        niche, _ = hunter.enrichment_score({**base, "brand": "Rick Owens", "title": "Куртка Rick Owens"})
        risky, _ = hunter.enrichment_score({**base, "description": "новое с биркой", "price": 3000})
        self.assertGreater(unin, plain)
        self.assertGreater(plain, niche)
        self.assertLess(risky, plain)
        order = hunter.enrichment_order([{**base, "external_id": "a"}, {**base, "external_id": "b", "hunter_instant": True,
                                                                         "est_profit": 1000}])
        self.assertEqual(order[0]["external_id"], "b")  # ⚡ всегда первым в очередь догрузки


class TrustTest(Base):
    base = {"title": "Куртка Stone Island", "brand": "Stone Island", "description": "носил сезон", "seller": "Иван"}

    def test_08_reseller_profile_household_gem(self):
        res = seller_trust.compute_trust({**self.base, "seller_brand_ads": 7, "seller_cat_ads": 5, "seller_branded_ads": 7})
        self.assertTrue(res["reseller_profile"])
        self.assertNotEqual(res["level"], "red")  # скрываем из «Жира», но не удаляем
        hh = seller_trust.compute_trust({**self.base, "seller_brand_ads": 1, "seller_branded_ads": 1, "seller_household": 4})
        self.assertTrue(hh["household_profile"])
        self.assertTrue(any(f["points"] == 30 for f in hh["flags"]))
        gem = seller_trust.compute_trust({**self.base, "title": "Куртка стон айленд"})
        self.assertEqual(gem["gem"], "стон айленд")
        self.assertIsNotNone(common.deep_reseller_reason({**self.base, "seller_brand_ads": 11, "seller_household": 0}))
        self.assertFalse(common.deep_reseller_reason({**self.base, "seller_brand_ads": 7, "seller_household": 0}))

    def test_09_profile_stats_and_measurements(self):
        ps = hunter.profile_stats(["Куртка Stone Island"] * 4 + ["Худи Stone Island", "Шкаф", "Коляска"],
                                  "Stone Island", "Куртка Stone Island")
        self.assertEqual(ps["seller_brand_ads"], 5)
        self.assertEqual(ps["seller_cat_ads"], 4)
        d = ("Продаю куртку Stone Island, оригинал.\nПлечи: 50 см\nГрудь: 60 см\nРукав: 65 см\nДлина: 72 см\n"
             "Состояние отличное, без дефектов, отправлю Авито Доставкой.")
        self.assertTrue(hunter.reseller_description(d))
        self.assertFalse(hunter.reseller_description(
            "Куртка в отличном состоянии, носил один сезон, замеры: плечи: 50, грудь: 60, рукав: 65, длина: 72 — пишите"))


class InstantTest(Base):
    def _seed(self):
        market = [_item(f"m{i}", f"Куртка Stone Island soft shell {i}", p)
                  for i, p in enumerate([14000, 15000, 15500, 16000, 17000, 18000, 25000])]
        scheduler.store_items_for_filter(market, None)
        hunter.stats_reset()

    def _get(self, iid):
        return next(x for x in db.list_listings(limit=100, commission_pct=7) if x["external_id"] == iid)

    def test_10_instant_buy_flow(self):
        self._seed()
        batch = [_item("a1", "Куртка Stone Island soft shell", 5500),
                 _item("a2", "Куртка стон айленд мужская", 6000, location="Тамбов", desc="вещи мужа, разбираю гардероб"),
                 _item("a3", "Шорты Stone Island", 2500),
                 _item("a4", "Куртка Stone Island", 14500)]
        scheduler.store_items_for_filter(batch, None)
        a1, a2, a3, a4 = (self._get(k) for k in ("a1", "a2", "a3", "a4"))
        self.assertTrue(a1["hunter"]["instant"])
        self.assertEqual(a1["hunter"]["floor"], 15500)  # средняя 5 самых дешёвых курток
        self.assertEqual(a1["hunter"]["total"], 5500 + 180)  # цена + ПВЗ Авито Доставки
        self.assertFalse(a4["hunter"].get("instant"))
        self.assertTrue(a2["hunter"]["gem"] and a2["hunter"]["geo"] and a2["hunter"]["uninformed"])
        self.assertTrue(a3["hunter"]["arbitrage"])
        self.assertFalse(a3["is_fat"])  # ❄ не смешиваем с «Жиром»
        snap = hunter.stats_snapshot()
        self.assertEqual(snap.get("instant"), 2)
        self.assertEqual(snap.get("gems"), 1)
        self.assertIn("⚡ Мгновенный выкуп: 2", hunter.stats_text())
        self.assertEqual({x["external_id"] for x in db.list_listings(hunter="instant", commission_pct=7)}, {"a1", "a2"})
        self.assertEqual(db.list_listings(sort="hunter", commission_pct=7)[0]["hunter"].get("instant"), True)

    def test_11_telegram_message(self):
        self._seed()
        scheduler.store_items_for_filter([_item("a1", "Куртка Stone Island soft shell", 5500)], None)
        it = self._get("a1")
        it["trust_score"] = 80
        cfg = settings.load_settings()
        text, markup = telegram.build_instant_message(it, cfg)
        self.assertIn("Цена 5 500 ₽ + Доставка 180 ₽ = <b>Итого 5 680 ₽</b>", text)
        self.assertIn("Готов оформить Авито Доставкой прямо сейчас", text)
        self.assertEqual(markup["inline_keyboard"][0][0]["url"], it["url"])
        self.assertFalse(telegram.instant_qualifies(it, cfg))  # Telegram выключен
        cfg.update({"tg_enabled": True, "tg_token": "x", "tg_chat_id": "1"})
        self.assertTrue(telegram.instant_qualifies(it, cfg))
        it["trust_score"] = 50
        self.assertFalse(telegram.instant_qualifies(it, cfg))  # доверие < 65

    def test_12_scan_log_stats(self):
        db.add_scan_log({"mode": "filter", "query_label": "x", "hunter_stats": "💎 Hidden Gems: 3"})
        self.assertEqual(db.list_scan_logs(1)[0]["hunter_stats"], "💎 Hidden Gems: 3")


class SettingsTest(Base):
    def test_13_normalize(self):
        s = settings.load_settings()
        self.assertTrue(s["hunter_enabled"])
        self.assertEqual(s["hunter_instant_trust"], 65)
        settings.save_settings({"hunter_fresh_lo": 0.9, "hunter_fresh_hi": 0.2, "hunter_liq_hype": "abc",
                                "hunter_msg_template": "x" * 900, "hunter_gems": "false"})
        s = settings.load_settings()
        self.assertLess(s["hunter_fresh_lo"], s["hunter_fresh_hi"])
        self.assertEqual(s["hunter_liq_hype"], 1.3)
        self.assertLessEqual(len(s["hunter_msg_template"]), 500)
        self.assertFalse(s["hunter_gems"])


if __name__ == "__main__":
    unittest.main()
