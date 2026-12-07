"""
Тесты Auto-Avito v4.3 «Vision»:
  * расширенный список брендов (Питерский Щит и др.), «чек есть» как доказательство;
  * профили скорости/безопасности (safe / balanced / fast / custom) и динамический лимитер потоков;
  * локальный осмотр фото (студийные / живые / бирка / коллаж) на синтетических картинках;
  * ИИ-зрение: разбор ответа модели, выбор фото, запрос к OpenAI-совместимому серверу и Ollama (мок);
  * ИИ-антиреплика смотрит на вещь: улики с фото весят больше текста и цены;
  * база: vision_json, повторное использование догруженных лотов.
"""
import base64
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from app import common, config, db, fetcher, guest_engine, matcher, replica_ai, scheduler, settings, vision_ai, vision_local


class TmpBase(unittest.TestCase):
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
        guest_engine._CFG_CACHE[0] = 0.0
        db.init_db()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        guest_engine._CFG_CACHE[0] = 0.0
        self.tmp.cleanup()


def _assess(title, desc, price, **kw):
    x = {"source": "avito", "title": title, "description": desc, "params": "", "price": price,
         "images": ["a", "b", "c", "d"], "location": "Москва", **kw}
    common.enrich_item(x)
    return matcher.full_assessment(x, 7.0, {"season_month_override": 12})


def _jpeg(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def studio_photo() -> Image.Image:
    im = Image.new("RGB", (600, 600), (250, 250, 250))
    d = ImageDraw.Draw(im)
    d.polygon([(200, 120), (400, 120), (460, 230), (420, 250), (420, 500), (180, 500), (180, 250), (140, 230)],
              fill=(30, 40, 90))
    return im


def live_photo(seed: int = 1) -> Image.Image:
    import random

    rnd = random.Random(seed)
    im = Image.new("RGB", (640, 480), (120, 95, 70))
    d = ImageDraw.Draw(im)
    for _ in range(900):  # «обстановка»: пёстрый фон с текстурой
        x, y = rnd.randint(0, 640), rnd.randint(0, 480)
        c = (rnd.randint(20, 235), rnd.randint(20, 220), rnd.randint(20, 200))
        d.rectangle([x, y, x + rnd.randint(3, 25), y + rnd.randint(3, 25)], fill=c)
    d.rectangle([200, 120, 440, 400], fill=(40, 60, 40))
    return im


def tag_photo() -> Image.Image:
    im = Image.new("RGB", (600, 600), (70, 60, 55))
    d = ImageDraw.Draw(im)
    d.rectangle([150, 120, 450, 480], fill=(245, 245, 240))
    for i, y in enumerate(range(150, 460, 22)):  # строки мелкого текста
        d.text((170, y), "100% COTTON  MADE IN ITALY  30C" if i % 2 else "STONE ISLAND  ART. 7515  ", fill=(20, 20, 20))
        d.line([(170, y + 14), (430 - (i % 3) * 40, y + 14)], fill=(30, 30, 30), width=2)
    return im


class BrandsTest(unittest.TestCase):
    def test_01_piter_shield_detected(self):
        for t in ("Бомбер Питерский щит", "худи питерского щита", "Лонгслив Питерский Щит х Зенит", "SPB Shield hoodie"):
            self.assertEqual(matcher.detect_brand(t), "Питерский Щит", t)
        self.assertGreater(config.BRAND_EST_RESALE.get("Питерский Щит", 0), 2000)

    def test_02_more_brands(self):
        for t, b in (("Пальто Max Mara", "Max Mara"), ("Худи Gosha Rubchinskiy", "Gosha Rubchinskiy"),
                     ("Куртка Bask", "Bask"), ("Кепка MLB", "MLB")):
            self.assertEqual(matcher.detect_brand(t), b, t)

    def test_03_receipt_is_proof(self):
        r = _assess("Куртка Arc'teryx Beta LT", "состояние отличное, чек есть", 9000)
        self.assertTrue(any("чек есть" in x["text"] for x in r["ai"]["reasons"]))
        self.assertEqual(r["ai"]["verdict"], "original")


class SpeedProfilesTest(TmpBase):
    def test_01_default_balanced(self):
        s = settings.load_settings()
        self.assertEqual(s["speed_profile"], "balanced")
        self.assertEqual((s["delay_min"], s["delay_max"], s["parallel_per_site"]), (1.3, 2.8, 2))

    def test_02_profile_overrides_and_custom(self):
        s = settings.save_settings({"speed_profile": "safe", "max_pages": 5})
        self.assertEqual((s["speed_profile"], s["max_pages"], s["parallel_per_site"]), ("safe", 2, 1))
        s = settings.save_settings({"max_pages": 3})
        self.assertEqual((s["speed_profile"], s["max_pages"]), ("custom", 3))
        s = settings.save_settings({"max_pages": 9})
        self.assertEqual(s["max_pages"], 5)  # потолок 5, как в парсере
        s = settings.save_settings({"speed_profile": "fast"})
        self.assertEqual((s["max_pages"], s["delay_min"]), (4, 0.9))  # v5.1: fast — 4 стр.

    def test_03_gap_follows_settings(self):
        settings.save_settings({"speed_profile": "custom", "delay_min": 3.0, "delay_max": 4.0})
        guest_engine._CFG_CACHE[0] = 0.0
        self.assertEqual(guest_engine.gap_range("avito"), (3.0, 4.0))
        lo, hi = guest_engine.gap_range("youla")
        self.assertAlmostEqual(lo, 1.8)
        self.assertAlmostEqual(hi, 2.4)

    def test_04_dynamic_limiter(self):
        settings.save_settings({"speed_profile": "safe"})
        guest_engine._CFG_CACHE[0] = 0.0
        self.assertEqual(guest_engine.parallel_limit(), 1)
        lim = guest_engine.SiteLimiter(site="avito")
        peak, active = [0], [0]
        lock = threading.Lock()

        def job():
            with lim.slot():
                with lock:
                    active[0] += 1
                    peak[0] = max(peak[0], active[0])
                time.sleep(0.03)
                with lock:
                    active[0] -= 1

        with patch.object(guest_engine, "request_gap", return_value=0.0):
            ts = [threading.Thread(target=job) for _ in range(4)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(peak[0], 1)


@unittest.skipUnless(vision_local.AVAILABLE, "numpy не установлен")
class LocalVisionTest(unittest.TestCase):
    def test_01_studio_vs_live(self):
        s = vision_local.inspect_bytes(_jpeg(studio_photo()))
        self.assertTrue(s["studio"])
        self.assertFalse(s["live"])
        self.assertFalse(s["blurry"])  # гладкий студийный фон — не «размытость»
        live = vision_local.inspect_bytes(_jpeg(live_photo()))
        self.assertTrue(live["live"])
        self.assertFalse(live["studio"])

    def test_02_tag_closeup(self):
        r = vision_local.inspect_bytes(_jpeg(tag_photo()))
        self.assertTrue(r["tag"], r)

    def test_03_collage(self):
        a, b = live_photo(1).resize((400, 300)), live_photo(2).resize((400, 300))
        c = Image.new("RGB", (810, 300), "white")
        c.paste(a, (0, 0))
        c.paste(b, (410, 0))
        self.assertTrue(vision_local.inspect_bytes(_jpeg(c))["collage"])
        self.assertFalse(vision_local.inspect_bytes(_jpeg(live_photo(3)))["collage"])

    def test_04_summary_and_foreign(self):
        per = [vision_local.inspect_bytes(_jpeg(p)) for p in (live_photo(1), live_photo(1).rotate(2), tag_photo())]
        loc = vision_local.summarize(per)
        self.assertEqual(loc["photos"], 3)
        self.assertGreaterEqual(loc["tags"], 1)
        self.assertTrue(any("бирки" in n for n in loc["notes"]))
        # тот же снимок у другого продавца → «чужое фото»; у того же продавца — нет
        h = per[0]["hash"]
        with patch.object(vision_local, "inspect_urls", return_value=per[:1]):
            lst = {"id": 1, "images": ["http://x/1.jpg"], "seller_id": "s1", "source": "avito", "external_id": "1"}
            foreign = vision_local.inspect_listing(lst, known_hashes=[(2, h, "s2", "Худи чужое", "avito:2")])
            self.assertEqual(len(foreign["foreign"]), 1)
            own = vision_local.inspect_listing(lst, known_hashes=[(2, h, "s1", "Мой старый лот", "avito:2")])
            self.assertEqual(own["foreign"], [])


class VisionAiTest(TmpBase):
    def test_01_parse_and_normalize(self):
        text = '```json\n{"verdict": "Fake", "confidence": 0.82, "red_flags": "кривой патч", "brand_match": "no",' \
               ' "checks": [{"point": "патч", "status": "bad", "note": "лимонный"}]}\n```'
        res = vision_ai.normalize_result(vision_ai._extract_json(text), "m")
        self.assertEqual(res["verdict"], "replica")
        self.assertEqual(res["confidence"], 82)
        self.assertEqual(res["red_flags"], ["кривой патч"])
        self.assertEqual(res["checks"][0]["status"], "bad")
        self.assertEqual(vision_ai.normalize_result({"verdict": "??"})["verdict"], "unclear")
        self.assertIsNone(vision_ai._extract_json("модель не смогла"))

    def test_02_pick_photos_tags_first(self):
        l = {"images": [f"http://x/{i}.jpg" for i in range(6)],
             "vision": {"local": {"per_photo": [{}, {}, {}, {"tag": True}, {"detail": True}, {}]}}}
        self.assertEqual(vision_ai.pick_photos(l, 4), ["http://x/3.jpg", "http://x/0.jpg", "http://x/4.jpg", "http://x/1.jpg"])

    def test_03_prompt_has_brand_checks_no_price(self):
        p = vision_ai.build_prompt("Stone Island", "clothing")
        self.assertIn("компас", p)
        self.assertNotIn("цена:", p.lower())

    def _resp(self):
        class R:
            status_code = 200
            content = _jpeg(studio_photo())
        return R()

    def test_04_openai_compatible_request(self):
        cfg = {"vision_ai_enabled": True, "vision_ai_provider": "proxyapi", "vision_ai_base_url": "https://api.proxyapi.ru/openai/v1",
               "vision_ai_model": "gpt-4.1-mini", "vision_ai_key": "k", "vision_ai_photos": 2}
        sent = {}

        def fake_post(url, payload, headers, timeout):
            sent.update(url=url, payload=payload, headers=headers)
            return {"choices": [{"message": {"content": json.dumps({"verdict": "original", "confidence": 74,
                                                                     "green_flags": ["Certilogo"]})}}]}

        with patch.object(fetcher, "fetch_binary", return_value=self._resp()), patch.object(vision_ai, "_post", fake_post):
            res = vision_ai.analyze_listing({"brand": "Stone Island", "images": ["http://x/1.jpg", "http://x/2.jpg"],
                                             "price": 1000, "description": "секрет"}, cfg)
        self.assertEqual(res["verdict"], "original")
        self.assertEqual(sent["url"], "https://api.proxyapi.ru/openai/v1/chat/completions")
        self.assertEqual(sent["headers"]["Authorization"], "Bearer k")
        parts = sent["payload"]["messages"][0]["content"]
        self.assertEqual(sum(1 for p in parts if p["type"] == "image_url"), 2)
        self.assertTrue(parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertNotIn("секрет", json.dumps(sent["payload"], ensure_ascii=False))  # описание не уходит модели
        base64.b64decode(parts[1]["image_url"]["url"].split(",", 1)[1])

    def test_05_ollama_native(self):
        cfg = {"vision_ai_provider": "ollama", "vision_ai_base_url": "http://localhost:11434", "vision_ai_model": "qwen3-vl:8b"}
        sent = {}

        def fake_post(url, payload, headers, timeout):
            sent.update(url=url, payload=payload)
            return {"message": {"content": '{"verdict": "unclear", "confidence": 30}'}}

        with patch.object(vision_ai, "_post", fake_post):
            text = vision_ai.call_model(["AAAA"], "p", cfg)
        self.assertEqual(sent["url"], "http://localhost:11434/api/chat")
        self.assertEqual(sent["payload"]["messages"][0]["images"], ["AAAA"])
        self.assertIn("unclear", text)

    def test_06_server_down_is_error_not_crash(self):
        cfg = {"vision_ai_provider": "custom", "vision_ai_base_url": "http://127.0.0.1:9", "vision_ai_model": "m"}
        with patch.object(fetcher, "fetch_binary", return_value=self._resp()):
            res = vision_ai.analyze_listing({"images": ["http://x/1.jpg"]}, cfg, timeout=2)
        self.assertIn("недоступно", res["error"])


class PhotoEvidenceTest(unittest.TestCase):
    HOME = {"photos": 4, "unique": 4, "studio": 0, "live": 4, "same_setting": True, "tags": 1, "details": 1}

    def test_01_catalog_vs_home_photos(self):
        home = _assess("Худи Stone Island", "носил сезон", 6000, vision={"local": self.HOME})
        cat = _assess("Худи Stone Island", "носил сезон", 6000,
                      vision={"local": {"photos": 4, "unique": 4, "studio": 4, "live": 0}})
        self.assertLess(home["ai"]["prob"], cat["ai"]["prob"])
        self.assertTrue(any("студийные" in r["text"] for r in cat["ai"]["reasons"]))

    def test_02_text_weight_drops_when_item_seen(self):
        txt = _assess("Худи Stone Island", "новое с бирками", 2500)
        seen = _assess("Худи Stone Island", "новое с бирками", 2500, vision={"local": self.HOME})
        self.assertEqual(txt["ai"]["verdict"], "replica")
        self.assertEqual(seen["ai"]["vision"]["text_weight"], 0.6)
        self.assertNotEqual(seen["ai"]["verdict"], "replica")  # «новое за копейки», но вещь снята вживую

    def test_03_ai_vision_original_beats_cheap_price(self):
        vis = {"local": self.HOME, "ai": {"verdict": "original", "confidence": 80, "brand_visible": True,
                                           "green_flags": ["патч горчичного цвета, Certilogo"]}}
        r = _assess("Худи Stone Island новое", "новое с биркой, недорого", 1200, vision=vis)
        self.assertEqual(r["ai"]["verdict"], "original")
        self.assertEqual(r["ai"]["vision"]["text_weight"], 0.35)
        self.assertNotEqual(r["legit"]["light"], "red")

    def test_04_ai_vision_replica_beats_receipt(self):
        vis = {"ai": {"verdict": "replica", "confidence": 85, "brand_visible": True, "red_flags": ["лимонный патч"]}}
        r = _assess("Худи Stone Island", "носил, чек есть", 6000, seller_type="private", vision=vis)
        self.assertEqual(r["ai"]["verdict"], "replica")
        self.assertTrue(any("ИИ-зрение" in x["text"] for x in r["ai"]["reasons"]))

    def test_05_foreign_photo(self):
        loc = {**self.HOME, "foreign": [{"id": 9, "title": "Худи у другого", "distance": 2}]}
        r = _assess("Худи Stone Island", "носил", 6000, vision={"local": loc})
        self.assertTrue(any("чужого объявления" in x["text"] for x in r["ai"]["reasons"]))

    def test_06_version(self):
        self.assertEqual(replica_ai.AI_VERSION, "4.3")


class DbVisionTest(TmpBase):
    def _item(self, **kw):
        return {"source": "avito", "external_id": "777", "url": "https://www.avito.ru/x_777", "title": "Худи Stone Island",
                "price": 6000, "description": "кратко", "images": ["http://x/1.jpg"], **kw}

    def test_01_save_and_hydrate_vision(self):
        lid, _ = db.upsert_listing(self._item(vision_local={"photos": 2, "live": 2, "notes": ["a"]}, deep_fetched=1))
        self.assertEqual(db.get_listing(lid)["vision"]["local"]["photos"], 2)
        db.save_vision(lid, {"ai": {"verdict": "original", "confidence": 77}})
        l = db.get_listing(lid)
        self.assertEqual(l["vision"]["ai"]["verdict"], "original")
        self.assertEqual(l["vision"]["local"]["live"], 2)  # локальный осмотр не затёрт
        self.assertEqual(l["ai"]["vision"]["ai_verdict"], "original")

    def test_02_reuse_deep_fetched(self):
        long_desc = "Носил один сезон, чек есть, покупал в ЦУМе. " * 3
        db.upsert_listing(self._item(description=long_desc, images=["http://x/1.jpg", "http://x/2.jpg"],
                                     seller_id="s1", deep_fetched=1))
        fresh = [self._item(), {**self._item(), "external_id": "888", "url": "https://www.avito.ru/x_888"}]
        self.assertEqual(scheduler.reuse_stored_pages(fresh), 1)
        self.assertEqual(fresh[0]["description"], long_desc)
        self.assertEqual(len(fresh[0]["images"]), 2)
        self.assertEqual(fresh[0]["seller_id"], "s1")
        self.assertTrue(fresh[0]["deep_fetched"])
        self.assertFalse(fresh[1].get("deep_fetched"))

    def test_03_known_hashes(self):
        db.upsert_listing(self._item(image_hash="ff00ff00ff00ff00", seller_id="s1"))
        rows = db.known_photo_hashes()
        self.assertEqual(rows[0][1:3], ("ff00ff00ff00ff00", "s1"))
        self.assertEqual(rows[0][4], "avito:777")

    def test_04_auto_candidates(self):
        two = ["http://x/1.jpg", "http://x/2.jpg"]  # v5.2: лоты с одним фото ИИ-зрение не тратят
        rows = [{"id": 1, "brand": "Nike", "est_profit": 5000, "images": two},
                {"id": 2, "brand": "Stone Island", "est_profit": 1000, "images": two},
                {"id": 3, "brand": "Stone Island", "est_profit": 900, "vision": {"ai": {"verdict": "original"}}, "images": two},
                {"id": 4, "brand": "", "est_profit": 9000, "images": two}]
        self.assertEqual(vision_ai.auto_candidates(rows, 2), [2, 1])



@unittest.skipUnless(vision_local.AVAILABLE, "numpy не установлен")
class VisionRescueTest(TmpBase):
    """«Реплика только по цене» не выкидывается сразу: фото осматриваются, живые фото спасают лот, каталог — нет."""

    def _mk(self, i):
        x = {"source": "avito", "external_id": str(i), "url": f"https://www.avito.ru/x_{i}", "title": "Худи Stone Island",
             "price": 2500, "description": "новое с бирками", "images": [f"http://x/{i}_{k}.jpg" for k in range(3)],
             "location": "Москва"}
        common.enrich_item(x)
        return x

    def test_01_rescue_by_live_photos(self):
        from app import importer, vision

        live = [vision_local.inspect_bytes(_jpeg(p)) for p in (live_photo(1), live_photo(5), tag_photo())]
        stud = [vision_local.inspect_bytes(_jpeg(studio_photo())) for _ in range(3)]
        items = [self._mk(1), self._mk(2)]
        with patch.object(vision_local, "inspect_urls", side_effect=lambda urls, **kw: live if "/1_" in urls[0] else stud), \
                patch.object(vision, "check_items_inplace", return_value=None), \
                patch.object(fetcher, "time_left", return_value=200.0), \
                patch.object(importer, "fetch_item_any", return_value={"description": "новое с бирками, размер M"}):
            stored, _, _, _, _, _, replicas = scheduler.store_items_for_filter(items, None)
        self.assertEqual((stored, replicas), (1, 1))
        l = db.list_listings()[0]
        self.assertEqual(l["external_id"], "1")
        self.assertNotEqual(l["ai"]["verdict"], "replica")
        self.assertEqual(stud and vision_local.summarize(stud)["unique"], 1)  # одинаковые снимки схлопываются


if __name__ == "__main__":
    unittest.main()
