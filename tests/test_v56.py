"""
Тесты v5.6 «Свой ИИ-охотник + Юла снова ищет»:
  * 🛒 Юла: поиск через GraphQL api-gw.youla.ru (живые ответы API в tests/fixtures/youla), цены в копейках,
    отсев не-одежды по ссылке, курсор, «пустая выдача», откат фильтров, запасной HTML-путь, карточка из JSON-API;
  * fetcher.market_request_json — JSON через ту же сессию, антибот → BlockedError, HTML вместо JSON → ValueError;
  * 🎯 «Авто-Охотник»: знания модели, сборка через /api/create (и Modelfile для старых Ollama), каталог/статус,
    интернет-инструменты (DuckDuckGo/Bing, цены из сниппетов), расследование лота, «Пробить цену»;
  * 🔤 бренд с опечаткой («Moncller», «Stone Islend») → бренд + 💎 Hidden Gem;
  * 👁 находка слепой охоты проверяется в интернете → 🌐 в причинах и бейдже.
"""
from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from app import (blind_hunt, common, config, db, fetcher, hunt_ai, hunter, matcher, ollama_setup, scheduler, settings,
                 vision_ai, youla)

logging.disable(logging.CRITICAL)
FIX = Path(__file__).parent / "fixtures" / "youla"
THREE = ["https://img/1.jpg", "https://img/2.jpg", "https://img/3.jpg"]


def fx(name: str):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.patches = [
            patch.object(db, "DB_PATH", base / "test.db"),
            patch.object(settings, "SETTINGS_PATH", base / "settings.json"),
            patch.object(config, "COOKIES_PATH", base / "cookies.json"),
            patch.object(fetcher, "COOKIES_PATH", base / "cookies.json"),
            # интернет в тестах не нужен: поисковик «молчит», если тест не подменил его сам
            patch.object(hunt_ai, "_http", lambda *a, **k: ""),
        ]
        for p in self.patches:
            p.start()
        db.init_db()
        settings.save_settings({"photo_check_scan": False, "deep_fetch": False, "tg_enabled": False,
                                "vision_local": False})
        hunter.reset_cfg_cache()
        scheduler.pipeline_reset()
        blind_hunt.reset_cache()
        hunt_ai.clear_cache()
        youla._ATTR_LEVEL["level"] = 0
        youla._CITY_CACHE.clear()
        youla._GQL_STATE["variant"] = 0

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()


def _item(title="Куртка Stone Island", price=9000, eid="100", **kw):
    x = {"source": "avito", "external_id": eid, "title": title, "description": "Носил сезон", "params": "",
         "price": price, "url": f"https://www.avito.ru/moskva/odezhda/x_{eid}", "images": list(THREE),
         "seller": "Иван", "location": "Москва", "has_delivery": True}
    x.update(kw)
    x["image_url"] = x["images"][0] if x["images"] else ""
    common.enrich_item(x)
    return x


# ---------------------------------------------------------------------------
# 🛒 Юла: GraphQL-поиск
# ---------------------------------------------------------------------------
class YoulaFeedTests(Base):
    def test_wardrobe_feed(self):
        r = youla.parse_graphql_feed(fx("search_wardrobe.json"))
        self.assertEqual(r["error"], "")
        self.assertEqual(r["raw"], 5)                       # дубль и служебные элементы не считаются
        titles = [x["title"] for x in r["items"]]
        self.assertEqual(len(titles), 3)                    # сумка и ноутбук отсеяны по ссылке
        self.assertNotIn("Сумка Prada", titles)
        self.assertNotIn("Ноутбук Lenovo", titles)
        jacket, sneakers, coat = r["items"]
        self.assertEqual((jacket["price"], jacket["orig_price"]), (12500, 15000))  # копейки → рубли, скидка
        self.assertEqual(sneakers["category_hint"], "footwear")                   # PromotedProductItem тоже товар
        self.assertIsNone(coat["price"])                                          # «Бесплатно» → None, не 0
        self.assertTrue(jacket["url"].startswith("https://youla.ru/moskva/muzhskaya-odezhda/"))
        self.assertEqual(len(jacket["images"]), 3)
        self.assertTrue(jacket["has_delivery"])
        self.assertTrue(r["has_next"])
        self.assertIn("totalProductsCount", r["cursor"])

    def test_live_fixtures(self):
        lap = youla.parse_graphql_feed(fx("search_live_laptop.json"))
        self.assertEqual((lap["raw"], len(lap["items"])), (2, 0))  # живой ответ API: ноутбуки — не одежда
        self.assertTrue(lap["has_next"])
        empty = youla.parse_graphql_feed(fx("search_empty_live.json"))
        self.assertTrue(empty["empty"])
        self.assertFalse(empty["has_next"])
        self.assertEqual(empty["items"], [])

    def test_graphql_error_and_garbage(self):
        self.assertIn("Unknown", youla.parse_graphql_feed({"errors": [{"message": "Unknown argument"}]})["error"])
        self.assertTrue(youla.parse_graphql_feed(None)["error"])
        self.assertTrue(youla.parse_graphql_feed({"data": {}})["error"])

    def test_body_and_attributes(self):
        b = youla.build_graphql_body("stone island", "576d0612d53f3d80945f8b5d", "", 1000, 20000, 0)
        v = b["variables"]
        self.assertEqual(b["operationName"], "catalogProductsBoard")
        self.assertEqual(v["sort"], "DATE_PUBLISHED_DESC")
        self.assertEqual(v["search"], "stone island")
        self.assertEqual(v["location"]["city"], "576d0612d53f3d80945f8b5d")
        price = next(a for a in v["attributes"] if a["slug"] == "price")
        self.assertEqual((price["from"], price["to"]), (100000, 2000000))  # фильтр цены — в копейках
        self.assertTrue(any(a["slug"] == "categories" for a in v["attributes"]))
        self.assertFalse(any(a["slug"] == "categories" for a in youla.graphql_attributes(None, None, 1)))
        self.assertEqual(youla.graphql_attributes(None, None, 2), [])
        self.assertEqual(youla.graphql_attributes(None, None, 1)[0]["from"], 30000)  # пол по умолчанию (настройка)
        self.assertEqual(youla.graphql_attributes(0, None, 1), [])  # v5.9: явная «от 0» — без пола
        self.assertEqual(youla.graphql_attributes(50, None, 1)[0]["from"], 5000)  # и ниже 300 ₽ тоже можно
        self.assertIsNone(youla.build_graphql_body("x")["variables"]["location"])     # вся Россия
        self.assertIn("feed(", b["query"])

    def test_kopecks(self):
        self.assertEqual(youla.kop_to_rub(1250000), 12500)
        self.assertIsNone(youla.kop_to_rub(0))
        self.assertIsNone(youla.kop_to_rub("x"))

    def test_city_filter_without_city_id(self):
        p = fx("search_wardrobe.json")["data"]["feed"]["items"][1]["product"]
        self.assertIsNotNone(youla.product_to_item(p, "moskva"))
        self.assertIsNone(youla.product_to_item(p, "kazan"))
        self.assertIsNotNone(youla.product_to_item(p, "all"))

    def test_city_id_known_and_cached(self):
        self.assertEqual(youla.city_id_for("moskva"), youla.CITY_IDS["moskva"])
        self.assertEqual(youla.city_id_for("all"), "")
        calls = []

        def geo(site, url, payload=None, **kw):
            calls.append(url)
            return [{"id": "576d0612d53f3d80945f8b99", "name": "Казань"}]

        with patch.object(fetcher, "market_request_json", side_effect=geo):
            self.assertEqual(youla.city_id_for("kazan"), "576d0612d53f3d80945f8b99")
            self.assertEqual(youla.city_id_for("kazan"), "576d0612d53f3d80945f8b99")
        self.assertEqual(len(calls), 1)


class YoulaScanTests(Base):
    def _fake(self, reject_categories=False):
        calls = []
        wardrobe, empty = fx("search_wardrobe.json"), fx("search_empty_live.json")

        def fake(site, url, payload=None, **kw):
            if payload is None:  # v5.9: REST-лента «недоступна» — проверяем запасной GraphQL-путь
                raise fetcher.BlockedError("youla: API отказал (HTTP 403)", status_code=403)
            calls.append(payload)
            attrs = (payload or {}).get("variables", {}).get("attributes") or []
            if reject_categories and any(a["slug"] == "categories" for a in attrs):
                return {"errors": [{"message": "Variable attributes got invalid value"}]}
            return empty if payload["variables"]["cursor"] else wardrobe

        return fake, calls

    def test_scan_via_api(self):
        fake, calls = self._fake()
        with patch.object(fetcher, "market_request_json", side_effect=fake), \
                patch.object(youla, "_fetch_pages", side_effect=AssertionError("HTML не нужен")):
            r = youla.scan_youla(["stone island"], "both", "moskva", 2, 1000, 20000, raw_query="stone island")
        for k in ("source", "items", "raw_found", "junk_filtered", "clones_collapsed", "clothing_count",
                  "footwear_count", "engine", "fetch", "blocked", "warnings", "urls_scanned"):
            self.assertIn(k, r)
        self.assertEqual(r["engine"], "api")
        self.assertFalse(r["blocked"])
        self.assertEqual(r["raw_found"], 3)
        brands = {x["brand"] for x in r["items"]}
        self.assertIn("Stone Island", brands)
        self.assertEqual(r["footwear_count"], 1)
        self.assertEqual(len(calls), 2)                     # страница 2 — по курсору, дальше пусто
        self.assertTrue(calls[1]["variables"]["cursor"])
        self.assertEqual(r["fetch"]["failed"], 0)

    def test_attribute_fallback_remembered(self):
        fake, calls = self._fake(reject_categories=True)
        with patch.object(fetcher, "market_request_json", side_effect=fake):
            r = youla.scan_youla(["stone island"], "both", "moskva", 1)
        self.assertEqual(r["engine"], "api")
        self.assertTrue(r["items"])
        self.assertEqual(youla._ATTR_LEVEL["level"], 1)
        n = len(calls)
        with patch.object(fetcher, "market_request_json", side_effect=fake):
            youla.scan_youla(["carhartt"], "both", "moskva", 1)
        self.assertEqual(len(calls) - n, 1)                 # отвергнутый фильтр больше не шлём

    def test_client_price_filter(self):
        fake, _ = self._fake()
        youla._ATTR_LEVEL["level"] = 2
        with patch.object(fetcher, "market_request_json", side_effect=fake):
            r = youla.api_search(["x"], "moskva", 1, min_price=10000, max_price=11000)
        self.assertEqual([x["price"] for x in r["items"]], [None])  # 12 500 и 9 900 вне диапазона; «бесплатно» — дальше

    def test_blocked_api_falls_back_to_html(self):
        html_res = ([], ["html"], False, "chrome_tls", {"pages_total": 1})
        with patch.object(fetcher, "market_request_json",
                          side_effect=fetcher.BlockedError("youla: API отказал (HTTP 403)", status_code=403)), \
                patch.object(youla, "_fetch_pages", return_value=html_res) as fp:
            r = youla.scan_youla(["stone island"], "both", "moskva", 1)
        fp.assert_called_once()
        self.assertEqual(r["engine"], "chrome_tls")
        self.assertTrue(any("API недоступно" in w for w in r["warnings"]))

    def test_api_disabled_setting(self):
        settings.save_settings({"youla_api": False})
        with patch.object(fetcher, "market_request_json", side_effect=AssertionError("API выключено")), \
                patch.object(youla, "_fetch_pages", return_value=([], [], False, "chrome_tls", {})):
            youla.scan_youla(["x"], "both", "moskva", 1)


class YoulaCardTests(Base):
    def test_card_to_item(self):
        it = youla.card_to_item(fx("card_wardrobe.json"))
        self.assertEqual(it["external_id"], "6a295d93d18c7942350059e4")
        self.assertEqual((it["price"], it["orig_price"]), (16200, 18000))
        self.assertEqual(it["size"], "M")
        self.assertIn("Б/у", it["params"])
        self.assertIn("Arc'teryx", it["params"])
        self.assertEqual(len(it["images"]), 5)
        self.assertTrue(it["has_delivery"])
        self.assertEqual(it["seller_since"], "2016-11")
        self.assertEqual((it["seller_reviews"], it["seller_active_ads"]), (1, 1))
        self.assertFalse(it["seller_is_shop"])
        self.assertRegex(it["posted_at"], r"^\d\d\.\d\d\.20\d\d \d\d:\d\d$")
        full = common.enrich_item(dict(it))
        self.assertEqual((full["brand"], full["category"], full["kind"]), ("Arc'teryx", "clothing", "jackets"))

    def test_sold_or_free(self):
        card = fx("card_wardrobe.json")
        card["data"]["is_sold"] = True
        self.assertIsNone(youla.card_to_item(card))
        card = fx("card_wardrobe.json")
        card["data"]["price_text"] = "Договорная"
        self.assertIsNone(youla.card_to_item(card)["price"])

    def test_item_id_from_url(self):
        self.assertEqual(youla.item_id_from_url("https://youla.ru/p6a295d93d18c7942350059e4"), "6a295d93d18c7942350059e4")
        self.assertEqual(youla.item_id_from_url(
            "https://youla.ru/moskva/muzhskaya-odezhda/obuv/x-6a295d93d18c7942350059e4?ref=1"), "6a295d93d18c7942350059e4")
        self.assertEqual(youla.item_id_from_url("https://youla.ru/moskva"), "")

    def test_fetch_item_api_first(self):
        url = "https://youla.ru/moskva/muzhskaya-odezhda/verhnyaya-odezhda/kurtka-6a295d93d18c7942350059e4"
        with patch.object(fetcher, "market_request_json", return_value=fx("card_wardrobe.json")) as m, \
                patch.object(fetcher, "market_get", side_effect=AssertionError("HTML не нужен")):
            it = youla.fetch_youla_item(url)
        self.assertIn("/api/v1/product/6a295d93d18c7942350059e4", m.call_args[0][1])
        self.assertEqual(it["brand"], "Arc'teryx")
        with patch.object(fetcher, "market_request_json", return_value=None):
            self.assertIsNone(youla.fetch_youla_item(url))  # 404 — снято


# ---------------------------------------------------------------------------
# fetcher.market_request_json
# ---------------------------------------------------------------------------
class _JsonSrv(BaseHTTPRequestHandler):
    mode = "json"
    seen: list = []

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        b = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _reply(self, body=b""):
        cls = type(self)
        cls.seen.append((self.command, dict(self.headers), body))
        if cls.mode == "json":
            return self._send(200, json.dumps({"ok": True, "captcha_word_in_text": "captcha"}), "application/json")
        if cls.mode == "html":
            return self._send(200, "<html><body>Доступ ограничен: проверка браузера</body></html>", "text/html")
        if cls.mode == "429":
            return self._send(429, "slow down", "text/plain")
        return self._send(404, "nf", "text/plain")

    def do_GET(self):
        self._reply()

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self._reply(self.rfile.read(n))


class MarketJsonTests(Base):
    def setUp(self):
        super().setUp()
        _JsonSrv.mode, _JsonSrv.seen = "json", []
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _JsonSrv)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/graphql"
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def test_post_json(self):
        r = fetcher.market_request_json("youla", self.url, {"q": "тест"}, extra_headers={"x-app-id": "web/3"})
        self.assertTrue(r["ok"])                      # слово «captcha» внутри JSON — не антибот
        method, headers, body = _JsonSrv.seen[-1]
        self.assertEqual(method, "POST")
        self.assertEqual(json.loads(body.decode()), {"q": "тест"})
        low = {k.lower(): v for k, v in headers.items()}
        self.assertEqual(low.get("x-app-id"), "web/3")
        self.assertIn("application/json", low.get("content-type", ""))

    def test_get_and_errors(self):
        self.assertTrue(fetcher.market_request_json("youla", self.url)["ok"])
        self.assertEqual(_JsonSrv.seen[-1][0], "GET")
        _JsonSrv.mode = "html"
        with self.assertRaises((fetcher.BlockedError, ValueError)):
            fetcher.market_request_json("youla", self.url)
        _JsonSrv.mode = "429"
        with self.assertRaises(fetcher.BlockedError):
            fetcher.market_request_json("youla", self.url)
        _JsonSrv.mode = "404"
        self.assertIsNone(fetcher.market_request_json("youla", self.url))


# ---------------------------------------------------------------------------
# 🎯 Авто-Охотник: знания и сборка модели
# ---------------------------------------------------------------------------
class HunterModelTests(Base):
    def test_system_prompt_knowledge(self):
        sp = hunt_ai.system_prompt()
        for w in ("Авто-Охотник", "JSON", "Rick Owens", "Stone Island", "кофта/куртка с компасом", "Zara"):
            self.assertIn(w, sp)
        self.assertLess(len(sp), 9000)                # влезает в контекст 2B-модели вместе с фото
        self.assertEqual(hunt_ai.model_signature(), hunt_ai.model_signature())

    def test_create_payload_and_modelfile(self):
        p = hunt_ai.create_payload()
        self.assertEqual((p["model"], p["from"]), ("auto-hunter", "qwen3-vl:2b-instruct"))
        self.assertIn("Авто-Охотник", p["system"])
        self.assertEqual(p["parameters"]["temperature"], 0.1)
        mf = hunt_ai.modelfile()
        self.assertTrue(mf.startswith("FROM qwen3-vl:2b-instruct\nSYSTEM \"\"\""))
        self.assertEqual(mf.count('"""'), 2)
        self.assertIn("PARAMETER num_ctx 12288", mf)

    def test_hunter_name_and_knowledge_in_prompt(self):
        self.assertTrue(hunt_ai.is_hunter_model("auto-hunter:latest"))
        self.assertFalse(hunt_ai.is_hunter_model("qwen3-vl:8b"))
        self.assertEqual(hunt_ai.prompt_knowledge({"vision_ai_provider": "ollama", "vision_ai_model": "auto-hunter"}), "")
        self.assertIn("ЦЕННЫЕ БРЕНДЫ", hunt_ai.prompt_knowledge({"vision_ai_provider": "ollama",
                                                                  "vision_ai_model": "qwen3-vl:8b"}))

    def test_call_model_ctx_and_text_only(self):
        sent = {}

        def fake_post(url, payload, headers, timeout):
            sent.update(payload)
            return {"message": {"content": "{}"}}

        cfg = {"vision_ai_provider": "ollama", "vision_ai_base_url": "http://x:11434", "vision_ai_model": "auto-hunter"}
        with patch.object(vision_ai, "_post", side_effect=fake_post):
            vision_ai.call_model([], "привет", cfg)
        self.assertEqual(sent["options"]["num_ctx"], hunt_ai.HUNTER_NUM_CTX)
        self.assertNotIn("images", sent["messages"][0])
        with patch.object(vision_ai, "_post", side_effect=fake_post):
            vision_ai.call_model(["AAAA"], "привет", {**cfg, "vision_ai_model": "qwen3-vl:8b"})
        self.assertEqual(sent["options"]["num_ctx"], 16384)
        self.assertEqual(sent["messages"][0]["images"], ["AAAA"])


class FakeOllamaCreate(BaseHTTPRequestHandler):
    models: list[str] = []
    requests_log: list = []
    old_api = False

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/version":
            return self._json({"version": "0.13.0"})
        if self.path == "/api/tags":
            return self._json({"models": [{"name": n, "size": 1_900_000_000} for n in type(self).models]})
        return self._json({"error": "nf"}, 404)

    def do_POST(self):
        cls = type(self)
        n = int(self.headers.get("Content-Length") or 0)
        req = json.loads(self.rfile.read(n) or b"{}")
        cls.requests_log.append((self.path, req))
        if self.path == "/api/create":
            if "modelfile" in req:
                cls.models.append(req["name"] + ":latest")
                return self._json({"status": "success"})
            if cls.old_api:
                return self._json({"error": "neither 'from' or 'files' was specified"}, 400)
            cls.models.append(req["model"] + ":latest")
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            for st in ("using existing layer", "creating new layer", "writing manifest", "success"):
                self.wfile.write((json.dumps({"status": st}) + "\n").encode())
            return None
        if self.path == "/api/pull":
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            for done in (0, 500, 1000):
                self.wfile.write((json.dumps({"status": "pulling x", "digest": "sha256:x", "total": 1000,
                                              "completed": done}) + "\n").encode())
            self.wfile.write(b'{"status":"success"}\n')
            cls.models.append(req["model"])
            return None
        return self._json({"error": "nf"}, 404)


class HunterSetupTests(Base):
    def setUp(self):
        super().setUp()
        FakeOllamaCreate.models, FakeOllamaCreate.requests_log, FakeOllamaCreate.old_api = [], [], False
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllamaCreate)
        self.root = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.p_exe = patch.object(ollama_setup, "find_exe", lambda: "")
        self.p_exe.start()
        settings.save_settings({"vision_ai_provider": "ollama", "vision_ai_base_url": self.root,
                                "vision_ai_model": "qwen3-vl:8b", "vision_ai_enabled": False})

    def tearDown(self):
        t = ollama_setup._THREAD[0]
        if t:
            t.join(5)
        ollama_setup._THREAD[0] = None
        ollama_setup.STATE.update(phase="idle", error="", message="")
        self.p_exe.stop()
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def _wait(self):
        t_end = time.time() + 10
        while time.time() < t_end:
            t = ollama_setup._THREAD[0]
            if t is None or not t.is_alive():
                return dict(ollama_setup.STATE)
            time.sleep(0.05)
        self.fail("задача не закончилась")

    def test_catalog_and_status(self):
        st = ollama_setup.status()
        self.assertEqual(st["catalog"][0]["id"], "auto-hunter")
        self.assertTrue(st["catalog"][0]["custom"])
        self.assertEqual(st["recommended"], "auto-hunter")
        self.assertFalse(st["hunter"]["installed"])
        self.assertTrue(st["hunter"]["web"])

    def test_pull_base_then_create_and_apply(self):
        self.assertTrue(ollama_setup.start_pull("auto-hunter")["ok"])
        job = self._wait()
        self.assertEqual(job["phase"], "done", job.get("error"))
        paths = [p for p, _ in FakeOllamaCreate.requests_log]
        self.assertEqual(paths, ["/api/pull", "/api/create"])
        self.assertEqual(FakeOllamaCreate.requests_log[0][1]["model"], "qwen3-vl:2b-instruct")
        create = FakeOllamaCreate.requests_log[1][1]
        self.assertEqual((create["model"], create["from"]), ("auto-hunter", "qwen3-vl:2b-instruct"))
        s = settings.load_settings()
        self.assertEqual((s["vision_ai_model"], s["vision_ai_enabled"]), ("auto-hunter", True))
        self.assertEqual(s["hunter_model_sig"], hunt_ai.model_signature())
        st = ollama_setup.status()
        self.assertTrue(st["hunter"]["installed"] and st["hunter"]["up_to_date"])
        self.assertTrue(st["ready"])
        self.assertFalse(st["catalog"][0]["needs_update"])
        ok, why = ollama_setup.blind_ready(s)
        self.assertTrue(ok, why)
        # знания поменялись → «нужно обновить», повторное нажатие пересобирает без скачивания основы
        settings.save_settings({"hunter_model_sig": "old"})
        self.assertTrue(ollama_setup.status()["catalog"][0]["needs_update"])
        FakeOllamaCreate.requests_log.clear()
        ollama_setup.start_pull("auto-hunter")
        self.assertEqual(self._wait()["phase"], "done")
        self.assertEqual([p for p, _ in FakeOllamaCreate.requests_log], ["/api/create"])

    def test_old_ollama_modelfile_fallback(self):
        FakeOllamaCreate.old_api = True
        FakeOllamaCreate.models = ["qwen3-vl:2b-instruct"]
        ollama_setup.start_pull("auto-hunter", apply=False)
        job = self._wait()
        self.assertEqual(job["phase"], "done", job.get("error"))
        last = FakeOllamaCreate.requests_log[-1][1]
        self.assertEqual(last["name"], "auto-hunter")
        self.assertIn("FROM qwen3-vl:2b-instruct", last["modelfile"])
        self.assertEqual(settings.load_settings()["vision_ai_model"], "qwen3-vl:8b")  # apply=False


# ---------------------------------------------------------------------------
# 🌐 интернет-инструменты
# ---------------------------------------------------------------------------
DDG_HTML = """
<div class="result results_links web-result"><h2 class="result__title">
<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.farfetch.com%2Fru%2Fstone-island.html&rut=x">
Stone Island куртка — Farfetch</a></h2>
<a class="result__snippet">Официальный бутик. Куртка Stone Island Soft Shell-R 89 900 ₽, доставка по России</a></div>
<div class="result results_links web-result"><h2><a class="result__a" href="https://duckduckgo.com/y.js?ad_provider=x">Реклама</a></h2></div>
<div class="result web-result"><h2><a class="result__a" href="https://www.avito.ru/moskva/odezhda/si_1">
Куртка Stone Island б/у — Авито</a></h2><a class="result__snippet">Носил сезон. 24 000 ₽ торг</a></div>
"""
BING_HTML = """<ol><li class="b_algo"><h2><a href="https://youla.ru/x">Stone Island — Юла</a></h2>
<div class="b_caption"><p>б/у 21 500 ₽</p></div></li></ol>"""


class WebToolsTests(Base):
    def test_parse_ddg(self):
        res = hunt_ai.parse_ddg(DDG_HTML)
        self.assertEqual(len(res), 2)                                  # реклама отброшена
        self.assertEqual(res[0]["url"], "https://www.farfetch.com/ru/stone-island.html")  # редирект раскрыт
        self.assertIn("89 900", res[0]["snippet"])

    def test_parse_bing(self):
        res = hunt_ai.parse_bing(BING_HTML)
        self.assertEqual(res[0]["url"], "https://youla.ru/x")

    def test_web_search_fallback_and_cache(self):
        calls = []

        def http(url, data=None, timeout=8):
            calls.append(url)
            return "" if "duckduckgo" in url else BING_HTML

        with patch.object(hunt_ai, "_http", side_effect=http):
            self.assertEqual(len(hunt_ai.web_search("stone island")), 1)
            hunt_ai.web_search("stone island")
        self.assertEqual(len(calls), 2)                                # DDG пуст → Bing; повтор — из кэша
        self.assertEqual(hunt_ai.web_search(""), [])

    def test_price_lookup(self):
        with patch.object(hunt_ai, "_http", side_effect=lambda url, data=None, timeout=8: DDG_HTML):
            r = hunt_ai.price_lookup("Stone Island", "куртка")
        self.assertEqual(r["retail"], 89900)
        self.assertEqual(r["resale"], 24000)
        kinds = {s["kind"] for s in r["sources"]}
        self.assertEqual(kinds, {"магазин", "б/у"})
        self.assertEqual(hunt_ai.price_lookup("", "x")["retail"], None)

    def test_marketplace_snippet_is_resale(self):
        html = """<div class="result web-result"><h2><a class="result__a" href="https://www.avito.ru/kursk/odezhda/si_9">
        Куртка Stone Island — купить на Авито</a></h2><a class="result__snippet">В наличии, доставка по России.
        18 500 ₽</a></div>"""
        with patch.object(hunt_ai, "_http", side_effect=lambda url, data=None, timeout=8: html):
            r = hunt_ai.price_lookup("Stone Island", "куртка")
        self.assertEqual((r["resale"], r["retail"]), (18500, None))  # «доставка по» на Авито — не магазин

    def test_median_trims_outliers(self):
        self.assertEqual(hunt_ai._median([100, 9000, 10000, 11000, 12000, 900000]), 10500)
        self.assertIsNone(hunt_ai._median([]))

    def test_similar_local(self):
        for i, p in enumerate((7000, 8000, 9000, 15000)):
            db.upsert_listing({**_item(title=f"Куртка Stone Island {i}", price=p, eid=f"s{i}"), "score": 50})
        db.upsert_listing({**_item(title="Худи Stone Island", price=3000, eid="h1"), "score": 50})
        me = _item(title="Куртка Stone Island soft shell", price=6000, eid="me")
        sim = hunt_ai.similar_local(me)
        self.assertEqual(sim["n"], 4)                                  # худи — другой вид вещи
        self.assertEqual(sim["min"], 7000)
        self.assertIn(sim["median"], (8000, 8500, 9000))
        self.assertEqual(hunt_ai.similar_local({"brand": ""})["n"], 0)


# ---------------------------------------------------------------------------
# 🎯 расследование лота
# ---------------------------------------------------------------------------
class InvestigateTests(Base):
    CFG = {"vision_ai_enabled": True, "vision_ai_provider": "ollama", "vision_ai_base_url": "http://x",
           "vision_ai_model": "auto-hunter", "hunt_ai_web": True}

    def test_parse_look_and_decision(self):
        lk = hunt_ai.parse_look('{"answer":"ДА","brand":"Rick Owens","item":"кроссовки","model":"Geobasket",'
                                '"confidence":"81","search_query":"Rick Owens Geobasket"}')
        self.assertTrue(lk["yes"])
        self.assertEqual((lk["brand"], lk["model"], lk["confidence"]), ("Rick Owens", "Geobasket", 81))
        self.assertFalse(hunt_ai.parse_look("мусор")["yes"])
        for junk in ("нет", "Неизвестно", "unknown", "без бренда", "бренд не виден", "N/A", "—"):
            self.assertEqual(hunt_ai.parse_look(json.dumps({"answer": "ДА", "brand": junk}))["brand"], "", junk)
        for real in ("Number (N)ine", "No Faith Studios", "Undercover"):
            self.assertEqual(hunt_ai._brand_or_empty(real), real)
        self.assertEqual(blind_hunt.parse_answer('{"answer":"ДА","brand":"неизвестно","confidence":70}')["brand"], "")
        d = hunt_ai.parse_decision('{"verdict":"Брать!","retail_rub":"90 000","resale_rub":30000,"summary":"ок"}')
        self.assertEqual((d["verdict"], d["retail"], d["resale"]), ("брать", 90000, 30000))

    def test_investigate_full_pipeline(self):
        answers = iter(['{"answer":"ДА","brand":"Stone Island","item":"куртка","confidence":80,'
                        '"search_query":"Stone Island куртка soft shell"}',
                        '{"verdict":"брать","retail_rub":89900,"resale_rub":2000000,"summary":"Дёшево для SI"}'])
        it = _item(title="Куртка мембрана серая", price=5000, eid="inv1")
        with patch.object(vision_ai, "_download", return_value=[(0, "b64")]), \
                patch.object(vision_ai, "call_model", side_effect=lambda *a, **k: next(answers)), \
                patch.object(hunt_ai, "_http", side_effect=lambda url, data=None, timeout=8: DDG_HTML):
            r = hunt_ai.investigate(it, self.CFG)
        self.assertEqual(r["brand"], "Stone Island")
        self.assertEqual(r["web"]["resale"], 24000)
        d = r["decision"]
        self.assertEqual(d["verdict"], "брать")
        self.assertEqual(d["resale"], 24000)                   # 2 000 000 от модели — нереально, поправлено по данным
        self.assertIn("поправлена", d["by"])
        self.assertEqual(d["profit"], int(24000 * 0.9 - 5000))
        self.assertTrue(r["sources"])

    def test_model_yes_on_loss_downgraded(self):
        it = _item(title="Куртка Stone Island", price=30000, eid="inv3")
        rs = {"brand": "Stone Island", "web": {"resale": 20000, "resale_n": 3, "retail": None, "sources": []},
              "comps": {"n": 0}, "info": ""}
        with patch.object(vision_ai, "call_model", return_value='{"verdict":"брать","resale_rub":21000}'):
            d = hunt_ai.decide(it, rs, {**self.CFG, "commission_pct": 7})
        self.assertEqual(d["verdict"], "смотреть")
        self.assertEqual(d["profit"], int(21000 * 0.93 - 30000))

    def test_investigate_without_model_and_internet(self):
        it = _item(title="Куртка Stone Island", price=5000, eid="inv2")
        r = hunt_ai.investigate(it, {"vision_ai_enabled": False})
        self.assertIn("ИИ-зрение не включено", r["error"])
        d = r["decision"]
        self.assertEqual(d["by"], "цифры")
        self.assertEqual(d["resale"], config.BRAND_EST_RESALE["Stone Island"])  # оценка бренда программы
        self.assertIn(d["verdict"], hunt_ai.VERDICTS)

    def test_lookup(self):
        with patch.object(hunt_ai, "_http", side_effect=lambda url, data=None, timeout=8: DDG_HTML):
            r = hunt_ai.lookup("стон айленд куртка")
        self.assertTrue(r["ok"])
        self.assertEqual(r["brand"], "Stone Island")
        self.assertEqual(r["kind"], "jackets")
        self.assertEqual(r["web"]["retail"], 89900)
        self.assertTrue(r["internet"])
        self.assertFalse(hunt_ai.lookup("  ")["ok"])
        self.assertIn("перепродажа", hunt_ai.short_label({"decision": {"verdict": "брать", "resale": 24000,
                                                                       "profit": 16600}}))

    def test_api_endpoints(self):
        from app import main

        lid, _ = db.upsert_listing({**_item(title="Куртка Stone Island", price=5000, eid="api1"), "score": 50})
        db.upsert_listing({**_item(title="Куртка Stone Island 2", price=9000, eid="api2"), "score": 50})
        sim = main.similar_for_listing(lid)
        self.assertEqual(sim["n"], 1)
        self.assertEqual(sim["cheaper_than_pct"], 100)
        with patch.object(hunt_ai, "investigate", return_value={"decision": {"verdict": "брать"}, "web": {}}):
            l = asyncio.run(main.hunt_ai_listing(lid))
        self.assertEqual(l["vision"]["hunt"]["decision"]["verdict"], "брать")
        res = asyncio.run(main.hunt_ai_lookup("Stone Island"))
        self.assertTrue(res["ok"])


# ---------------------------------------------------------------------------
# 🔤 бренд с опечаткой
# ---------------------------------------------------------------------------
class FuzzyBrandTests(Base):
    def test_typos_found(self):
        for title, brand in (("Пуховик Moncller", "Moncler"), ("Balenciagga triple s", "Balenciaga"),
                             ("Худи Stussi", "Stussy"), ("Nortface пуховик", "The North Face"),
                             ("Ботинки Timberlend", "Timberland"), ("Raf Simmons", "Raf Simons")):
            self.assertEqual((matcher.fuzzy_brand(title) or ("",))[0], brand, title)

    def test_no_false_positives(self):
        for title in ("Куртка Zara", "Худи oversize vintage", "Свитшот Champion", "Jacket Armand",
                      "Пальто Max Mara", "Куртка Patagonia", "Places", "Brook shoes", "Кроссовки Nike"):
            self.assertIsNone(matcher.fuzzy_brand(title), title)

    def test_enrich_and_gem(self):
        it = _item(title="Пуховик Moncller женский", eid="t1")
        self.assertEqual((it["brand"], it["brand_typo"]), ("Moncler", "moncller"))
        self.assertEqual(hunter.gem_hit(it), "moncller")
        it2 = _item(title="Куртка Stone Islend soft shell", eid="t2")
        self.assertEqual(it2["brand"], "Stone Island")
        self.assertEqual(hunter.gem_hit(it2), "stone islend")
        self.assertEqual(hunter.gem_hit(_item(title="Куртка Stone Island", eid="t3")), "")


# ---------------------------------------------------------------------------
# 👁 слепая охота + интернет
# ---------------------------------------------------------------------------
class BlindWebTests(Base):
    def test_find_checked_in_internet_and_stored(self):
        a = _item(title="Куртка мембрана серая", price=4000, eid="bw1")
        with patch.object(vision_ai, "_download", return_value=[(0, "b64")]), \
                patch.object(vision_ai, "call_model",
                             return_value='{"answer":"ДА","brand":"Stone Island","style":"soft shell","confidence":80}'), \
                patch.object(hunt_ai, "_http", side_effect=lambda url, data=None, timeout=8: DDG_HTML):
            found, st = blind_hunt.judge([a], {"vision_ai_base_url": "x", "vision_ai_model": "m"})
        self.assertEqual(st["web"], 1)
        web = found[0]["blind_find"]["web"]
        self.assertEqual(web["resale"], 24000)
        self.assertIn("перепродажа", web["label"])
        stored, *_ = scheduler.store_items_for_filter(found, {"id": None, "brands": "", "item_type": "both",
                                                              "max_price": 6000})
        self.assertEqual(stored, 1)
        feed = db.list_listings(hunter="blind")
        self.assertIn("перепродажа", feed[0]["hunter"]["blind_web"])
        self.assertTrue(any(r.startswith("🌐 ИИ-охотник") for r in feed[0]["reasons"]))

    def test_run_blind_hunt_also_youla(self):
        cfg = settings.save_settings({"vision_ai_enabled": True, "vision_ai_base_url": "http://localhost:11434",
                                      "vision_ai_model": "auto-hunter"})
        a = _item(title="Куртка мембрана черная", price=4000, eid="ra1")
        y = _item(title="Худи оверсайз плотное", price=3000, eid="ya1", source="youla",
                  url="https://youla.ru/moskva/muzhskaya-odezhda/x-6a295d93d18c7942350059e5")
        ycalls = {}

        def fake_youla(qs, **kw):
            ycalls.update(kw, qs=qs)
            return {"items": [y], "raw_found": 1, "warnings": []}

        with patch("app.avito.scan_avito_pipeline", return_value={"items": [a], "raw_found": 1, "warnings": []}), \
                patch("app.youla.scan_youla", side_effect=fake_youla), \
                patch("app.ollama_setup.blind_ready", return_value=(True, "")), \
                patch.object(vision_ai, "_download", return_value=[(0, "b64")]), \
                patch.object(vision_ai, "call_model", return_value='{"answer":"НЕТ","confidence":10}'):
            res = asyncio.run(scheduler.run_blind_hunt(cfg))
        self.assertEqual((ycalls["max_price"], ycalls["pages"]), (6000, 1))
        self.assertEqual((res["raw_found"], res["candidates"], res["asked"]), (2, 2, 2))
        self.assertEqual(db.list_scan_logs(1)[0]["sources"], "avito,youla")
        ycalls.clear()
        settings.save_settings({"blind_youla": False})
        blind_hunt.reset_cache()
        with patch("app.avito.scan_avito_pipeline", return_value={"items": [], "raw_found": 0, "warnings": []}), \
                patch("app.youla.scan_youla", side_effect=fake_youla), \
                patch("app.ollama_setup.blind_ready", return_value=(True, "")):
            asyncio.run(scheduler.run_blind_hunt(settings.load_settings()))
        self.assertEqual(ycalls, {})

    def test_web_off(self):
        a = _item(title="Куртка мембрана", price=4000, eid="bw2")
        self.assertIsNone(blind_hunt.web_check(a, {"brand": "Stone Island"}, {"hunt_ai_web": False}))
        self.assertIsNone(blind_hunt.web_check(a, {"brand": ""}, {}))

    def test_settings_defaults(self):
        s = settings.load_settings()
        self.assertTrue(s["hunt_ai_web"])
        self.assertTrue(s["blind_youla"])
        settings.save_settings({"hunt_ai_web": False, "blind_youla": "0"})
        s = settings.load_settings()
        self.assertFalse(s["hunt_ai_web"])
        self.assertFalse(s["blind_youla"])
        self.assertEqual(settings.VISION_PRESETS["ollama"]["model"], "auto-hunter")


if __name__ == "__main__":
    unittest.main()
