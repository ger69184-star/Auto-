"""
v5.9: Юла через REST-ленту (с запасными путями), любая цена в поиске, большая база вещей (app/catalog),
поумневший ИИ (справочник в знаниях и досье, выбор модели 2B / 4B встроенного ИИ).
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from app import (
    blind_hunt,
    catalog,
    common,
    config,
    db,
    fetcher,
    hunt_ai,
    hunter,
    local_ai,
    matcher,
    query_intent,
    settings,
    youla,
)
from app.fetcher import BlockedError

FIX = Path(__file__).parent / "fixtures" / "youla"
NOW = 1796000000


def rest_fixture() -> dict:
    return json.loads((FIX / "rest_wardrobe.json").read_text(encoding="utf-8"))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.patches = [
            patch.object(db, "DB_PATH", base / "test.db"),
            patch.object(settings, "SETTINGS_PATH", base / "settings.json"),
            patch.object(config, "COOKIES_PATH", base / "cookies.json"),
            patch.object(fetcher, "COOKIES_PATH", base / "cookies.json"),
            patch.object(hunt_ai, "_http", lambda *a, **k: ""),
            patch.object(local_ai, "ai_dir", lambda: base / "ai"),
        ]
        for p in self.patches:
            p.start()
        db.init_db()
        settings.save_settings({"photo_check_scan": False, "deep_fetch": False, "tg_enabled": False,
                                "vision_local": False})
        hunt_ai.clear_cache()
        youla._ATTR_LEVEL["level"] = 0
        youla._CITY_CACHE.clear()
        youla._GQL_STATE["variant"] = 0

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()


# ---------------------------------------------------------------------------
# 💰 Любая цена
# ---------------------------------------------------------------------------
class TestAnyPrice(Base):
    def test_search_price_bounds(self):
        sb = common.search_price_bounds
        self.assertEqual(sb(None, None, 300), (300, 0))           # пусто — пол по умолчанию, без потолка
        self.assertEqual(sb(0, None, 300), (0, 0))                # явный 0 — без пола
        self.assertEqual(sb(50, 120, 300), (50, 120))             # копеечные цены — как есть
        self.assertEqual(sb(None, 200, 300), (0, 200))            # пол не «съедает» узкий потолок
        self.assertEqual(sb(5000, 1000, 300), (1000, 5000))       # перепутанные границы
        self.assertEqual(sb(None, 50_000_000, 0), (0, 50_000_000))  # потолка «до 1 млн» больше нет
        self.assertEqual(sb("12 500", "abc", 300), (12500, 0))
        self.assertEqual(sb(-5, None, 300), (300, 0))             # минус — как «не задано»

    def test_default_min_setting(self):
        settings.save_settings({"default_min_price": 0})
        self.assertEqual(common.search_price_bounds(None, None), (0, 0))
        settings.save_settings({"default_min_price": 9_999_999})
        self.assertEqual(settings.load_settings()["default_min_price"], 1_000_000)

    def test_youla_rest_url_prices_in_kopecks(self):
        url = youla.build_rest_url(youla.REST_SEARCH_URLS[0], "Rick Owens", "576d0612d53f3d80945f8b5d", 2, 0, 15000,
                                   "muzhskaya-odezhda", by_date=True)
        qs = parse_qs(urlparse(url).query)
        self.assertEqual(qs["search"], ["Rick Owens"])
        self.assertEqual(qs["page"], ["2"])
        self.assertEqual(qs["city"], ["576d0612d53f3d80945f8b5d"])
        self.assertEqual(qs["category"], ["muzhskaya-odezhda"])
        self.assertEqual(qs["attributes[price][to]"], ["1500000"])
        self.assertNotIn("attributes[price][from]", qs)  # явный 0 — без нижней границы
        self.assertEqual(qs["attributes[sort_field]"], ["date_published"])
        self.assertEqual(qs["app_id"], ["web/3"])
        url2 = youla.build_rest_url(youla.REST_SEARCH_URLS[0], "x", min_price=None, max_price=None)
        self.assertEqual(parse_qs(urlparse(url2).query)["attributes[price][from]"], ["30000"])  # пол 300 ₽

    def test_blind_max_price_range(self):
        settings.save_settings({"blind_max_price": 100})
        self.assertEqual(blind_hunt.max_price(settings.load_settings()), 100)
        settings.save_settings({"blind_max_price": 2_000_000})
        self.assertEqual(blind_hunt.max_price(settings.load_settings()), 1_000_000)

    def test_frontend_any_price_inputs(self):
        html = (Path(__file__).resolve().parents[1] / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="set-default-min"', html)
        self.assertIn('placeholder="любая"', html)
        js = (Path(__file__).resolve().parents[1] / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertIn("default_min_price", js)


# ---------------------------------------------------------------------------
# 🟣 Юла: REST-лента → GraphQL → HTML
# ---------------------------------------------------------------------------
class TestYoulaRest(Base):
    def test_parse_rest_feed_filters(self):
        res = youla.parse_rest_feed(rest_fixture(), "", "Rick Owens", now=NOW)
        ids = [x["external_id"] for x in res["items"]]
        self.assertEqual(res["count"], 10)
        # дубль и битый id не считаются; ноутбук, сумка, архивный и проданный — не попадают
        self.assertEqual(res["raw"], 8)
        self.assertIn("a1a1a1a1a1a1a1a1a1a1a1a1", ids)
        self.assertIn("b2b2b2b2b2b2b2b2b2b2b2b2", ids)   # бренд только в описании
        self.assertIn("c3c3c3c3c3c3c3c3c3c3c3c3", ids)   # другой город — без фильтра города остаётся
        for bad in ("d4d4d4d4d4d4d4d4d4d4d4d4", "e5e5e5e5e5e5e5e5e5e5e5e5", "f6f6f6f6f6f6f6f6f6f6f6f6",
                    "a7a7a7a7a7a7a7a7a7a7a7a7", "b8b8b8b8b8b8b8b8b8b8b8b8"):
            self.assertNotIn(bad, ids)
        self.assertEqual(res["offtopic"], 1)  # «Куртка зимняя мужская» — не Rick Owens
        it = next(x for x in res["items"] if x["external_id"] == "a1a1a1a1a1a1a1a1a1a1a1a1")
        self.assertEqual(it["price"], 45000)  # копейки → рубли
        self.assertEqual(len(it["images"]), 3)
        self.assertTrue(it["url"].startswith("https://youla.ru/moskva/muzhskaya-odezhda/"))
        self.assertEqual(it["location"], "Москва")

    def test_parse_rest_feed_city_and_errors(self):
        res = youla.parse_rest_feed(rest_fixture(), "moskva", "Rick Owens", now=NOW)
        self.assertNotIn("c3c3c3c3c3c3c3c3c3c3c3c3", [x["external_id"] for x in res["items"]])
        self.assertTrue(youla.parse_rest_feed(None)["error"])
        self.assertTrue(youla.parse_rest_feed({"detail": "Bad request"})["error"])
        self.assertEqual(youla.parse_rest_feed({"data": []})["items"], [])

    def test_rest_relevance_with_catalog_models(self):
        rel = youla._rest_relevant
        self.assertTrue(rel({"title": "Кроссовки Rick Owens Geobasket"}, "геобаскеты"))
        self.assertTrue(rel({"title": "Геобаскеты 44 размер", "description": ""}, "Rick Owens Geobasket"))
        self.assertFalse(rel({"title": "Куртка зимняя", "description": "тёплая"}, "Rick Owens"))
        self.assertTrue(rel({"title": "Пуховик The North Face Nuptse 700"}, "нупси"))
        self.assertTrue(rel({"title": "что угодно"}, ""))

    def test_rest_search_falls_back_to_second_host(self):
        seen: list[str] = []
        data = rest_fixture()

        def fake(site, url, payload=None, referer=None, timeout=15, extra_headers=None):
            seen.append(url)
            if "youla.ru" in urlparse(url).netloc:
                raise BlockedError("403 Forbidden")
            q = parse_qs(urlparse(url).query)
            return data if q.get("page") == ["0"] else {"data": []}

        with patch.object(fetcher, "market_request_json", fake), patch.object(youla.time, "time", lambda: NOW):
            res = youla.rest_search(["Rick Owens"], pages=2, min_price=None, max_price=None)
        self.assertFalse(res["failed"])
        self.assertEqual(urlparse(seen[0]).netloc, "api.youla.ru")
        self.assertEqual(urlparse(seen[1]).netloc, "api.youla.io")
        self.assertTrue(all("api.youla.io" in u for u in seen[1:]))  # рабочий хост запомнен
        self.assertGreaterEqual(len(res["items"]), 3)
        self.assertEqual(res["pages_ok"], 2)

    def test_rest_search_all_hosts_fail(self):
        def fake(*a, **k):
            raise BlockedError("антибот")

        with patch.object(fetcher, "market_request_json", fake):
            res = youla.rest_search(["Stone Island"], pages=1)
        self.assertTrue(res["failed"])
        self.assertIn("Юла REST недоступна", res["warnings"][0])

    def test_scan_youla_chain_rest_then_graphql_then_html(self):
        ok_rest = {"items": [], "raw": 0, "pages_ok": 1, "pages_total": 1, "warnings": [], "failed": False,
                   "elapsed_sec": 0.1}
        failed = {"items": [], "raw": 0, "pages_ok": 0, "pages_total": 1, "warnings": ["Юла REST недоступна: x"],
                  "failed": True, "elapsed_sec": 0.1}
        calls: list[str] = []

        def rest(*a, **k):
            calls.append("rest")
            return self.rest_ret

        def gql(*a, **k):
            calls.append("gql")
            return self.gql_ret

        def html(*a, **k):
            calls.append("html")
            return [], ["html"], False, "tls", {}

        with patch.object(youla, "rest_search", rest), patch.object(youla, "api_search", gql), \
                patch.object(youla, "_fetch_pages", html):
            self.rest_ret, self.gql_ret = ok_rest, failed
            r1 = youla.scan_youla(["Stone Island"])
            self.assertEqual(calls, ["rest"])
            self.assertEqual(r1["engine"], "api")
            calls.clear()
            self.rest_ret, self.gql_ret = failed, ok_rest
            r2 = youla.scan_youla(["Stone Island"])
            self.assertEqual(calls, ["rest", "gql"])
            self.assertEqual(r2["engine"], "api")
            calls.clear()
            self.rest_ret, self.gql_ret = failed, failed
            r3 = youla.scan_youla(["Stone Island"])
            self.assertEqual(calls, ["rest", "gql", "html"])
            self.assertTrue(any("пробуем HTML" in w for w in r3["warnings"]))

    def test_graphql_variant_fallback(self):
        feed = json.loads((FIX / "search_wardrobe.json").read_text(encoding="utf-8"))
        used: list[int] = []

        def fake_req(body_args, vi):
            used.append(vi)
            if vi == 0:
                return {"errors": [{"message": "PersistedQueryNotFound"}]}
            return feed

        with patch.object(youla, "_gql_request", fake_req):
            res = youla.api_search(["Arc'teryx"], pages=1)
        self.assertFalse(res["failed"], res)
        self.assertEqual(used[:2], [0, 1])
        self.assertEqual(youla._GQL_STATE["variant"], 1)  # рабочий вариант запомнен на сессию

    def test_card_api_second_host(self):
        card = json.loads((FIX / "card_wardrobe.json").read_text(encoding="utf-8"))
        hosts: list[str] = []

        def fake(site, url, payload=None, referer=None, timeout=15, extra_headers=None):
            hosts.append(urlparse(url).netloc)
            if len(hosts) == 1:
                raise BlockedError("403")
            return card

        url = "https://youla.ru/moskva/muzhskaya-odezhda/verhnyaya-odezhda/kurtka-arcteryx-beta-ar-6a295d93d18c7942350059e4"
        with patch.object(fetcher, "market_request_json", fake):
            item = youla.fetch_youla_item(url)
        self.assertEqual(hosts, ["api.youla.ru", "api.youla.io"])
        self.assertIsNotNone(item)
        self.assertIn("Beta AR", item["title"])


# ---------------------------------------------------------------------------
# 📚 Большая база вещей
# ---------------------------------------------------------------------------
class TestCatalog(unittest.TestCase):
    def test_size_and_parse(self):
        st = catalog.stats()
        self.assertGreaterEqual(st["brands"], 400)
        self.assertGreaterEqual(st["models"], 1000)
        self.assertGreaterEqual(st["standalone_models"], 100)
        self.assertGreater(len(config.BRAND_EST_RESALE), 500)
        b = catalog.parse_catalog("# c\n~Foo | фу бар | 1-2 | street | Bar![бар-бар]{3-4}; Baz | tell\nbroken line")
        self.assertEqual(len(b), 1)
        self.assertTrue(b[0].generic)
        self.assertEqual((b[0].lo, b[0].hi), (1000, 2000))
        self.assertEqual(b[0].models[0].name, "Bar")
        self.assertTrue(b[0].models[0].standalone)
        self.assertEqual((b[0].models[0].lo, b[0].models[0].hi), (3000, 4000))
        self.assertEqual(b[0].models[0].aliases, ["бар-бар"])
        self.assertEqual(b[0].tells, "tell")
        self.assertEqual(b[0].segment, "street")

    def test_canonical_names_no_duplicates(self):
        self.assertEqual(config.CATALOG_CANON["C.P. Company"], "CP Company")
        self.assertEqual(config.CATALOG_CANON["Alyx 9SM"], "1017 ALYX 9SM")
        self.assertEqual(config.CATALOG_CANON["Dirk Bikkembergs"], "Bikkembergs")
        self.assertIn("CP Company", catalog.entries())
        self.assertNotIn("C.P. Company", catalog.entries())

    def test_alias_safety(self):
        for bad in ("акне", "колумбия", "адик", "прадо", "дизел", "coach", "стон", "стоне", "кортез", "альфа",
                    "портер", "десант", "гриндерсы", "парашютисты", "си пи", "спайдер", "полар", "бали"):
            self.assertNotIn(bad, config.BRAND_ALIASES, bad)
        self.assertFalse(catalog.alias_ok("арк"))
        self.assertFalse(catalog.alias_ok("501"))
        self.assertTrue(catalog.alias_ok("геобаскеты"))
        self.assertTrue(catalog.alias_ok("air max 90"))

    def test_new_brands_detected(self):
        self.assertEqual(matcher.detect_brand("Пальто Goyard St. Louis"), "Goyard")
        self.assertEqual(matcher.detect_brand("Куртка 66 North"), "66 North")
        self.assertEqual(matcher.detect_brand("Худи Хеллстар"), "Hellstar")
        # обычные слова не стали брендами
        self.assertEqual(matcher.detect_brand("Шапка хоккей детская"), "")
        self.assertEqual(matcher.detect_brand("Футболка с тотемом"), "")

    def test_models(self):
        self.assertEqual(catalog.infer_brand("кроссовки геобаскеты 43"), "Rick Owens")
        self.assertEqual(catalog.infer_brand("пуховик нупси 700"), "The North Face")
        self.assertEqual(catalog.infer_brand("футболка Ramones"), "")  # мерч группы ≠ Rick Owens Ramones
        self.assertEqual(catalog.infer_brand("пальто тедди"), "")
        m = catalog.find_models("Levi's 501 оригинал", "Levi's")
        self.assertEqual(m[0][1].name, "501")
        self.assertTrue(catalog.text_has_model("Rick Owens Geobasket", "Rick Owens", "Geobasket"))
        self.assertTrue(catalog.text_has_model("продаю геобаскеты", "Rick Owens", "Geobasket"))
        self.assertFalse(catalog.text_has_model("продаю кроссовки", "Rick Owens", "Geobasket"))

    def test_price_band_and_knowledge(self):
        lo, hi, what = catalog.price_band("Rick Owens", "Rick Owens Geobasket")
        self.assertEqual((lo, hi, what), (35000, 90000, "Rick Owens Geobasket"))
        lo2, hi2, what2 = catalog.price_band("Rick Owens", "кофта")
        self.assertEqual(what2, "Rick Owens")
        self.assertLess(lo2, hi2)
        self.assertEqual(catalog.price_band("Неизвестный Бренд"), (0, 0, ""))
        line = catalog.knowledge_line("The North Face", "пуховик нупси")
        self.assertIn("Nuptse", line)
        self.assertIn("оригинал:", line)

    def test_suggest(self):
        labels = [x["label"] for x in catalog.suggest("стон")]
        self.assertIn("Stone Island", labels)
        self.assertEqual(catalog.suggest("rick owens geo")[0]["label"], "Rick Owens Geobasket")
        self.assertIn("Rick Owens Geobasket", [x["label"] for x in catalog.suggest("геобас")])
        self.assertEqual(catalog.suggest("x"), [])
        self.assertLessEqual(len(catalog.suggest("ni", limit=5)), 5)

    def test_expand_and_cards(self):
        self.assertEqual(catalog.expand_query("геобаскеты"), "Rick Owens Geobasket")
        self.assertEqual(catalog.expand_query("Stone Island куртка"), "Stone Island куртка")
        card = catalog.brand_card("стон айленд")
        self.assertEqual(card["brand"], "Stone Island")
        self.assertTrue(card["models"])
        self.assertIsNone(catalog.brand_card("абракадабра"))
        self.assertTrue(catalog.model_queries("Rick Owens"))
        digest = catalog.prompt_digest(500)
        self.assertLessEqual(len(digest), 500)
        self.assertIn("₽" if "₽" in digest else "тыс.", digest)


class TestQueryWithCatalog(unittest.TestCase):
    def setUp(self):
        query_intent.reset_cache()

    def test_model_without_brand(self):
        p = query_intent.parse_part("геобаскеты")
        self.assertEqual(p["brand"], "")  # бренд не навязываем: лоты без бренда в названии не теряются
        self.assertEqual((p["cat_brand"], p["cat_model"]), ("Rick Owens", "Geobasket"))
        self.assertIn("Rick Owens (по модели)", query_intent.describe("геобаскеты")["parts"][0]["label"])
        self.assertEqual(query_intent.match_part({"title": "Rick Owens Geobasket 43"}, p)["level"], "full")

    def test_cross_script_model_match(self):
        p = query_intent.parse_part("nike air max 90")
        r = query_intent.match_part({"title": "Найк аир макс 90 оригинал"}, p)
        self.assertEqual(r["level"], "full")
        p2 = query_intent.parse_part("The North Face Nuptse 700")
        self.assertEqual(query_intent.match_part({"title": "Пуховик нупси 700 TNF"}, p2)["level"], "full")
        # чужая модель того же бренда — не совпадение
        self.assertEqual(query_intent.match_part({"title": "Nike Air Force 1"}, p)["level"], "none")

    def test_cortez_stays_a_model(self):
        p = query_intent.parse_part("кортез")
        self.assertNotEqual(p["brand"], "Corteiz")
        self.assertIn("cortez", p["model"])

    def test_infer_brand_from_query(self):
        self.assertEqual(matcher.infer_brand_from_query("Кроссовки Geobasket 43", "геобаскеты"), "Rick Owens")
        self.assertEqual(matcher.infer_brand_from_query("Кроссовки беговые 43", "геобаскеты"), "")

    def test_hunter_corridor_from_model(self):
        b, med = hunter.brand_median("Rick Owens Geobasket")
        self.assertEqual(b, "Rick Owens")
        self.assertEqual(med, catalog.band_mid(35000, 90000))
        self.assertEqual(hunter.brand_median("нупси")[0], "The North Face")
        b2, med2 = hunter.brand_median("Stone Island")
        self.assertEqual(med2, config.BRAND_EST_RESALE["Stone Island"])


# ---------------------------------------------------------------------------
# 🧠 ИИ умнее
# ---------------------------------------------------------------------------
class TestSmarterAI(Base):
    def test_knowledge_has_models_and_rules(self):
        sp = hunt_ai.system_prompt()
        self.assertIn("ЦЕННЫЕ МОДЕЛИ", sp)
        self.assertIn("КАК РЕШАТЬ", sp)
        self.assertIn("ПРИМЕРЫ", sp)
        self.assertLess(len(sp), 12000)  # влезает в контекст вместе с 6 фото
        pk = hunt_ai.prompt_knowledge({"vision_ai_provider": "proxyapi"})
        self.assertIn("КАК РЕШАТЬ", pk)

    def test_fallback_price_from_catalog_model(self):
        r, resale, src = hunt_ai.fallback_prices({"title": "Кроссовки Rick Owens Geobasket 43"}, {}, {}, "Rick Owens")
        self.assertEqual(resale, catalog.band_mid(35000, 90000))
        self.assertIn("справочник", src)
        # данные рынка важнее справочника
        _, resale2, src2 = hunt_ai.fallback_prices({"title": "Rick Owens Geobasket"}, {"resale": 40000, "resale_n": 5},
                                                   {}, "Rick Owens")
        self.assertEqual(resale2, 40000)
        self.assertIn("интернет", src2)
        # только бренд — средняя цена бренда
        _, resale3, src3 = hunt_ai.fallback_prices({"title": "Кофта Rick Owens"}, {}, {}, "Rick Owens")
        self.assertEqual(resale3, config.BRAND_EST_RESALE["Rick Owens"])
        self.assertIn("средняя цена бренда", src3)

    def test_research_infers_brand_and_dossier(self):
        rs = hunt_ai.research({"title": "Кроссовки геобаскеты 43", "price": 9000}, {}, use_web=False)
        self.assertEqual(rs["brand"], "Rick Owens")
        self.assertIn("Geobasket", rs["catalog"])
        d = hunt_ai.dossier_text(rs["web"], rs["comps"], "", rs["catalog"])
        self.assertIn("Справочник программы", d)

    def test_lookup_by_model_only(self):
        r = hunt_ai.lookup("геобаскеты")
        self.assertTrue(r["ok"])
        self.assertEqual(r["brand"], "Rick Owens")
        self.assertEqual(r["catalog"]["band"], [35000, 90000])
        self.assertIn("Geobasket", r["catalog"]["models"])


class TestLocalModelChoice(Base):
    def test_sizes(self):
        self.assertEqual(local_ai.model_size({}), "2b")
        self.assertEqual(local_ai.model_size({"local_ai_model": "4B"}), "4b")
        self.assertEqual(local_ai.model_size({"local_ai_model": "70b"}), "2b")
        self.assertEqual(local_ai.model_files("4b"), local_ai.MODEL_FILES_4B)
        self.assertEqual(local_ai.model_repo("4b"), "Qwen/Qwen3-VL-4B-Instruct-GGUF")
        for f in local_ai.MODEL_FILES_4B:
            self.assertEqual(len(f["sha256"]), 64)
            self.assertIn("4B", f["name"])
        self.assertGreater(local_ai.min_timeout({"local_ai_model": "4b"}), local_ai.min_timeout({}))

    def test_setting_normalised(self):
        settings.save_settings({"local_ai_model": "4b"})
        self.assertEqual(settings.load_settings()["local_ai_model"], "4b")
        settings.save_settings({"local_ai_model": "huge"})
        self.assertEqual(settings.load_settings()["local_ai_model"], "2b")

    def test_status_lists_both_models(self):
        st = local_ai.status({"local_ai_model": "4b"})
        self.assertEqual(st["model_size"], "4b")
        self.assertEqual([m["id"] for m in st["model_sizes"]], ["2b", "4b"])
        self.assertFalse(st["models_installed"])
        self.assertIn("4B", st["files"][0]["name"])

    def test_server_cmd_uses_selected_model(self):
        cmd = local_ai.server_cmd("llama-server", 9931, "cpu", "4b")
        self.assertIn("Qwen3VL-4B-Instruct-Q4_K_M.gguf", " ".join(cmd))
        self.assertIn("mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf", " ".join(cmd))

    def test_install_rejects_bad_model(self):
        res = local_ai.start_install(apply=False, model="13b")
        self.assertFalse(res["ok"])


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# 🐞 Найденные баги
# ---------------------------------------------------------------------------
class TestBugfixes(unittest.TestCase):
    def _cred(self, desc, **kw):
        from app import credibility

        item = {"title": "Куртка Stone Island", "description": desc, "params": "", "images": ["a", "b", "c"],
                "brand": "Stone Island", **kw}
        return credibility.check(item, {})

    def test_picture_is_not_card_payment(self):
        codes = [i["code"] for i in self._cred("Скину фото на картинке с биркой")["issues"]]
        self.assertNotIn("card_pay", codes)
        codes2 = [i["code"] for i in self._cred("Оплата переводом на карту сбера")["issues"]]
        self.assertIn("card_pay", codes2)

    def test_vision_confidence_as_text(self):
        cred = self._cred("Носил сезон", vision={"ai": {"verdict": "fake", "confidence": "85%", "brand_match": "no",
                                                         "brand_seen": ""}})
        self.assertTrue(any(i["code"] == "vision_brand" and i["sev"] == "hard" for i in cred["issues"]))

    def test_short_reason_not_hardcoded_to_two(self):
        from app import credibility

        self.assertEqual(credibility.short({"issues": [{"code": "few_photos", "sev": "hard"}]}), "недостоверно: мало фото")

    def test_replica_vision_of_handles_garbage(self):
        from app import replica_ai

        self.assertEqual(replica_ai.vision_of({"vision": {"local": "x", "ai": None}}), ({}, {}))
        self.assertEqual(replica_ai.vision_of({"vision": None, "vision_local": {"photos": 2}}), ({"photos": 2}, {}))

    def test_junk_filter_respects_search_price_window(self):
        from app.common import junk_price_window
        from app.matcher import is_junk_listing

        self.assertEqual(junk_price_window(None, None), (300, 600_000))
        self.assertEqual(junk_price_window(50, 2_000_000), (50, 2_000_000))
        self.assertEqual(junk_price_window(0, ""), (1, 600_000))
        self.assertEqual(junk_price_window(5000, None), (300, 600_000))
        cheap = {"title": "Куртка Stone Island", "price": 150, "description": "", "params": ""}
        self.assertTrue(is_junk_listing(cheap)[0])  # по умолчанию — как раньше, «< 300 ₽» заглушка
        self.assertFalse(is_junk_listing(cheap, price_floor=100)[0])
        rich = {"title": "Куртка Hermes кожаная", "price": 900_000, "description": "", "params": ""}
        self.assertTrue(is_junk_listing(rich)[0])
        self.assertFalse(is_junk_listing(rich, price_ceiling=1_000_000)[0])
        free = {"title": "Куртка Stone Island", "price": 0, "description": "", "params": ""}
        self.assertTrue(is_junk_listing(free, price_floor=1)[0])  # «0 ₽ / договорная» — всё равно заглушка
