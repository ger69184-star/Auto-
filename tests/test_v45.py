"""
Тесты Auto-Avito v4.5 «Подбор как в 3.x, только лучше»:
  * эталонный набор (tests/corpus_v45.py): нормальные вещи частников показываются, мусор/реплики/перекупы — нет;
  * план запросов как в 3.x: основной запрос на всю глубину, «народные» не вытесняют бренды, ротация запросов
    «по умолчанию», умный потолок цены;
  * предохранители от ошибок парсинга (категория в ссылках, «продавец»/«магазин» у половины выдачи);
  * дубли фото: без цепочек, только тот же бренд, заглушки и однотонные картинки не прячут лоты;
  * каталожное фото + чек / личный гардероб — не 🔴; миграция настроек.
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import avito, common, config, db, fetcher, guest_engine, matcher, scanner, settings, vision
from tests.corpus_v45 import BAD, GOOD


def _card(i, title, price, desc, **kw):
    d = {"source": "avito", "external_id": str(2000000000 + i), "title": title, "description": desc, "params": "",
         "price": price, "url": f"https://www.avito.ru/moskva/odezhda_obuv_aksessuary/x_{2000000000 + i}",
         "images": ["https://img/1.jpg", "https://img/2.jpg", "https://img/3.jpg"], "image_url": "https://img/1.jpg",
         "seller": f"seller{i}", "location": "Москва", "has_delivery": True}
    d.update(kw)
    return d


class TmpBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.patches = [
            patch.object(db, "DB_PATH", base / "test.db"),
            patch.object(settings, "SETTINGS_PATH", base / "settings.json"),
            patch.object(config, "COOKIES_PATH", base / "avito_cookies.json"),
            patch.object(fetcher, "COOKIES_PATH", base / "avito_cookies.json"),
        ]
        for p in self.patches:
            p.start()
        guest_engine._CFG_CACHE[0] = 0.0
        db.init_db()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        guest_engine._CFG_CACHE[0] = 0.0
        self.tmp.cleanup()


def _visible(cards):
    clean, _ = common.enrich_and_filter(cards, query="")
    ids = {c["external_id"] for c in clean}
    out = []
    for c in cards:
        if c["external_id"] not in ids:
            continue
        _, _, ok = matcher.score_against_filter(c, {})
        if ok and c.get("ai_verdict") != "replica":
            out.append(c["title"])
    return out


class CorpusTest(TmpBase):
    def test_01_good_items_shown(self):
        shown = _visible([_card(i, *t) for i, t in enumerate(GOOD)])
        self.assertGreaterEqual(len(shown), len(GOOD) - 2, set(t[0] for t in GOOD) - set(shown))

    def test_02_bad_items_hidden(self):
        shown = _visible([_card(500 + i, *t) for i, t in enumerate(BAD)])
        self.assertEqual(shown, [])

    def test_03_catalog_photo_with_proof_not_red(self):
        c = common.enrich_item(_card(900, "Пуховик Moncler новый", 30000, "Новый, размер 2, оригинал, куплен в ЦУМ, есть чек",
                                     catalog_photo=1))
        matcher.score_against_filter(c, {})
        self.assertNotEqual(c["legit"], "red")
        c = common.enrich_item(_card(901, "Худи Stone Island", 3000, "Новое", catalog_photo=1))
        matcher.score_against_filter(c, {})
        self.assertEqual(c["legit"], "red")  # хайп + каталожное фото + никаких доказательств — по-прежнему 🔴


class QueryPlanTest(TmpBase):
    def test_04_single_query_full_depth_no_folk(self):
        self.assertFalse(settings.load_settings()["folk_queries"])
        self.assertEqual(avito._plan_queries("stone island", item_type="both"), ["stone island"])
        urls = []

        def fake(plan, engine_mode, on_progress, **kw):
            urls.extend(plan)
            return [], [], False, "chrome_tls", {}

        with patch.object(avito, "classic_avito_pages", side_effect=fake):
            avito.scan_avito_pipeline(query="stone island", pages=4)
        # v5.1: основной запрос на всю глубину, но цена поделена на полосы без пересечений:
        # 🎯 зона сделок (4+1 стр.) и верх до умного потолка (4 стр.)
        deal = [(u, lbl) for u, lbl in urls if lbl.startswith("🎯 stone island")]
        top = [(u, lbl) for u, lbl in urls if lbl.startswith("stone island 11000–27000")]
        self.assertEqual(len(deal), 5)
        self.assertEqual(len(top), 4)
        self.assertTrue(all("q=stone%20island" in u for u, _ in deal + top))
        self.assertIn("p=4", top[3][0])
        self.assertIn("pmin=11000&pmax=27000", top[0][0])

    def test_05_folk_never_evicts_brands(self):
        q = avito._plan_queries("carhartt, stussy, nike, stone island, ralph lauren, barbour", item_type="both", folk=True)
        self.assertEqual(q, ["carhartt", "stussy", "nike", "stone island", "ralph lauren", "barbour"])
        q = avito._plan_queries("stone island", item_type="both", folk=True)
        self.assertEqual(q[0], "stone island")
        self.assertLessEqual(len(q), 3)

    def test_06_default_query_rotation(self):
        a = avito._plan_queries("", item_type="both")
        self.assertEqual(len(a), 4)
        fake = {"items": [], "raw_found": 0, "junk_filtered": 0, "engine": "chrome_tls", "warnings": []}
        with patch.object(scanner, "_run_source", return_value=fake):
            scanner.scan_marketplaces({"query": ""}, ["avito"])  # пустой запрос — скан сдвигает ротацию
        b = avito._plan_queries("", item_type="both")
        self.assertNotEqual(a, b)
        seen = set()
        for _ in range(40):
            avito.advance_rotation()
            seen.update(avito._plan_queries("", item_type="clothing"))
        self.assertGreaterEqual(len(seen), 25)
        for qq in seen:
            self.assertTrue(matcher.detect_brand(qq), qq)

    def test_07_smart_price_cap(self):
        cap = avito.smart_price_cap("stone island", None)
        self.assertTrue(20000 <= cap <= 32000, cap)
        self.assertEqual(avito.smart_price_cap("stone island", 9000), 9000)
        self.assertIsNone(avito.smart_price_cap("carhartt, nike", None))
        self.assertIsNone(avito.smart_price_cap("куртка зимняя", None))
        settings.save_settings({**settings.load_settings(), "smart_price_cap": False})
        self.assertIsNone(avito.smart_price_cap("stone island", None))

    def test_08_settings_migration(self):
        Path(settings.SETTINGS_PATH).write_text(json.dumps({"folk_queries": True, "hide_high_fake": True}), encoding="utf-8")
        s = settings.load_settings()
        self.assertFalse(s["folk_queries"])
        self.assertTrue(s["hide_high_fake"])
        settings.save_settings({"folk_queries": True})
        self.assertTrue(settings.load_settings()["folk_queries"])  # после миграции выбор пользователя уважается


class SafetyTest(TmpBase):
    def test_09_unknown_category_format_keeps_items(self):
        items = [{"external_id": str(i), "url": f"https://www.avito.ru/moskva/novaya_kategoriya/x_{1000000000 + i}"}
                 for i in range(10)]
        with patch.object(avito, "_parse_search_html_raw", return_value=items):
            self.assertEqual(len(avito._parse_search_html("<html></html>")), 10)

    def test_10_seller_artifacts_ignored(self):
        cards = [_card(i, f"Худи Carhartt {i}", 2500 + i * 10, "размер L", seller="Документы проверены") for i in range(6)]
        cards += [_card(10 + i, f"Свитер Ralph Lauren {i}", 1800 + i * 10, "размер M", seller="Kolya") for i in range(6)]
        clean, _ = common.enrich_and_filter(cards, query="")
        self.assertEqual(len(clean), 12)  # «Kolya» — 50 % выдачи: это сбой парсинга, а не перекуп
        cards = [_card(30 + i, f"Худи Carhartt {i}", 2500 + i * 10, "размер L", seller_is_shop=True) for i in range(10)]
        clean, _ = common.enrich_and_filter(cards, query="")
        self.assertEqual(len(clean), 10)

    def test_11_json_type_profile_not_shop(self):
        name, sid, shop = avito._json_seller({"iva": {"UserInfoStep": [{"payload": {"type": "profile", "name": "Аня"}}]}})
        self.assertFalse(shop)
        _, _, shop = avito._json_seller({"seller": {"type": "shop", "name": "X"}})
        self.assertTrue(shop)


class PhotoDupesTest(TmpBase):
    def _store(self, rows):
        ids = []
        for i, (h, seller, brand) in enumerate(rows):
            lid, _ = db.upsert_listing({"source": "avito", "external_id": f"d{i}", "title": f"Вещь {brand} {i}", "price": 1000,
                                        "url": f"https://www.avito.ru/x_{i}", "seller": seller, "brand": brand,
                                        "image_hash": h, "category": "clothing"})
            ids.append(lid)
        return ids

    def test_12_no_chaining_and_brand_guard(self):
        base = 0x0F0F0F0F0F0F0F0F
        chain = [base ^ ((1 << (3 * k)) - 1) for k in range(1, 6)]  # каждый следующий в 3 битах от предыдущего
        rows = [(f"{base:016x}", "a", "Nike")] + [(f"{h:016x}", f"s{k}", "Nike") for k, h in enumerate(chain)]
        rows.append((f"{base:016x}", "z", "Stone Island"))  # то же фото, другой бренд — не копия
        self._store(rows)
        r = db.refresh_photo_dupes()
        hidden = [x for x in db.list_listings(include_banned=True, limit=50) if x.get("dup_of")]
        # union-find склеил бы всю цепочку (5 копий спрятано); «звезда» — только реальные пары
        self.assertLessEqual(r["copies"], 3)
        self.assertLessEqual(len(hidden), 3)
        self.assertNotIn("Stone Island", " ".join(x["title"] for x in hidden))

    def test_13_flat_hash_and_placeholder_ignored(self):
        self.assertFalse(vision.informative_hash("0000000000000000"))
        self.assertFalse(vision.informative_hash("ffffffffffffffff"))
        self.assertTrue(vision.informative_hash("0f0f0f0f0f0f0f0f"))
        rows = [("0000000000000001", f"s{i}", "Nike") for i in range(5)]
        rows += [("0f0f0f0f0f0f0f0f", f"p{i}", "Carhartt") for i in range(9)]  # одна картинка у 9 лотов — заглушка
        self._store(rows)
        db.refresh_photo_dupes()
        self.assertEqual([x for x in db.list_listings(include_banned=True, limit=50) if x.get("dup_of")], [])
        items = [{"price": 1000 + i, "image_hash": "0f0f0f0f0f0f0f0f", "brand": "Nike"} for i in range(9)]
        out, hidden = vision.collapse_photo_dupes(items)
        self.assertEqual((len(out), hidden), (9, 0))


class JunkWordsTest(unittest.TestCase):
    def test_14_clothing_words_not_confused(self):
        for t in ("Штормовка Stone Island", "Стрингер Nike", "Nike Air Max 95 подушка целая", "Кроссовки Nike подушка"):
            self.assertEqual(matcher.non_clothing_title(t), "", t)
        for t in ("Шторы Burberry", "Стринги Calvin Klein", "Коврик Supreme"):
            self.assertTrue(matcher.non_clothing_title(t), t)


if __name__ == "__main__":
    unittest.main()
