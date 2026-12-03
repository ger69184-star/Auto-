"""
Тесты Auto-Avito v3.0 (Multi-Marketplace):
  * анти-ложные срабатывания фильтра мусора (пальто, 48-50, «реплики не предлагать», Margiela Replica);
  * грейды 8.5/10, нюансы «пятнистый», бренды MM6 / DRKSHDW, коэффициенты линеек и материалов;
  * парсинг выдачи и карточек Юлы и Мешка (аукцион, число ставок, цена в копейках);
  * параллельный скан площадок с моками, схлопывание кросс-постов, режим «🔥 Весь жир»;
  * HTTP API v3: /api/sources, фильтр по площадке, статистика by_source, CSV, пересчёт оценок.
"""
import asyncio
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import requests
import uvicorn

from app import common, config, db, fetcher, main, matcher, meshok, scanner, scheduler, settings, youla

YOULA_SEARCH_HTML = """<html><body><div id="app"><ul>
<li><div class="card"><a href="/moskva/muzhskaya-odezhda/kurtki/kurtka-stone-island-soft-shell-65f1a2b3c4d5e6f7a8b9c0d1">
<img src="https://cdn2.youla.io/files/images/360_360_out/65/f1/65f1a2b3c4d5e6f7a8b9c0d1.jpg" alt="Куртка Stone Island">
<span data-test-block="ProductName">Куртка Stone Island soft shell</span>
<div data-test-component="Price">9 500 ₽</div></a></div></li>
<li><div class="card"><a href="/moskva/muzhskaya-odezhda/obuv/krossovki-new-balance-990v5-65f1a2b3c4d5e6f7a8b9c0d2">
<img src="https://cdn1.youla.io/files/images/360_360_out/65/f1/b.jpg" alt="NB">
<span data-test-block="ProductName">Кроссовки New Balance 990v5 Made in USA</span>
<div data-test-component="Price">7 000 ₽</div></a></div></li>
<li><div class="card"><a href="/moskva/elektronika/telefony/iphone-13-65f1a2b3c4d5e6f7a8b9c0d3">
<span data-test-block="ProductName">iPhone 13</span><div>30 000 ₽</div></a></div></li>
</ul></div></body></html>"""

YOULA_ITEM_HTML = """<html><head><script type="application/ld+json">{"@type":"Product","name":"Куртка Stone Island Soft Shell-R",
"description":"Оригинал, бирки на месте, состояние 9/10, размер L","image":["https://cdn2.youla.io/files/images/780_780/65/f1/a.jpg"],
"offers":{"@type":"Offer","price":"9500","priceCurrency":"RUB"}}</script></head>
<body><h1>Куртка Stone Island Soft Shell-R</h1><div data-test-block="Description">Оригинал, бирки на месте, состояние 9/10, размер L</div></body></html>"""

MESHOK_SEARCH_HTML = """<html><body><table>
<tr><td><a href="/item/301234567_Куртка_Stone_Island"><img src="https://meshok.net/i/301234567.jpg" alt="Куртка Stone Island"></a></td>
<td><a href="/item/301234567_Куртка_Stone_Island">Куртка Stone Island Ghost Piece</a> <span>фото: 5</span></td>
<td><span class="price">9 000 ₽</span> Ставок: 3</td></tr>
<tr><td><a href="/item/301234568_Ботинки"><img src="https://meshok.net/i/301234568.jpg" alt="Ботинки"></a></td>
<td><a href="/item/301234568_Ботинки">Ботинки Dr. Martens 1460</a></td><td><span class="price">4 500 руб.</span> Купить сейчас</td></tr>
</table></body></html>"""

MESHOK_ITEM_HTML = """<html><body><h1>Куртка Stone Island Ghost Piece</h1>
<div>Текущая ставка: <span itemprop="price" content="9000">9 000 ₽</span></div><div>Ставок: 3</div><div>История ставок</div>
<div id="description">Оригинал, размер M, состояние отличное</div>
<table><tr><th>Размер</th><td>M</td></tr></table><a href="/user/12345">Иван</a></body></html>"""


def _item(src, iid, title, price, desc="Оригинал, личная вещь, состояние отличное", deal_type="fixed", bids=0, **kw):
    d = {
        "source": src, "external_id": iid, "title": title, "description": desc, "params": "",
        "price": price, "url": f"https://example/{src}/{iid}", "image_url": "", "images": [],
        "location": "Москва", "seller": f"seller-{iid}", "seller_rating": "", "has_delivery": True,
        "posted_at": "", "image_hash": "", "deal_type": deal_type, "bids": bids,
    }
    d.update(kw)
    return common.enrich_item(d) if hasattr(common, "enrich_item") else d


def _source_result(src, items, raw=None, blocked=False, warnings=None):
    c = sum(1 for i in items if i.get("category") == "clothing")
    return {
        "source": src, "items": items, "raw_found": raw if raw is not None else len(items), "junk_filtered": 0,
        "clones_collapsed": 0, "clothing_count": c, "footwear_count": len(items) - c,
        "engine": f"{src}-mock", "blocked": blocked, "warnings": warnings or [],
    }


class V3Base(unittest.TestCase):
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
        fetcher.reset_http_session(clear_disk=True)
        db.init_db()

    def tearDown(self):
        fetcher.reset_http_session(clear_disk=True)
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()


class MatcherV3Test(V3Base):
    def junk(self, title, desc="", price=5000):
        return matcher.is_junk_listing({"title": title, "description": desc, "price": price})[0]

    def test_01_no_false_positives(self):
        self.assertFalse(self.junk("Пальто Acne Studios шерсть"))
        self.assertFalse(self.junk("Полупальто Yves Saint Laurent"))
        self.assertFalse(self.junk("Куртка Stone Island", "Размер 48-50, садится 1:1, коробка не оригинальная"))
        self.assertFalse(self.junk("Maison Margiela Replica GAT кеды 42"))
        self.assertFalse(self.junk("Куртка CP Company", "Отправлю услугами СДЭК"))
        self.assertFalse(self.junk("Худи Rick Owens", "Оригинал. Реплики не предлагать, есть копия чека"))

    def test_02_real_junk(self):
        self.assertTrue(self.junk("Паль Stone Island"))
        self.assertTrue(self.junk("Кроссовки Nike", "Качество 1:1, размеры 41-45"))
        self.assertTrue(self.junk("Худи Balenciaga", "размеры 46-52 в наличии"))
        self.assertTrue(self.junk("Куртка в стиле Stone Island"))

    def test_03_condition_and_nuances(self):
        self.assertEqual(matcher.assess_condition("Куртка", "Состояние 8.5/10")["grade"], "excellent")
        self.assertEqual(matcher.assess_condition("Куртка", "Состояние 9.5/10")["grade"], "like_new")
        self.assertEqual(matcher.detect_nuances("Куртка", "Камуфляж пятнистый, катышков нет"), [])
        self.assertTrue(matcher.detect_nuances("Куртка", "Есть пятно на рукаве"))

    def test_04_brands_and_value_multipliers(self):
        self.assertEqual(matcher.detect_brand("Футболка MM6 оверсайз"), "MM6 Maison Margiela")
        self.assertEqual(matcher.detect_brand("Худи DRKSHDW черное"), "Rick Owens DRKSHDW")
        mult_sp, _ = matcher.value_adjustments("Stone Island", "Куртка Stone Island Shadow Project", "", "clothing")
        mult_base, _ = matcher.value_adjustments("Stone Island", "Куртка Stone Island", "", "clothing")
        self.assertGreater(mult_sp, mult_base)
        mult_usa, _ = matcher.value_adjustments("New Balance", "New Balance 990v5 Made in USA", "", "footwear")
        self.assertGreater(mult_usa, 1.2)

    def test_05_auction_economics_and_fat(self):
        listing = {
            "source": "meshok", "title": "Пуховик Stone Island", "description": "Оригинал, состояние отличное, размер L",
            "price": 9000, "brand": "Stone Island", "category": "clothing", "size": "L", "has_delivery": True,
            "deal_type": "auction", "bids": 6,
        }
        res = matcher.full_assessment(listing, commission_pct=7.0, cfg=settings.load_settings())
        econ, fat = res["econ"], res["fat"]
        self.assertTrue(econ["is_auction"])
        self.assertGreaterEqual(econ["expected_buy"], 9000)  # с 6 ставками цена вырастет
        self.assertEqual(econ["ship_cost"], config.SOURCES["meshok"]["ship_cost"])
        self.assertEqual(fat["is_fat"], fat["fat_score"] >= 50)
        self.assertIn("risk", res["auth"])

    def test_05b_fake_seller_never_fat(self):
        """Размерный ряд + «качество люкс» по цене ниже рынка -> высокий риск пали и НЕ «жир»."""
        cfg = settings.load_settings()
        fake = matcher.full_assessment({"title": "Худи Balenciaga оверсайз", "description": "Размеры 46-52 в наличии, качество люкс",
                                        "price": 4000, "brand": "Balenciaga", "category": "clothing", "source": "avito"}, 7.0, cfg)
        self.assertEqual(fake["auth"]["level"], "high")
        self.assertFalse(fake["fat"]["is_fat"])
        self.assertLess(fake["fat"]["fat_score"], 50)
        real = matcher.full_assessment({"title": "Куртка Stone Island", "description": "Размер 48-50, оригинал, личная вещь",
                                        "price": 9000, "brand": "Stone Island", "category": "clothing", "source": "avito"}, 7.0, cfg)
        self.assertEqual(real["auth"]["level"], "low")
        self.assertTrue(real["fat"]["is_fat"])

    def test_06_price_parsing(self):
        self.assertEqual(common.price_from_text("3500.00 р."), 3500)
        self.assertEqual(common.price_from_text("1 299,50 руб."), 1299)
        self.assertEqual(common.price_from_text("12,5 тыс"), 12500)
        self.assertEqual(common.price_from_text("35\u205f000\u00a0₽"), 35000)


class ParsersV3Test(V3Base):
    def test_07_youla_parsing(self):
        items = youla.parse_search_html(YOULA_SEARCH_HTML)
        self.assertEqual([i["external_id"][-2:] for i in items], ["d1", "d2"])  # электроника отброшена
        self.assertEqual(items[0]["price"], 9500)
        self.assertEqual(items[0]["location"], "Москва")
        self.assertTrue(items[0]["image_url"].startswith("https://cdn2.youla.io"))
        self.assertEqual(items[1]["category_hint"], "footwear")
        url = youla.build_search_url("moskva", "stone island", 2, 1000, 20000)
        self.assertIn("price%5D%5Bfrom%5D=100000", url)  # копейки
        self.assertIn("page=2", url)
        it = youla.parse_item_html(YOULA_ITEM_HTML, "https://youla.ru/moskva/muzhskaya-odezhda/kurtki/x-65f1a2b3c4d5e6f7a8b9c0d1")
        self.assertEqual(it["price"], 9500)
        self.assertEqual(it["brand"], "Stone Island")
        self.assertEqual(it["size"], "L")

    def test_08_meshok_parsing(self):
        items = meshok.parse_search_html(MESHOK_SEARCH_HTML)
        self.assertEqual(len(items), 2)
        self.assertEqual((items[0]["deal_type"], items[0]["bids"]), ("auction", 3))
        self.assertEqual(len(items[0]["images"]), 5)
        self.assertEqual((items[1]["deal_type"], items[1]["price"]), ("fixed", 4500))
        it = meshok.parse_item_html(MESHOK_ITEM_HTML, "https://meshok.net/item/301234567_x")
        self.assertEqual(it["price"], 9000)
        self.assertEqual(it["deal_type"], "auction")
        self.assertEqual(it["bids"], 3)  # «Текущая ставка: 9 000 ₽» не путаем с числом ставок
        self.assertEqual(it["size"], "M")
        self.assertEqual(config.source_from_url("https://meshok.net/item/1"), "meshok")
        self.assertEqual(config.source_from_url("https://youla.ru/moskva/x"), "youla")


class ScannerV3Test(V3Base):
    def _mocks(self):
        si_avito = _item("avito", "a1", "Куртка Stone Island Ghost Piece", 9000)
        si_youla = _item("youla", "y1", "Куртка Stone Island Ghost Piece", 9050)  # кросс-пост той же вещи
        nb = _item("youla", "y2", "Кроссовки New Balance 990v5 Made in USA", 6500)
        auc = _item("meshok", "m1", "Пуховик Moncler Maya", 12000, deal_type="auction", bids=2)
        return {
            "avito": _source_result("avito", [si_avito]),
            "youla": _source_result("youla", [si_youla, nb]),
            "meshok": _source_result("meshok", [auc]),
        }

    def test_09_parallel_scan_and_cross_posts(self):
        mocks = self._mocks()
        with patch.object(scanner, "_run_source", side_effect=lambda src, *a, **k: mocks[src]):
            res = scanner.scan_marketplaces({"query": "stone island"}, ["avito", "youla", "meshok"], "normal")
        self.assertEqual(res["cross_posts_collapsed"], 1)
        self.assertEqual(len(res["items"]), 3)
        self.assertEqual(set(res["by_source"]), {"avito", "youla", "meshok"})
        kept = [i for i in res["items"] if "Ghost" in i["title"]][0]
        self.assertEqual(kept["source"], "avito")  # самый дешёвый

    def test_10_source_failure_isolated(self):
        mocks = self._mocks()

        def run(src, *a, **k):
            if src == "youla":
                raise RuntimeError("boom")
            return mocks[src]

        with patch.object(scanner, "_run_source", side_effect=run):
            res = scanner.scan_marketplaces({"query": "x"}, ["avito", "youla", "meshok"], "normal")
        self.assertEqual(len(res["items"]), 2)
        self.assertTrue(any("Юла" in w or "youla" in w.lower() for w in res["warnings"]))

    def test_11_disabled_sources_respected(self):
        settings.save_settings({"sources_enabled": ["avito"]})
        mocks = self._mocks()
        called = []
        with patch.object(scanner, "_run_source", side_effect=lambda src, *a, **k: called.append(src) or mocks[src]):
            # v3.6: пустой выбор → площадки из настроек
            scanner.scan_marketplaces({"query": "x"}, [], "normal")
        self.assertEqual(called, ["avito"])
        called.clear()
        with patch.object(scanner, "_run_source", side_effect=lambda src, *a, **k: called.append(src) or mocks[src]):
            # v3.6: явный выбор пользователя главнее настроек (раньше пересечение давало не те площадки)
            scanner.scan_marketplaces({"query": "x"}, ["youla", "meshok"], "normal")
        self.assertEqual(sorted(called), ["meshok", "youla"])

    def test_12_fat_mode_end_to_end(self):
        mocks = self._mocks()
        with patch.object(scanner, "_run_source", side_effect=lambda src, *a, **k: mocks[src]):
            res = asyncio.run(scheduler.run_manual_scan({"query": "", "mode": "fat", "item_type": "both"}))
        self.assertFalse(res.get("skipped"))
        self.assertEqual(res["stored"], 3)
        self.assertIn("by_source", res)
        self.assertGreaterEqual(res["fat_count"], 1)
        self.assertTrue(res["top_fat"])
        fat_ids = {x["id"] for x in res["top_fat"]}
        rows = db.list_listings(fat_only=True, sort="fat", limit=50)
        self.assertEqual(fat_ids, {r["id"] for r in rows})
        self.assertTrue(all(r["is_fat"] for r in rows))
        self.assertEqual(len(db.list_listings(source="meshok")), 1)
        self.assertEqual(db.list_listings(deal_type="auction")[0]["source"], "meshok")
        stats = db.get_stats()
        self.assertEqual(stats["by_source"], {"avito": 1, "youla": 1, "meshok": 1})
        self.assertEqual(stats["fat_count"], len(rows))
        logs = db.list_scan_logs(5)
        self.assertEqual(logs[0]["mode"], "fat")


class ApiV3Test(V3Base):
    def test_13_http_api_v3(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="error"))
        th = threading.Thread(target=server.run, daemon=True)
        th.start()
        base = f"http://127.0.0.1:{port}"
        for _ in range(50):
            try:
                if requests.get(f"{base}/api/health", timeout=1).ok:
                    break
            except Exception:
                time.sleep(0.1)
        try:
            srcs = requests.get(f"{base}/api/sources", timeout=5).json()
            self.assertEqual([s["id"] for s in srcs], ["avito", "youla", "meshok"])

            for it in (
                _item("avito", "a1", "Куртка Stone Island", 8000),
                _item("meshok", "m1", "Пуховик Moncler", 15000, deal_type="auction", bids=1),
            ):
                it.setdefault("filter_id", None)
                it.setdefault("score", 50)
                it.setdefault("reasons", [])
                db.upsert_listing(it)

            only_meshok = requests.get(f"{base}/api/listings?source=meshok", timeout=5).json()
            self.assertEqual(len(only_meshok), 1)
            self.assertEqual(only_meshok[0]["source_label"], config.SOURCES["meshok"]["label"])
            self.assertIn("fat_score", only_meshok[0])
            self.assertIn("fake_risk", only_meshok[0])

            st = requests.get(f"{base}/api/stats", timeout=5).json()
            self.assertEqual(st["by_source"], {"avito": 1, "meshok": 1})

            csv_text = requests.get(f"{base}/api/export/listings.csv", timeout=5).text
            header = csv_text.splitlines()[0]
            self.assertIn("Площадка", header)
            self.assertIn("Весь жир", header)

            saved = requests.post(f"{base}/api/settings", json={"ship_cost_meshok": 900, "sources_enabled": ["avito", "meshok", "bad"]}, timeout=5).json()
            self.assertEqual(saved["ship_cost_meshok"], 900)
            self.assertEqual(saved["sources_enabled"], ["avito", "meshok"])
            again = requests.get(f"{base}/api/listings?source=meshok", timeout=5).json()[0]
            self.assertEqual(again["ship_cost"], 900)

            status = requests.get(f"{base}/api/scan/status", timeout=5).json()
            self.assertEqual(status["sources_enabled"], ["avito", "meshok"])

            async def fake_filter_scan(f):
                return {"raw_found": 2, "junk_filtered": 0, "stored": 2, "newly_added": 2, "clothing_stored": 2,
                        "footwear_stored": 0, "fat_count": 1, "engine": "mock", "blocked": False,
                        "by_source": {}, "sources": ["avito"], "warnings": []}

            fid = requests.post(f"{base}/api/filters", json={"name": "SI", "brands": "Stone Island", "sources": "avito,meshok"}, timeout=5).json()["id"]
            self.assertEqual(db.get_filter(fid)["sources"], "avito,meshok")
            with patch.object(scheduler, "run_filter_scan", side_effect=fake_filter_scan):
                r = requests.post(f"{base}/api/filters/{fid}/run", timeout=5).json()
            self.assertEqual(r["fat_count"], 1)
            self.assertEqual(db.list_scan_logs(1)[0]["mode"], "filter")
        finally:
            server.should_exit = True
            th.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
