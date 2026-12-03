"""
Тесты Auto-Avito v3.6 «AI Guard»:
  * непрерывная оценка состояния 2..10 (больше не «у всех 6.5»), уверенность и сигналы, ручной/авто грейд;
  * 🤖 ИИ-антиреплика: жёсткие стоп-фразы, шифрование бренда, 2 независимые группы улик, строгость max/normal,
    доказательства оригинала, теги 🔴/🟡/🟢 и чек-лист;
  * выбор площадок: явный выбор главнее настроек, пусто → настройки → все;
  * «нет вещей нужного типа» → ближайшие совпадения вместо пустого скана; неизвестный размер не выкидывает лот;
  * отсев реплик при сохранении, фильтр ленты по вердикту ИИ, кириллический поиск, сохранение полного описания.
"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import common, config, db, fetcher, matcher, replica_ai, scanner, scheduler, settings

DEC = {"season_month_override": 12}


def assess(_cfg=None, **kw):
    base = {"source": "avito", "description": "", "price": 5000, "images": ["a", "b", "c"]}
    base.update(kw)
    common.enrich_item(base)
    cfg = dict(DEC)
    cfg.update(_cfg or {})
    return matcher.full_assessment(base, commission_pct=7.0, cfg=cfg)


def _res(src, items):
    return {
        "source": src, "items": items, "raw_found": len(items), "junk_filtered": 0, "clones_collapsed": 0,
        "clothing_count": 0, "footwear_count": 0, "engine": f"{src}-mock", "blocked": False, "warnings": [],
    }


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

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()


class ConditionV36Test(unittest.TestCase):
    def test_01_not_everything_is_6_5(self):
        cases = [
            ("Худи Carhartt", "Носил сезон, в хорошем состоянии", "M", 2500),
            ("Худи Carhartt", "В отличном состоянии, без дефектов", "Отличное", 2500),
            ("Джинсы Levis", "б/у", "", 900),
            ("Кроссовки NB 2002R", "Новые с биркой в коробке", "43 · Новое с биркой", 9000),
            ("Свитшот", "есть катышки", "Хорошее", 1500),
            ("Куртка TNF", "носил 3 сезона, есть потертости и пятно", "", 3000),
            ("Пуховик Moncler", "Почти новый, надевал пару раз", "Отличное", 40000),
            ("Куртка Stone Island", "", "", 25000),
        ]
        scores = [matcher.assess_condition(t, d, p, price=pr)["score_10"] for t, d, p, pr in cases]
        self.assertGreaterEqual(len(set(scores)), 6, scores)
        self.assertNotIn(6.5, scores[:2])
        self.assertEqual(scores[3], 10.0)
        self.assertLess(scores[5], 5.5)

    def test_02_platform_status_and_text(self):
        self.assertEqual(matcher.assess_condition("Куртка", "", "Состояние: Отличное")["score_10"], 8.5)
        self.assertEqual(matcher.assess_condition("Куртка", "", "Состояние: Хорошее")["score_10"], 7.0)
        self.assertEqual(matcher.assess_condition("Куртка", "", "Удовлетворительное")["grade"], "fair")
        worn = matcher.assess_condition("Куртка", "носил весь сезон, есть следы носки", "")
        self.assertLessEqual(worn["score_10"], 6.0)
        self.assertTrue(worn["signals"])
        like = matcher.assess_condition("Куртка", "как новая, один выход", "")
        self.assertEqual(like["grade"], "like_new")
        # «не носил» не считается признаком носки
        self.assertEqual(matcher.assess_condition("Кеды", "новые с биркой, ни разу не носил", "", price=4000)["grade"], "new_tag")

    def test_03_estimated_flag_and_price_prior(self):
        none = matcher.assess_condition("Кроссовки Nike", "", "", price=None)
        self.assertTrue(none["estimated"])
        self.assertIn("≈", none["short"])
        self.assertLess(none["confidence"], 40)
        pricey = matcher.assess_condition("Куртка Stone Island", "", "", price=30000)
        self.assertGreater(pricey["score_10"], 7.0)
        cheap = matcher.assess_condition("Куртка Stone Island", "", "", price=1500)
        self.assertEqual(cheap["score_10"], 7.0)  # дешевизна не «доказывает» износ
        shop = matcher.assess_condition("Кроссовки", "", "", seller_type="shop")
        self.assertGreaterEqual(shop["score_10"], 9.0)

    def test_04_mult_continuous(self):
        a = matcher.assess_condition("Куртка", "состояние 7/10")
        b = matcher.assess_condition("Куртка", "состояние 6/10")
        self.assertGreater(a["mult"], b["mult"])
        self.assertEqual(matcher.assess_condition("Куртка", "состояние 8/10")["mult"], 1.0)


class ReplicaAITest(unittest.TestCase):
    def test_05_hard_stop_phrase(self):
        r = assess(title="Футболка Balenciaga реплика", price=2000)
        self.assertEqual(r["ai"]["verdict"], "replica")
        self.assertTrue(r["ai"]["hard"])
        self.assertEqual(r["legit"]["light"], "red")
        self.assertFalse(r["fat"]["is_fat"])

    def test_06_obfuscation_and_size_run(self):
        r = assess(title="Худи Stоne Island", description="новая, бренд на фото", price=2900)  # «о» кириллическая
        self.assertEqual(r["ai"]["verdict"], "replica")
        self.assertIn("obfuscated", [t["id"] for t in r["ai"]["tags"]])
        self.assertEqual(replica_ai._mixed_script_tokens("Stоne Island"), ["Stоne"])

    def test_07_two_groups_required(self):
        # Одна дешевизна без других улик — «надо проверить», а не «явная реплика»
        cheap = assess(title="Пуховик Moncler Maya", description="Новый с биркой", price=6000)
        self.assertEqual(cheap["ai"]["verdict"], "check")
        # Дешевизна + каталожное фото + новый аккаунт без отзывов — явная реплика
        r = assess(title="Пуховик Moncler Maya", description="Новый с биркой", price=6000,
                   seller_since="2026-11", seller_reviews=0, catalog_photo=1)
        self.assertEqual(r["ai"]["verdict"], "replica")
        ids = [t["id"] for t in r["ai"]["tags"]]
        for t in ("cheap", "catalog", "new_acc"):
            self.assertIn(t, ids)

    def test_08_original_with_proof(self):
        r = assess(title="Куртка Stone Island soft shell",
                   description="Носил сам, куплена в ЦУМе, есть чек. Пару сезонов, без дефектов.",
                   price=18000, seller_since="2016-04", seller_reviews=45, catalog_photo=0)
        self.assertEqual(r["ai"]["verdict"], "original")
        self.assertLess(r["ai"]["prob"], 10)
        self.assertGreater(r["ai"]["confidence"], 80)
        self.assertEqual(r["legit"]["light"], "green")
        ids = [t["id"] for t in r["ai"]["tags"]]
        self.assertIn("proof", ids)
        self.assertIn("store", ids)

    def test_09_strictness_max_vs_normal(self):
        mx = assess(title="Худи BAPE shark", price=7000)
        self.assertEqual(mx["ai"]["verdict"], "check")
        self.assertEqual(mx["ai"]["strictness"], "max")
        self.assertIn("Gold Tag", mx["ai"]["tag_hint"])
        self.assertIn("ask_tag", [t["id"] for t in mx["ai"]["tags"]])
        nm = assess(_cfg={"replica_ai_strictness": "normal"}, title="Худи BAPE shark", price=7000)
        self.assertEqual(nm["ai"]["verdict"], "original")
        # Не хайп-бренд без улик — 🟢
        self.assertEqual(assess(title="Свитшот Carhartt WIP", price=2500)["ai"]["verdict"], "original")

    def test_10_unknowing_seller_softens(self):
        r = assess(title="Кофта с очками", description="вещи сына, разбираю шкаф", price=1500)
        self.assertNotEqual(r["ai"]["verdict"], "replica")
        self.assertIn("unknowing", [t["id"] for t in r["ai"]["tags"]])

    def test_11_disabled(self):
        r = assess(_cfg={"replica_ai_enabled": False}, title="Футболка Balenciaga реплика", price=2000)
        self.assertFalse(r["ai"]["enabled"])
        self.assertEqual(r["ai"]["verdict"], "")

    def test_12_checklist_and_summary(self):
        r = assess(title="Кроссовки Nike Air Jordan 1", description="Новые", price=4500)
        self.assertTrue(r["ai"]["checklist"])
        self.assertTrue(any("языке" in c for c in r["ai"]["checklist"]))
        self.assertTrue(r["ai"]["summary"])
        self.assertTrue(all({"id", "emoji", "text", "tone"} <= set(t) for t in r["ai"]["tags"]))


class SourcesAndScanTest(Base):
    def test_13_resolve_sources(self):
        self.assertEqual(config.resolve_scan_sources(["youla"], ["avito"]), ["youla"])
        self.assertEqual(config.resolve_scan_sources([], ["avito"]), ["avito"])
        self.assertEqual(config.resolve_scan_sources(["bad", ""], ["meshok"]), ["meshok"])
        self.assertEqual(config.resolve_scan_sources(None, []), list(config.ALL_SOURCES))
        self.assertEqual(config.resolve_scan_sources("Юла, мешок", None), ["youla", "meshok"])
        self.assertEqual(config.resolve_scan_sources("all", ["avito"]), list(config.ALL_SOURCES))

    def test_14_manual_scan_uses_selected_sources_even_if_disabled_in_settings(self):
        settings.save_settings({"sources_enabled": ["avito"]})
        called = []

        def run(src, *a, **k):
            called.append(src)
            return _res(src, [common.enrich_item({
                "source": src, "external_id": f"{src}1", "title": "Куртка Carhartt Detroit", "description": "носил аккуратно",
                "params": "", "price": 5000, "url": f"https://example/{src}/1", "images": [], "seller": f"s-{src}",
            })])

        with patch.object(scanner, "_run_source", side_effect=run):
            res = asyncio.run(scheduler.run_manual_scan({"query": "carhartt", "sources": ["meshok"]}))
        self.assertEqual(called, ["meshok"])
        self.assertEqual(res["sources"], ["meshok"])
        self.assertEqual(res["stored"], 1)

    def test_15_relaxed_fallback_when_nothing_of_type(self):
        cards = [{"source": "avito", "external_id": "x1", "title": "Stone Island сумка", "description": "",
                  "params": "", "price": 6000, "url": "https://example/x1", "images": []}]
        clean, junk = common.enrich_and_filter(cards, query="stone island сумка", item_type="footwear", strict_junk=False)
        self.assertEqual(len(clean), 1)
        self.assertTrue(clean[0]["relaxed_match"])
        self.assertEqual(junk, 0)
        # Мусор/реплика в «ближайшие совпадения» не попадает
        bad = [{"source": "avito", "external_id": "x2", "title": "Сумка Gucci реплика", "description": "",
                "params": "", "price": 3000, "url": "https://example/x2", "images": []}]
        clean2, junk2 = common.enrich_and_filter(bad, query="gucci", item_type="footwear")
        self.assertEqual(clean2, [])
        self.assertEqual(junk2, 1)
        # Есть нужный тип — несовпадающие считаются отсеянными, как раньше
        mixed = cards + [{"source": "avito", "external_id": "x3", "title": "Кроссовки Nike Air Max 90", "description": "",
                          "params": "", "price": 4000, "url": "https://example/x3", "images": []}]
        clean3, junk3 = common.enrich_and_filter([dict(c) for c in mixed], query="", item_type="footwear", strict_junk=False)
        self.assertEqual([c["external_id"] for c in clean3], ["x3"])
        self.assertEqual(junk3, 1)

    def test_16_relaxed_items_survive_type_filter_and_unknown_size(self):
        item = common.enrich_item({"source": "avito", "external_id": "r1", "title": "Куртка Stone Island", "description": "",
                                   "params": "", "price": 9000, "url": "https://example/r1", "images": []})
        item["relaxed_match"] = True
        _, _, ok = matcher.score_against_filter(dict(item), {"item_type": "footwear"}, cfg=dict(DEC))
        self.assertTrue(ok)
        # Размер не указан в объявлении — лот не выкидываем, а просим уточнить
        item2 = dict(item, relaxed_match=False, size="")
        score, reasons, ok2 = matcher.score_against_filter(item2, {"size": "M"}, cfg=dict(DEC))
        self.assertTrue(ok2)
        self.assertTrue(any("уточните" in r for r in reasons))
        _, _, ok3 = matcher.score_against_filter(dict(item, size="XL"), {"size": "M"}, cfg=dict(DEC))
        self.assertFalse(ok3)
        # Площадки фильтра больше не блокируют лот (раньше «Юла» ≠ «youla» → пустая выдача)
        y = dict(item, source="youla", relaxed_match=False)
        _, r4, ok4 = matcher.score_against_filter(y, {"sources": "avito"}, cfg=dict(DEC))
        self.assertTrue(ok4)
        self.assertTrue(any("не отмечена в фильтре" in r for r in r4))
        _, r5, ok5 = matcher.score_against_filter(dict(y), {"sources": "Юла"}, cfg=dict(DEC))
        self.assertTrue(ok5)
        self.assertFalse(any("не отмечена" in r for r in r5))

    def test_17_store_drops_replicas(self):
        rep = common.enrich_item({"source": "avito", "external_id": "rp", "title": "Худи Stоne Island", "description": "новая, бренд на фото",
                                  "params": "", "price": 2900, "url": "https://example/rp", "images": []})
        ok = common.enrich_item({"source": "avito", "external_id": "ok", "title": "Куртка Carhartt Detroit", "description": "носил аккуратно",
                                 "params": "", "price": 5000, "url": "https://example/ok", "images": []})
        settings.save_settings({"photo_check_scan": False})
        stored, _, _, _, _, _, replicas = scheduler.store_items_for_filter([dict(rep), dict(ok)], None)
        self.assertEqual((stored, replicas), (1, 1))
        settings.save_settings({"replica_ai_drop": False})
        stored2, _, _, _, _, _, replicas2 = scheduler.store_items_for_filter([dict(rep)], None)
        self.assertEqual((stored2, replicas2), (1, 0))
        self.assertEqual([x["external_id"] for x in db.list_listings(ai_verdict="replica")], ["rp"])
        self.assertEqual([x["external_id"] for x in db.list_listings(hide_fakes=True)], ["ok"])


class DbV36Test(Base):
    def test_18_full_description_not_overwritten_and_cyrillic_search(self):
        base = {"source": "avito", "external_id": "d1", "title": "Куртка Stone Island", "price": 9000,
                "url": "https://www.avito.ru/x_d1", "brand": "Stone Island", "category": "clothing", "location": "Москва"}
        full_desc = "Оригинал, куплена в ЦУМ, носил аккуратно один сезон. Есть катышки на рукавах. Размер L, замеры в фото."
        db.upsert_listing(dict(base, description=full_desc))
        db.upsert_listing(dict(base, description="Оригинал, куплена в ЦУМ", location=""))
        row = db.list_listings()[0]
        self.assertEqual(row["description"], full_desc)
        self.assertEqual(row["location"], "Москва")
        self.assertIn("катышки", row["nuances"])
        self.assertEqual(len(db.list_listings(q="КУРТКА")), 1)
        self.assertEqual(len(db.list_listings(q="stone")), 1)
        self.assertTrue(row["condition_signals"])
        self.assertIn("ai", row)
        self.assertIn(row["ai_verdict"], ("original", "check", "replica"))

    def test_19_manual_and_auto_condition(self):
        lid, _ = db.upsert_listing({"source": "avito", "external_id": "c1", "title": "Куртка Carhartt", "price": 5000,
                                    "description": "состояние 8/10", "url": "https://www.avito.ru/x_c1"})
        self.assertEqual(db.get_listing(lid)["condition_score"], 8.0)
        db.update_listing(lid, {"condition_grade": "fair"})
        l = db.get_listing(lid)
        self.assertEqual(l["condition_grade"], "fair")
        self.assertEqual(l["condition_confidence"], 100)
        db.update_listing(lid, {"condition_grade": ""})  # «🤖 Авто» снова
        self.assertEqual(db.get_listing(lid)["condition_grade"], "excellent")

    def test_20_settings_ai_keys(self):
        s = settings.load_settings()
        self.assertTrue(s["replica_ai_enabled"])
        self.assertEqual(s["replica_ai_strictness"], "max")
        self.assertTrue(s["replica_ai_drop"])
        s2 = settings.save_settings({"replica_ai_strictness": "bogus", "replica_ai_drop": "false"})
        self.assertEqual(s2["replica_ai_strictness"], "max")
        self.assertFalse(s2["replica_ai_drop"])


if __name__ == "__main__":
    unittest.main()
