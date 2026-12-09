"""
Тесты Auto-Avito v5.4.1 «Багфиксы и ускорение»:
  * пул соединений SQLite: переиспользование в потоке, вложенные вызовы, откат незавершённой транзакции;
  * поиск дублей фото по индексу блоков хэша — тот же результат, что и полный перебор; пишутся только изменения;
  * поиск в ленте: «%» и «_» — обычные символы, limit ограничен;
  * разбор запроса: «Triple S» → triples, коллаб «Jordan 4 x Off-White» — второй бренд остаётся словом модели;
  * «кроссовки» не дописываются к запросу с моделью;
  * кэш настроек (копии, сброс при сохранении) и атомарная запись;
  * Telegram: подпись по целым строкам, повтор после 429;
  * сканер: флаг running снимает только свой прогон, ошибка скана — понятный ответ;
  * очередь ИИ-зрения освобождает слот потока.
"""
import asyncio
import json
import logging
import random
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from app import avito, common, config, db, fetcher, matcher, query_intent as qi, scheduler, settings, telegram, vision_ai

logging.disable(logging.CRITICAL)
TWO = ["https://img/1.jpg", "https://img/2.jpg"]


def _card(title, eid, price=6000, **kw):
    c = {"source": "avito", "external_id": str(eid), "title": title, "description": "Носил аккуратно", "params": "",
         "price": price, "url": f"https://www.avito.ru/moskva/odezhda/x_{eid}", "images": list(TWO),
         "seller": f"user{eid}", "location": "Москва", "has_delivery": True}
    c["image_url"] = c["images"][0]
    c.update(kw)
    common.enrich_item(c)
    return c


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.base = base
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
        db.close_pool()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()


class TestConnectionPool(Base):
    def test_reused_in_thread(self):
        c1 = db._connect()
        c1.close()
        c2 = db._connect()
        c2.close()
        self.assertIs(c1, c2)

    def test_nested_gets_separate_connection(self):
        outer = db._connect()
        inner = db._connect()
        try:
            self.assertIsNot(outer, inner)
            self.assertEqual(inner.execute("SELECT ulower('ЁЖИК')").fetchone()[0], "ежик")
        finally:
            inner.close()
            outer.close()
        again = db._connect()
        again.close()
        self.assertIs(again, outer)

    def test_close_rolls_back_uncommitted(self):
        c = db._connect()
        c.execute("INSERT INTO meta (key, value) VALUES ('x_test', '1')")
        c.close()  # без commit — как у настоящего закрытия, изменения пропадают
        c2 = db._connect()
        try:
            self.assertIsNone(c2.execute("SELECT value FROM meta WHERE key = 'x_test'").fetchone())
        finally:
            c2.close()

    def test_other_threads_and_close_pool(self):
        lid, _ = db.upsert_listing(_card("Куртка Stone Island", 1))
        seen = []

        def worker():
            seen.append(db.get_listing(lid)["title"])

        t = threading.Thread(target=worker)
        t.start()
        t.join()
        self.assertEqual(seen, ["Куртка Stone Island"])
        db.close_pool()
        self.assertEqual(db.get_listing(lid)["title"], "Куртка Stone Island")  # после закрытия — новое соединение

    def test_upsert_fast(self):
        import time

        cards = [_card(f"Худи Carhartt {i}", i) for i in range(200)]
        t0 = time.time()
        for c in cards:
            db.upsert_listing(c)
        self.assertLess(time.time() - t0, 3.0)
        self.assertEqual(len(db.list_listings(limit=500)), 200)


class TestPhotoDupes(Base):
    @staticmethod
    def _old(items, d=4):
        roots, groups = [], {}
        for lid, h, seller, brand in items:
            for rid, rh, rb in roots:
                if (h ^ rh).bit_count() <= d and (not brand or not rb or brand == rb):
                    groups[rid].append((lid, seller))
                    break
            else:
                roots.append((lid, h, brand))
                groups[lid] = [(lid, seller)]
        return groups

    def test_same_result_as_full_scan(self):
        random.seed(7)
        base_hashes = [random.getrandbits(64) for _ in range(12)]
        cards = []
        for i in range(160):
            h = random.choice(base_hashes)
            for _ in range(random.randint(0, 6)):
                h ^= 1 << random.randrange(64)
            cards.append(_card(f"Кофта Nike {i}", i + 1, image_hash=f"{h:016x}", seller=f"s{random.randrange(30)}"))
        for c in cards:
            db.upsert_listing(c)
        res = db.refresh_photo_dupes()
        conn = db._connect()
        try:
            rows = conn.execute("SELECT id, image_hash, seller, source, brand, photo_dupes, dup_of FROM listings ORDER BY id").fetchall()
        finally:
            conn.close()
        from app.vision import DUPE_GROUP_MAX, informative_hash

        items = [(r["id"], int(r["image_hash"], 16), f"{r['source']}:{(r['seller'] or '').strip().lower()}",
                  (r["brand"] or "").strip().lower()) for r in rows if informative_hash(r["image_hash"])]
        expected = {}
        for root, members in self._old(items).items():
            n_other = len({s for _, s in members}) - 1
            for lid, _ in members:
                if n_other <= 0 or len(members) > DUPE_GROUP_MAX:
                    expected[lid] = (max(0, n_other), None)
                else:
                    expected[lid] = (n_other, None if lid == root else root)
        got = {r["id"]: (r["photo_dupes"] or 0, r["dup_of"]) for r in rows if r["id"] in expected}
        self.assertEqual(got, expected)
        self.assertGreater(res["checked"], 0)
        self.assertEqual(db.refresh_photo_dupes()["updated"], 0)  # повторный прогон ничего не переписывает


class TestListingSearch(Base):
    def test_like_wildcards_are_literal(self):
        for i, t in enumerate(["Куртка Stone Island 100% оригинал", "Nike air_max 90", "Худи Carhartt"]):
            db.upsert_listing(_card(t, i + 1))
        with patch.object(settings, "load_settings", return_value={**settings.defaults(), "cred_enabled": False,
                                                                    "replica_ai_enabled": False}):
            self.assertEqual([x["title"] for x in db.list_listings(q="100%")], ["Куртка Stone Island 100% оригинал"])
            self.assertEqual([x["title"] for x in db.list_listings(q="_")], ["Nike air_max 90"])
            self.assertEqual(len(db.list_listings(q="")), 3)
            self.assertEqual(len(db.list_listings(limit=10 ** 9)), 3)
            self.assertEqual(len(db.list_listings(limit=1)), 1)


class TestQueryParsing(unittest.TestCase):
    def test_triple_s(self):
        p = qi.parse_query("balenciga triple s")[0]
        self.assertEqual(p["brand"], "Balenciaga")
        self.assertEqual(p["model"], ["triples"])
        items = [_card(t, i) for i, t in enumerate(["Кроссовки Balenciaga Triple S 42", "Balenciaga triple-s",
                                                    "Balenciaga TripleS", "Balenciaga Speed trainer"])]
        kept, dropped = qi.apply(items, "balenciga triple s", [])
        self.assertEqual(len(kept), 3)
        self.assertTrue(all(x["model_match"] == "full" for x in kept))
        self.assertEqual([x["title"] for x, _ in dropped], ["Balenciaga Speed trainer"])

    def test_collab_keeps_second_brand(self):
        p = qi.parse_query("Jordan 4 x Off-White")[0]
        self.assertIn("jordan", p["model"])
        self.assertIn("4", p["model"])
        items = [_card("Nike Air Jordan 4 Off-White Sail 43", 1), _card("Худи Off-White 4 размер", 2)]
        kept, dropped = qi.apply(items, "Jordan 4 x Off-White", [])
        self.assertEqual([x["external_id"] for x in kept], ["1"])
        self.assertEqual(len(dropped), 1)

    def test_no_collab_keeps_old_behaviour(self):
        p = qi.parse_query("Nike Air Jordan 1")[0]
        self.assertEqual(p["brand"], "Jordan")
        self.assertNotIn("nike", p["model"])
        p2 = qi.parse_query("Bape shark x minion")[0]
        self.assertEqual((p2["brand"], p2["model"]), ("BAPE", ["shark", "minion"]))

    def test_footwear_query_with_model_no_sneakers_suffix(self):
        q = avito._plan_queries("Yeezy 350, Nike", "footwear", folk=False)
        self.assertEqual(q, ["Yeezy 350", "Nike кроссовки"])


class TestMatcherCaches(unittest.TestCase):
    def test_word_hits(self):
        self.assertEqual(matcher.word_hits(("люкс", "lux", "premium"), "качество люкс premium"), ["люкс", "premium"])
        self.assertEqual(matcher.word_hits(("люкс",), "люксембург"), [])
        self.assertEqual(matcher.word_hits(("люкс",), "люксовый", right=False), ["люкс"])

    def test_detect_slang_returns_fresh_list(self):
        a = matcher.detect_slang("кофта с очками")
        a.append(("x", "y"))
        self.assertNotIn(("x", "y"), matcher.detect_slang("кофта с очками"))

    def test_norm(self):
        self.assertEqual(matcher._norm("  Ёлка\n  ЗЕЛЁНАЯ "), "елка зеленая")
        self.assertEqual(matcher._norm(None), "")
        self.assertEqual(matcher._norm(123), "123")


class TestSettingsCache(Base):
    def test_copies_and_invalidation(self):
        a = settings.load_settings()
        a["my_city"] = "испорчено"
        self.assertNotEqual(settings.load_settings().get("my_city"), "испорчено")
        settings.save_settings({"my_city": "Казань"})
        self.assertEqual(settings.load_settings()["my_city"], "Казань")
        self.assertFalse((self.base / "settings.json.tmp").exists())
        self.assertEqual(json.loads((self.base / "settings.json").read_text(encoding="utf-8"))["my_city"], "Казань")

    def test_external_edit_is_seen(self):
        settings.save_settings({"my_city": "Казань"})
        settings.load_settings()
        data = json.loads((self.base / "settings.json").read_text(encoding="utf-8"))
        data["my_city"] = "Новосибирск-на-Оби"  # другой размер файла → кэш точно сброшен
        (self.base / "settings.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(settings.load_settings()["my_city"], "Новосибирск-на-Оби")


class TestTelegram(unittest.TestCase):
    def test_caption_cut_by_lines(self):
        text = "🟢 <b>Заголовок</b>\n" + "\n".join(f"строка {i} <b>{i}</b>" for i in range(200))
        cap = telegram._caption(text)
        self.assertLessEqual(len(cap), 1024)
        self.assertEqual(cap.count("<b>"), cap.count("</b>"))
        self.assertEqual(telegram._caption("коротко"), "коротко")

    def test_retry_after_429(self):
        r429 = MagicMock(content=b"1")
        r429.json.return_value = {"ok": False, "error_code": 429, "parameters": {"retry_after": 1}}
        rok = MagicMock(content=b"1")
        rok.json.return_value = {"ok": True}
        with patch.object(telegram.requests, "post", side_effect=[r429, rok]) as post, \
                patch.object(telegram.time, "sleep") as sl, patch.object(telegram, "MIN_GAP_SEC", 0):
            res = telegram._call("tok", "sendMessage", {"chat_id": 1, "text": "x"})
        self.assertTrue(res["ok"])
        self.assertEqual(post.call_count, 2)
        self.assertTrue(any(c.args and c.args[0] >= 1 for c in sl.call_args_list))


class TestSchedulerRuns(Base):
    def test_stale_run_does_not_clear_flag(self):
        old = scheduler._begin_run()
        scheduler.STATE["running"] = False  # «завис» → сброшен
        new = scheduler._begin_run()
        self.assertFalse(scheduler._end_run(old))
        self.assertTrue(scheduler.STATE["running"])
        self.assertTrue(scheduler._end_run(new))
        self.assertFalse(scheduler.STATE["running"])

    def test_scan_error_gives_warning(self):
        settings.save_settings({"tg_enabled": False})
        with patch.object(scheduler, "scan_marketplaces", side_effect=ValueError("сломалось")):
            res = asyncio.run(scheduler.run_manual_scan({"query": "Nike", "sources": ["avito"]}))
        self.assertFalse(res["skipped"])
        self.assertIn("сломалось", res["warnings"][0])
        self.assertFalse(scheduler.STATE["running"])


class TestVisionQueue(unittest.TestCase):
    def test_worker_frees_slot(self):
        with vision_ai._QLOCK:
            vision_ai._QUEUE.clear()
        vision_ai._WORKER[0] = threading.current_thread()
        vision_ai._worker()
        self.assertIsNone(vision_ai._WORKER[0])
        self.assertFalse(vision_ai.STATE["running"])


if __name__ == "__main__":
    unittest.main()
