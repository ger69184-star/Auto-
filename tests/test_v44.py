"""
Тесты Auto-Avito v4.4 «Как в 4.1, только чище»:
  * загрузка выдачи как в 4.1: основной профиль (data/avito_profile + avito_cookies.json), куки не вырезаются,
    гостевой режим — по желанию; CSS в браузере не режется; повтор с чистой сессией при блоке;
  * мусор: носки, бельё, постельное, пледы, полотенца, парфюм, чехлы — по главному слову заголовка; порог 300 ₽;
  * лоты из чужих категорий / блоков рекомендаций в выдачу не попадают;
  * перекупы: магазин на площадке, 3+ объявления продавца в выдаче, типовые фразы, профиль после догрузки.
"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import avito, common, config, db, fetcher, guest_engine, matcher, settings
from tests.test_all import SAMPLE_RAF_SIMONS_HTML


def _card(title, price=5000, eid="1", seller="", desc="носил аккуратно", **kw):
    d = {"source": "avito", "external_id": eid, "title": title, "description": desc, "params": "", "price": price,
         "url": f"https://www.avito.ru/moskva/odezhda_obuv_aksessuary/x_{eid}", "images": [], "seller": seller}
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
            patch.object(config, "BROWSER_PROFILE_DIR", base / "avito_profile"),
        ]
        for p in self.patches:
            p.start()
        guest_engine._CFG_CACHE[0] = 0.0
        db.init_db()
        guest_engine.reset_all()

    def tearDown(self):
        guest_engine.reset_all()
        fetcher.clear_scan_deadline()
        for p in self.patches:
            p.stop()
        guest_engine._CFG_CACHE[0] = 0.0
        self.tmp.cleanup()


class JunkTest(unittest.TestCase):
    def test_01_non_clothing_titles_are_junk(self):
        for t in ("Носки Stone Island", "Набор носков Nike 5 пар", "Постельное бельё Ralph Lauren",
                  "Комплект постельного белья Tommy Hilfiger", "Трусы Calvin Klein 3 шт", "Боксеры Hugo Boss",
                  "Плед Burberry", "Полотенце Versace", "Наволочки Armani", "Духи Tom Ford", "Чехол iPhone Supreme",
                  "Покрывало Dolce Gabbana", "Носочки Adidas"):
            junk, reason = matcher.is_junk_listing(common.enrich_item(_card(t)))
            self.assertTrue(junk, t)
            self.assertIn("не одежда", reason, t)

    def test_02_real_clothes_not_junk(self):
        for t in ("Худи Stone Island + носки в подарок", "Куртка Barbour", "Кроссовки Nike Air Max носок белый",
                  "Гольф Ralph Lauren свитер", "Брюки карго Stone Island", "Леггинсы Nike Pro",
                  "Пуховик The North Face Nuptse"):
            junk, reason = matcher.is_junk_listing(common.enrich_item(_card(t)))
            self.assertFalse(junk, (t, reason))

    def test_03_price_threshold_300(self):
        self.assertTrue(matcher.is_junk_listing(common.enrich_item(_card("Футболка Barbour", 250)))[0])
        self.assertFalse(matcher.is_junk_listing(common.enrich_item(_card("Футболка Barbour", 350)))[0])

    def test_04_relaxed_fallback_never_returns_home_goods(self):
        cards = [_card("Stone Island сумка", 6000, "a1")]
        clean, _ = common.enrich_and_filter(cards, query="stone island", item_type="footwear", strict_junk=False)
        self.assertEqual(clean, [])
        cards = [_card("Stone Island сумка", 6000, "a2")]
        clean, _ = common.enrich_and_filter(cards, query="stone island сумка", item_type="footwear", strict_junk=False)
        self.assertEqual(len(clean), 1)


class CategoryAndJsonTest(unittest.TestCase):
    def test_05_foreign_category(self):
        self.assertFalse(avito.foreign_category("https://www.avito.ru/moskva/odezhda_obuv_aksessuary/hudi_1234567890"))
        self.assertTrue(avito.foreign_category("https://www.avito.ru/moskva/mebel_i_interer/postelnoe_bele_1234567890"))
        self.assertTrue(avito.foreign_category("https://www.avito.ru/spb/detskaya_odezhda_i_obuv/kurtka_1234567890"))
        self.assertFalse(avito.foreign_category("https://www.avito.ru/1234567890"))

    def test_06_json_seller_and_recommendations(self):
        body = ('{"items":['
                '{"id":1110001111,"title":"Куртка Stone Island","urlPath":"/moskva/odezhda_obuv_aksessuary/kurtka_1110001111",'
                '"priceDetailed":{"value":5500},"iva":{"UserInfoStep":[{"payload":{"sellerName":"Brand Store","isShop":true}}]}},'
                '{"id":2220002222,"title":"Постельное бельё Versace","urlPath":"/moskva/mebel_i_interer/postelnoe_2220002222",'
                '"priceDetailed":{"value":2500}},'
                '{"id":3330003333,"title":"Худи Stone Island","urlPath":"/moskva/odezhda_obuv_aksessuary/hudi_3330003333",'
                '"priceDetailed":{"value":4500},"seller":{"name":"Иван","id":"abc"}}]}')
        html = '<html><body><script type="application/json">' + body + "</script></body></html>"
        items = {i["external_id"]: i for i in avito._parse_search_html(html, config.AVITO_BASE)}
        self.assertNotIn("2220002222", items)  # чужая категория
        self.assertEqual(items["1110001111"]["seller"], "Brand Store")
        self.assertTrue(items["1110001111"]["seller_is_shop"])
        self.assertEqual(items["3330003333"]["seller"], "Иван")
        self.assertEqual(items["3330003333"]["seller_id"], "abc")
        self.assertFalse(items["3330003333"]["seller_is_shop"])


class ResellerTest(TmpBase):
    def test_07_repeat_seller_shop_and_markers_filtered(self):
        cards = [_card("Худи Stone Island", 5000, str(i), seller="Kirill", desc="размер L") for i in range(3)]
        cards += [_card("Куртка Barbour", 6000, "s1", seller="Аня", seller_is_shop=True),
                  _card("Свитшот Carhartt", 3000, "m1", seller="Петя", desc="В наличии все размеры, отправка в день заказа"),
                  _card("Джинсы Levis 501", 2500, "ok1", seller="Олег", desc="носил сам, мне мал")]
        clean, junk = common.enrich_and_filter(cards, query="")
        self.assertEqual([c["external_id"] for c in clean], ["ok1"])
        self.assertEqual(junk, 5)
        reasons = " ".join(r["reason"] for r in common.junk_reasons_snapshot("avito"))
        self.assertIn("перекуп/магазин", reasons)

    def test_08_hide_resellers_off_keeps_them(self):
        settings.save_settings({**settings.load_settings(), "hide_resellers": False})
        cards = [_card("Худи Stone Island", 5000, str(i), seller="Kirill", desc="размер L") for i in range(3)]
        clean, _ = common.enrich_and_filter(cards, query="")
        self.assertEqual(len(clean), 3)
        self.assertTrue(all(c["seller_type"] == "shop" and c["seller_listings_in_scan"] == 3 for c in clean))

    def test_09_deep_reseller_reason(self):
        self.assertTrue(common.deep_reseller_reason({"seller_new_ads": 30}))
        self.assertTrue(common.deep_reseller_reason({"seller_active_ads": 80, "seller_household": 0}))
        self.assertEqual(common.deep_reseller_reason({"seller_active_ads": 80, "seller_household": 3}), "")
        self.assertEqual(common.deep_reseller_reason({"seller": "Мария", "seller_active_ads": 6}), "")
        # частник с «разбором гардероба»: 3 лота — оставляем, 5 — уже перекуп
        self.assertEqual(common.reseller_reason({"seller_type": "private"}, 3), "")
        self.assertTrue(common.reseller_reason({"seller_type": "private"}, 5))


class MainProfileTest(TmpBase):
    def test_10_main_profile_by_default(self):
        prof = guest_engine.POOL.current()
        self.assertEqual(prof.name, "main")
        self.assertEqual(prof.browser_dir, Path(config.BROWSER_PROFILE_DIR))
        self.assertEqual(guest_engine.POOL.report_block(prof), 0.0)  # не «остывает», не переключается
        self.assertEqual(guest_engine.POOL.current().name, "main")
        self.assertEqual(guest_engine.limiter("avito").max_slots(), 1)
        self.assertEqual(guest_engine.status()["mode"], "main")

    def test_11_cookies_kept_in_main_profile(self):
        recs = [{"name": "sx", "value": "1"}, {"name": "ssid", "value": "2"}, {"name": "sessid", "value": "3"},
                {"name": "u", "value": "4"}]
        n = fetcher.inject_browser_cookies(recs)
        self.assertEqual(n, 4)
        names = {r["name"] for r in fetcher.load_saved_cookie_records()[0]}
        self.assertEqual(names, {"sx", "ssid", "sessid", "u"})
        self.assertTrue(fetcher.has_saved_cookies())
        # гостевой режим: «sx»/«ssid» — антибот-куки гостя, их больше не вырезаем
        self.assertEqual({r["name"] for r in guest_engine.strip_auth_cookies(recs)}, {"sx", "ssid", "u"})

    def test_12_guest_mode_removed(self):
        # v5.1: гостевой режим удалён — всегда основной профиль, ключ настроек больше не хранится
        settings.save_settings({**settings.load_settings(), "guest_mode": True})
        self.assertNotIn("guest_mode", settings.load_settings())
        self.assertFalse(hasattr(guest_engine, "guest_mode"))
        self.assertEqual(guest_engine.POOL.current().name, "main")

    def test_13_css_not_blocked(self):
        self.assertNotIn("stylesheet", guest_engine.BLOCK_TYPES_SEARCH)
        self.assertIn("image", guest_engine.BLOCK_TYPES_SEARCH)

    def test_14_classic_pipeline_http_then_browser(self):
        blocked = fetcher.BlockedError("Avito включил антибот-защиту (HTTP 403)", status_code=403)
        browser_calls = []

        def fake_browser(urls, **kw):
            browser_calls.append(len(urls))
            return [SAMPLE_RAF_SIMONS_HTML] * len(urls), "browser:chrome", [], [("ok", SAMPLE_RAF_SIMONS_HTML)] * len(urls)

        with patch.object(avito.AvitoHttpSession, "get", side_effect=blocked), \
             patch.object(avito.AvitoHttpSession, "warmup", return_value=None), \
             patch.object(avito, "_fetch_urls_via_browser", side_effect=fake_browser):
            r = avito.scan_avito_pipeline(query="RAF Simons", pages=1)
        self.assertEqual(len(r["items"]), 2)
        self.assertIn("browser", r["engine"])
        self.assertEqual(browser_calls, [len(r["urls_scanned"])])
        f = r["fetch"]
        self.assertEqual(f["profile"], "main")
        self.assertEqual(f["captchas"], 1)
        self.assertEqual(f["first_try"], f["pages_total"])

        resp = fetcher.SimpleResponse(status_code=200, text=SAMPLE_RAF_SIMONS_HTML, content=b"",
                                      url="https://www.avito.ru/all", headers={})
        browser_calls.clear()
        with patch.object(avito.AvitoHttpSession, "get", return_value=resp), \
             patch.object(avito.AvitoHttpSession, "warmup", return_value=None), \
             patch.object(avito, "_fetch_urls_via_browser", side_effect=fake_browser):
            r = avito.scan_avito_pipeline(query="RAF Simons", pages=1)
        self.assertEqual(browser_calls, [])
        self.assertEqual(r["engine"], "chrome_tls")
        self.assertEqual(len(r["items"]), 2)

    def test_15_main_profile_retries_once_with_clean_session(self):
        class R:
            def __init__(self, code, text):
                self.status_code, self.text, self.content, self.url, self.headers = code, text, b"", "https://www.avito.ru/x", {}

        class S:
            calls = 0
            cookies = None

            def get(self, *a, **k):
                S.calls += 1
                return R(403, "Доступ ограничен") if S.calls == 1 else R(200, SAMPLE_RAF_SIMONS_HTML)

            def close(self):
                pass

        sess = fetcher.AvitoHttpSession()
        self.assertEqual(sess.profile.name, "main")
        with patch.object(fetcher, "_create_raw_session", side_effect=lambda *a, **k: S()), \
             patch.object(fetcher.time, "sleep", return_value=None):
            r = sess.get("https://www.avito.ru/x")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(S.calls, 2)


if __name__ == "__main__":
    unittest.main()
