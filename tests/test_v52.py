"""
Тесты Auto-Avito v5.2 «🧾 достоверность + 👁️ ИИ-зрение 2.0»:
  * объявления с 1 фото (число фото известно точно) отсеиваются, минимум — 2 фото (настройка min_photos);
  * одна обложка в выдаче — не повод отсеять: проверяется после открытия страницы;
  * одинаковые снимки (один кадр, залитый 3 раза) — это одно фото;
  * недостоверная информация: «реальная цена в лс», «продано», «фото не мои», оплата на карту, предоплата + мессенджер,
    противоречия бренда / размера / состояния, вердикт ИИ-зрения «другой бренд / другая вещь / фото из интернета»;
  * ИИ-зрение: 6 фото, бирки первыми, без дублей, подсказки к фото, detail=high для бирок, починка не-JSON ответа,
    второй заход при «не видно деталей», новые поля (та ли вещь, одна ли вещь, размер на бирке, артикул);
  * лента / Telegram / отчёт скана учитывают достоверность.
"""
import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import common, config, credibility, db, fetcher, hunter, replica_ai, scheduler, settings, telegram, vision_ai

logging.disable(logging.CRITICAL)
TWO = ["https://img/1.jpg", "https://img/2.jpg"]
THREE = TWO + ["https://img/3.jpg"]


def _item(title="Куртка Stone Island", desc="Носил сезон, состояние отличное", imgs=None, **kw):
    eid = kw.pop("eid", "100")
    x = {"source": "avito", "external_id": eid, "title": title, "description": desc, "params": "",
         "price": 9000, "url": f"https://www.avito.ru/moskva/odezhda/x_{eid}",
         "images": list(THREE if imgs is None else imgs), "seller": "Иван", "location": "Москва", "has_delivery": True}
    x.update(kw)
    x["image_url"] = x["images"][0] if x["images"] else ""
    common.enrich_item(x)
    return x


def _codes(cr):
    return {i["code"]: i["sev"] for i in cr["issues"]}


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
        settings.save_settings({"photo_check_scan": False, "deep_fetch": False, "tg_enabled": False,
                                "vision_local": False})
        hunter.reset_cfg_cache()
        scheduler.pipeline_reset()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        hunter.reset_cfg_cache()
        self.tmp.cleanup()


# ---------------------------------------------------------------------------
# 📷 фото
# ---------------------------------------------------------------------------
class PhotoRuleTest(unittest.TestCase):
    def test_01_one_photo_known_is_rejected(self):
        cr = credibility.check(_item(imgs=TWO[:1], deep_fetched=1, photo_count=1), {})
        self.assertTrue(cr["reject"])
        self.assertEqual(_codes(cr)["few_photos"], "hard")
        self.assertEqual((cr["photos"], cr["photos_known"]), (1, True))

    def test_02_platform_counter_counts(self):
        self.assertTrue(credibility.check(_item(imgs=TWO[:1], photo_count=1), {})["reject"])
        self.assertFalse(credibility.check(_item(imgs=TWO[:1], photo_count=7), {})["reject"])

    def test_03_single_cover_in_search_is_not_rejected(self):
        cr = credibility.check(_item(imgs=TWO[:1]), {})
        self.assertFalse(cr["reject"])
        self.assertEqual(_codes(cr), {"photos_unverified": "info"})

    def test_04_deep_page_without_photos_is_unknown(self):
        # страница открыта, но фото не распарсились (photo_count нет) — не отсеиваем вслепую
        self.assertFalse(credibility.check(_item(imgs=TWO[:1], deep_fetched=1), {})["reject"])

    def test_05_same_snapshot_three_times_is_one_photo(self):
        it = _item(imgs=THREE, deep_fetched=1, photo_count=3, vision_local={"photos": 3, "unique": 1})
        cr = credibility.check(it, {})
        self.assertTrue(cr["reject"])
        self.assertIn("разных снимков 1", cr["issues"][0]["text"])

    def test_06_two_photos_pass_and_setting_respected(self):
        self.assertFalse(credibility.check(_item(imgs=TWO), {})["reject"])
        self.assertFalse(credibility.check(_item(imgs=TWO[:1], photo_count=1), {"min_photos": 1})["reject"])
        self.assertTrue(credibility.check(_item(imgs=TWO, photo_count=2), {"min_photos": 3})["reject"])
        self.assertFalse(credibility.check(_item(imgs=TWO[:1], photo_count=1), {"cred_enabled": False})["reject"])


# ---------------------------------------------------------------------------
# 🧾 недостоверная информация
# ---------------------------------------------------------------------------
class TextSignalsTest(unittest.TestCase):
    def test_01_hard_signals(self):
        cases = {
            "price_bait": _item(desc="Реальная цена в лс"),
            "foreign_photo_text": _item(desc="Фото не мои, взяты из интернета"),
            "card_pay": _item(desc="Оплата на карту сбербанка, отправлю почтой"),
            "sold": _item(title="ПРОДАНО Куртка Stone Island"),
        }
        for code, it in cases.items():
            cr = credibility.check(it, {})
            self.assertTrue(cr["reject"], code)
            self.assertEqual(_codes(cr).get(code), "hard", code)

    def test_02_prepay(self):
        soft = credibility.check(_item(desc="Нужна предоплата 50%"), {})
        self.assertEqual(_codes(soft)["prepay"], "soft")
        self.assertFalse(soft["reject"])
        hard = credibility.check(_item(desc="Только предоплата, пишите в телеграм"), {})
        self.assertTrue(hard["reject"])

    def test_03_negations_are_not_signals(self):
        for d in ("Без предоплаты, Авито Доставка", "Предоплата не нужна", "Пятен, дыр нет. Новая с биркой",
                  "Ни разу не носил, новая с биркой", "Цена окончательная"):
            cr = credibility.check(_item(title="Новая куртка Stone Island с биркой", desc=d), {})
            self.assertEqual(cr["issues"], [], d)

    def test_04_contradictions(self):
        brand = credibility.check(_item(params="Состояние: Б/у Размер: L Бренд: Zara Цвет: чёрный"), {})
        self.assertIn("brand_conflict", _codes(brand))
        fam = credibility.check(_item(title="Кроссовки Jordan 4", params="Бренд: Nike"), {})
        self.assertNotIn("brand_conflict", _codes(fam))
        same = credibility.check(_item(params="Бренд: Stone Island Цвет от производителя: чёрный"), {})
        self.assertNotIn("brand_conflict", _codes(same))
        size = credibility.check(_item(title="Куртка Stone Island размер L", params="Размер: XS Бренд: Stone Island"), {})
        self.assertIn("size_conflict", _codes(size))
        cond = credibility.check(_item(title="Новая куртка Stone Island", desc="Есть пятно на рукаве"), {})
        self.assertIn("cond_conflict", _codes(cond))
        self.assertFalse(cond["reject"])  # одно противоречие — вопрос, а не отсев

    def test_05_many_soft_issues_hide(self):
        it = _item(title="Новая куртка Stone Island размер L", desc="Есть пятно. Пишите в whatsapp",
                   params="Размер: XS Бренд: Zara")
        cr = credibility.check(it, {})
        self.assertLess(cr["score"], 45)
        self.assertTrue(cr["reject"])
        self.assertFalse(credibility.check(it, {"cred_min_score": 0})["reject"])

    def test_06_corpus_good_is_clean(self):
        import sys

        sys.path.insert(0, str(Path(__file__).parent))
        from corpus_v45 import GOOD

        bad = []
        for t in GOOD:
            cr = credibility.check(_item(title=t[0], desc=t[2], price=t[1]), {})
            if cr["reject"]:
                bad.append(t[0])
        self.assertEqual(bad, [])


# ---------------------------------------------------------------------------
# 👁️ ИИ-зрение → достоверность и антиреплика
# ---------------------------------------------------------------------------
class VisionCredTest(unittest.TestCase):
    def _v(self, **ai):
        return _item(vision={"ai": {"verdict": "unclear", "confidence": 70, **ai}})

    def test_01_other_brand_on_photo(self):
        cr = credibility.check(self._v(brand_match="no", brand_seen="Zara"), {})
        self.assertEqual(_codes(cr)["vision_brand"], "hard")
        soft = credibility.check(self._v(brand_match="no", brand_seen="Zara"), {"vision_ai_hide": False})
        self.assertEqual(_codes(soft)["vision_brand"], "soft")
        # модель сама пишет «Stone Island» в brand_seen — противоречия нет
        self.assertNotIn("vision_brand", _codes(credibility.check(self._v(brand_match="no", brand_seen="Stone Island"), {})))

    def test_02_item_mixed_stock_size(self):
        self.assertTrue(credibility.check(self._v(item_match="no", item="кроссовки"), {})["reject"])
        c = _codes(credibility.check(self._v(same_item="no", stock_photos=True), {}))
        self.assertEqual((c.get("vision_mixed"), c.get("vision_stock")), ("soft", "soft"))
        sz = credibility.check(_item(size="L", vision={"ai": {"verdict": "original", "confidence": 80, "size_on_tag": "XS"}}), {})
        self.assertIn("vision_size", _codes(sz))

    def test_03_replica_ai_uses_new_fields(self):
        base = {"verdict": "unclear", "confidence": 40}
        ev = dict((t, w) for w, t, _ in replica_ai.ai_vision_evidence({**base, "stock_photos": True, "same_item": "no"}, True))
        self.assertGreater(ev["catalog"], 0)
        self.assertGreater(ev["vision_bad"], 0)
        strong = replica_ai.ai_vision_evidence({"verdict": "original", "confidence": 80, "tags_seen": ["ворот", "состав"]}, True)
        weak = replica_ai.ai_vision_evidence({"verdict": "original", "confidence": 80}, True)
        self.assertLess(min(w for w, _, _ in strong), min(w for w, _, _ in weak))  # с бирками «оригинал» весомее


class VisionAiTest(unittest.TestCase):
    def test_01_normalize_new_fields(self):
        r = vision_ai.normalize_result({"verdict": "original", "confidence": "77%", "item_match": "да", "same_item": True,
                                        "stock_photos": "false", "brand_seen": "null", "size_on_tag": "M",
                                        "style_code": "761541", "condition_score": "8/10", "defects": "катышки",
                                        "tags_seen": ["ворот", "Certilogo"], "photos_real": "4"})
        self.assertEqual((r["item_match"], r["same_item"], r["stock_photos"]), ("yes", "yes", False))
        self.assertEqual((r["brand_seen"], r["size_on_tag"], r["style_code"]), ("", "M", "761541"))
        self.assertEqual((r["condition_score"], r["photos_real"], r["defects"]), (8, 4, ["катышки"]))

    def test_02_json_repair(self):
        self.assertEqual(vision_ai._extract_json('<think>…</think>{"verdict": "replica", "x": True, "l": [1,],}')["x"], True)
        self.assertEqual(vision_ai._extract_json('Ответ: {"verdict": "original", "n": "a } b"} ещё {')["n"], "a } b")
        self.assertIsNone(vision_ai._extract_json("не могу"))

    def test_03_photo_plan(self):
        imgs = [f"http://x/{i}.jpg" for i in range(8)]
        per = [{}, {"studio": True}, {"live": True}, {"tag": True}, {"blurry": True}, {"live": True}, {"detail": True},
               {"live": True}]
        hashes = ["h0", "h1", "h2", "h3", "h4", "h2", "h6", "h7"]  # фото 5 — дубль фото 2
        plan = vision_ai.photo_plan({"images": imgs, "vision": {"local": {"per_photo": per, "hashes": hashes}}}, 6)
        urls = [u for u, _ in plan]
        self.assertEqual(urls[0], "http://x/3.jpg")
        self.assertEqual(plan[0][1], "крупно бирка/этикетка")
        self.assertNotIn("http://x/5.jpg", urls)  # дубль снимка
        self.assertNotIn("http://x/4.jpg", urls)  # размытое, есть из чего выбрать
        self.assertEqual(len(urls), 6)
        self.assertLess(urls.index("http://x/2.jpg"), urls.index("http://x/1.jpg"))  # живые раньше студийных

    def test_04_prompt(self):
        p = vision_ai.build_prompt("Stone Island", "clothing", "Куртка Stone Island Ghost", "L", ["крупно бирка/этикетка", "живой снимок"])
        for s in ("Ghost", "Заявленный размер: L", "фото 1 — крупно бирка", "same_item", "stock_photos", "size_on_tag", "компас"):
            self.assertIn(s, p)

    def _resp(self):
        import io

        from PIL import Image

        class R:
            status_code = 200
            buf = io.BytesIO()
            Image.new("RGB", (300, 300), (120, 90, 60)).save(buf, "JPEG")
            content = buf.getvalue()
        return R()

    def test_05_second_pass_and_detail(self):
        cfg = {"vision_ai_provider": "proxyapi", "vision_ai_base_url": "https://api.proxyapi.ru/openai/v1",
               "vision_ai_model": "gpt-4.1-mini", "vision_ai_key": "k", "vision_ai_photos": 3}
        calls = []

        def fake_post(url, payload, headers, timeout):
            calls.append(payload)
            if len(calls) == 1:
                ans = {"verdict": "unclear", "confidence": 30, "brand_match": "unknown", "red_flags": []}
            else:
                ans = {"verdict": "original", "confidence": 82, "brand_match": "yes", "tags_seen": ["Certilogo"],
                       "green_flags": ["Certilogo на бирке"]}
            return {"choices": [{"message": {"content": json.dumps(ans)}}]}

        imgs = [f"http://x/{i}.jpg" for i in range(6)]
        per = [{}, {"tag": True}, {}, {}, {}, {}]
        listing = {"brand": "Stone Island", "title": "Куртка Stone Island", "images": imgs,
                   "vision": {"local": {"per_photo": per}}, "description": "секрет"}
        with patch.object(fetcher, "fetch_binary", return_value=self._resp()), patch.object(vision_ai, "_post", fake_post):
            res = vision_ai.analyze_listing(listing, cfg)
        self.assertEqual(len(calls), 2)
        self.assertEqual((res["verdict"], res["passes"]), ("original", 2))
        self.assertIn("Certilogo", res["tags_seen"])
        first_imgs = [p for p in calls[0]["messages"][0]["content"] if p["type"] == "image_url"]
        self.assertEqual(len(first_imgs), 3)
        self.assertEqual(first_imgs[0]["image_url"]["detail"], "high")  # бирка — в высоком разрешении
        self.assertEqual(calls[0]["response_format"], {"type": "json_object"})
        self.assertNotIn("секрет", json.dumps(calls, ensure_ascii=False))

    def test_06_repair_retry_and_response_format_fallback(self):
        cfg = {"vision_ai_provider": "openrouter", "vision_ai_base_url": "https://openrouter.ai/api/v1",
               "vision_ai_model": "m", "vision_ai_photos": 2, "vision_ai_second_pass": False}
        calls = []

        def fake_post(url, payload, headers, timeout):
            calls.append(dict(payload))
            if "response_format" in payload:
                raise RuntimeError("HTTP 400: response_format not supported")
            if len([c for c in calls if "response_format" not in c]) == 1:
                return {"choices": [{"message": {"content": "Похоже на оригинал, но точно сказать не могу"}}]}
            return {"choices": [{"message": {"content": '{"verdict": "unclear", "confidence": 20}'}}]}

        with patch.object(fetcher, "fetch_binary", return_value=self._resp()), patch.object(vision_ai, "_post", fake_post):
            res = vision_ai.analyze_listing({"brand": "Nike", "images": TWO}, cfg)
        self.assertEqual(res["verdict"], "unclear")
        self.assertNotIn("error", res)

    def test_07_auto_candidates_skip_unreliable(self):
        rows = [{"id": 1, "brand": "Stone Island", "images": TWO, "cred_reject": True},
                {"id": 2, "brand": "Stone Island", "images": TWO[:1]},
                {"id": 3, "brand": "Nike", "images": TWO, "est_profit": 9000},
                {"id": 4, "brand": "Stone Island", "images": TWO, "ai_verdict": "check"},
                {"id": 5, "brand": "Stone Island", "images": TWO, "est_profit": 5000}]
        self.assertEqual(vision_ai.auto_candidates(rows, 5), [4, 5, 3])


# ---------------------------------------------------------------------------
# конвейер скана, лента, Telegram, настройки
# ---------------------------------------------------------------------------
class PipelineTest(Base):
    def test_01_enrich_and_filter(self):
        cards = [_item(eid="1", desc="реальная цена в лс", seller="a"), _item(eid="2", imgs=TWO[:1], photo_count=1, seller="b"),
                 _item(eid="3", imgs=TWO[:1], seller="c"), _item(eid="4", seller="d")]
        clean, junk = common.enrich_and_filter(cards, query="stone island")
        self.assertEqual(sorted(c["external_id"] for c in clean), ["3", "4"])
        snap = common.unreliable_snapshot()
        self.assertEqual((snap.get("price_bait"), snap.get("few_photos")), (1, 1))

    def test_02_store_after_deep_fetch(self):
        one = _item(eid="11", imgs=TWO[:1], deep_fetched=1, photo_count=1)
        ok = _item(eid="12", deep_fetched=1, photo_count=3)
        stored, *_ = scheduler.store_items_for_filter([one, ok], None)
        self.assertEqual(stored, 1)
        rep = scheduler.pipeline_report(0)
        self.assertEqual((rep["unreliable"], rep["few_photos"]), (1, 1))
        self.assertEqual(db.list_listings()[0]["external_id"], "12")

    def test_03_feed_hides_unreliable_keeps_saved(self):
        a, _ = db.upsert_listing(_item(eid="21"))
        b, _ = db.upsert_listing(_item(eid="22", imgs=TWO[:1], deep_fetched=1, photo_count=1))
        c, _ = db.upsert_listing(_item(eid="23", imgs=TWO[:1], deep_fetched=1, photo_count=1))
        db.update_listing(c, {"favorite": 1})
        ids = {x["id"] for x in db.list_listings()}
        self.assertEqual(ids, {a, c})
        self.assertEqual({x["id"] for x in db.list_listings(cred="bad")}, {b, c})
        self.assertEqual({x["id"] for x in db.list_listings(cred="all")}, {a, b, c})
        settings.save_settings({"cred_enabled": False})
        self.assertEqual({x["id"] for x in db.list_listings()}, {a, b, c})
        l = db.get_listing(b)
        self.assertEqual(l["cred_level"], "bad")  # отсев выключен, но оценка видна
        self.assertEqual(l["photo_count"], 1)

    def test_04_photo_count_kept(self):
        lid, _ = db.upsert_listing(_item(eid="31", photo_count=5))
        db.upsert_listing(_item(eid="31", photo_count=3))
        self.assertEqual(db.get_listing(lid)["photo_count"], 5)  # из выдачи — максимум
        db.upsert_listing(_item(eid="31", photo_count=4, deep_fetched=1))
        self.assertEqual(db.get_listing(lid)["photo_count"], 4)  # страница объявления точнее

    def test_05_telegram_skips_unreliable(self):
        cfg = {"tg_enabled": True, "tg_token": "t", "tg_chat_id": "c", "tg_min_profit": 0, "tg_only_green": False}
        it = {"est_profit": 5000, "legit": "green", "ai_verdict": "", "status": "new"}
        self.assertTrue(telegram.qualifies(it, cfg))
        self.assertFalse(telegram.qualifies({**it, "cred_reject": True}, cfg))

    def test_06_settings(self):
        s = settings.load_settings()
        self.assertEqual((s["min_photos"], s["cred_min_score"], s["vision_ai_photos"], s["vision_ai_auto"]), (2, 45, 6, 5))
        self.assertTrue(s["cred_enabled"] and s["vision_ai_second_pass"] and s["vision_ai_hide"])
        s = settings.save_settings({"min_photos": 99, "cred_min_score": -5})
        self.assertEqual((s["min_photos"], s["cred_min_score"]), (5, 0))
        settings.SETTINGS_PATH.write_text(json.dumps({"settings_rev": 51, "vision_ai_photos": 4, "vision_ai_auto": 3}),
                                          encoding="utf-8")
        s = settings.load_settings()
        self.assertEqual((s["vision_ai_photos"], s["vision_ai_auto"]), (6, 5))
        settings.SETTINGS_PATH.write_text(json.dumps({"settings_rev": 52, "vision_ai_photos": 4}), encoding="utf-8")
        self.assertEqual(settings.load_settings()["vision_ai_photos"], 4)  # выбор пользователя после v5.2 не трогаем

    def test_07_avito_json_photo_count(self):
        from app import avito

        obj = {"id": 555, "title": "Куртка Stone Island", "urlPath": "/moskva/odezhda/kurtka_555",
               "priceDetailed": {"value": 9000}, "images": [{"208x156": "https://img/a.jpg"}], "imagesCount": 1}
        html = f'<script type="application/json">{json.dumps({"items": [obj]})}</script>'
        found = avito._parse_embedded_json(html, "https://www.avito.ru")
        self.assertEqual((found[0]["photo_count"], len(found[0]["images"])), (1, 1))
        del obj["imagesCount"]  # счётчика нет — число фото неизвестно (не отсеиваем вслепую)
        html = f'<script type="application/json">{json.dumps({"items": [obj]})}</script>'
        self.assertIsNone(avito._parse_embedded_json(html, "https://www.avito.ru")[0]["photo_count"])


if __name__ == "__main__":
    unittest.main()
