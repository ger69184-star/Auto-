"""
Тесты Auto-Avito v4.2 «Guest Engine»:
  * гостевой режим: авторизационные куки вырезаются (профиль, HTTP-сессия, браузер);
  * пул из 3 гостевых профилей data/guest_profiles/p1..p3, ротация и Circuit Breaker 30 с → 2 мин → 5 мин;
  * Retry Queue: капча / пустая заглушка не теряется — повтор на другом профиле/движке, остаток — на следующий скан;
  * лимитер: не больше 2 одновременных запросов на площадку;
  * ночной режим снайпера; метрики загрузки в отчёте скана;
  * перехват XHR-выдачи → встроенный JSON; исходы браузера по каждой ссылке;
  * легит-чек меньше цепляется за цену: дешёвая ношеная вещь от частника не «реплика» и не 🔴.
"""
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from app import avito, common, config, db, fetcher, guest_engine, matcher, scanner, settings
from app.guest_engine import GuestPool, PageFetcher, PageTask, RetryQueue
from tests.test_all import SAMPLE_AVITO_SEARCH_HTML, SAMPLE_RAF_SIMONS_HTML

EMPTY_HTML = "<html><body><div data-marker=\"empty-results\">Ничего не найдено</div></body></html>"
STUB_HTML = "<html><body><div id='app'>Loading challenge...</div></body></html>"
CAPTCHA_HTML = "<html><body><h1>Доступ ограничен: проблема с IP</h1></body></html>"


class TmpBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.patches = [
            patch.object(db, "DB_PATH", base / "test.db"),
            patch.object(settings, "SETTINGS_PATH", base / "settings.json"),
            patch.object(config, "COOKIES_PATH", base / "cookies.json"),
            patch.object(fetcher, "COOKIES_PATH", base / "cookies.json"),
            # v4.4: гостевой режим стал опциональным (по умолчанию — основной профиль, как в 4.1)
            patch.object(guest_engine, "guest_mode", return_value=True),
            patch.object(fetcher, "guest_mode", return_value=True),
        ]
        for p in self.patches:
            p.start()
        db.init_db()
        guest_engine.reset_all()
        self.pool = GuestPool(root=base / "gp")
        self.queue = RetryQueue(base / "gp" / "rq.json")
        self.sleeps: list[float] = []

    def tearDown(self):
        guest_engine.reset_all()
        fetcher.clear_scan_deadline()
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def fetcher_for(self, http=None, browser=None, **kw):
        return PageFetcher(
            "avito", http_fetch=http, browser_fetch=browser,
            parse=lambda h, u: avito._parse_search_html(h, u or config.AVITO_BASE),
            is_empty=fetcher.is_genuine_empty_search_html, is_block=fetcher.is_blocked_html,
            pool=self.pool, queue=self.queue, sleep=self.sleeps.append, **kw,
        )


class GuestModeTest(TmpBase):
    def test_01_auth_cookies_stripped(self):
        recs = [{"name": "sessid", "value": "x"}, {"name": "auth", "value": "1"}, {"name": "u", "value": "guest"},
                {"name": "buyer_location_id", "value": "621540"}, {"name": "refresh_token", "value": "t"}]
        self.assertEqual({r["name"] for r in guest_engine.strip_auth_cookies(recs)}, {"u", "buyer_location_id"})
        prof = guest_engine.POOL.current()
        n = fetcher.inject_browser_cookies(recs + [{"name": "ft", "value": "abc", "domain": ".avito.ru"}], profile=prof)
        self.assertEqual(n, 3)
        names = {r["name"] for r in prof.load_cookies()}
        self.assertNotIn("sessid", names)
        self.assertNotIn("auth", names)
        # профиль лежит в data/guest_profiles/pN рядом с settings.json
        self.assertEqual(prof.root.parent.name, "guest_profiles")
        self.assertEqual(prof.root.parent.parent, Path(settings.SETTINGS_PATH).parent)
        self.assertTrue(fetcher.has_saved_cookies())
        fetcher.reset_http_session(clear_disk=True)
        self.assertFalse(fetcher.has_saved_cookies())

    def test_02_pool_rotation_and_backoff(self):
        self.assertEqual([p.name for p in self.pool.profiles], ["p1", "p2", "p3"])
        self.assertEqual(len({p.impersonate for p in self.pool.profiles}), 3)
        p1 = self.pool.current()
        pause1 = self.pool.report_block(p1)
        self.assertTrue(22 <= pause1 <= 38, pause1)
        p2 = self.pool.current()
        self.assertNotEqual(p1.name, p2.name)
        pause2 = self.pool.report_block(p2)
        self.assertTrue(90 <= pause2 <= 150, pause2)
        p3 = self.pool.current()
        pause3 = self.pool.report_block(p3)
        self.assertTrue(225 <= pause3 <= 375, pause3)
        self.assertGreater(self.pool.breaker_open(), 0)  # все три остывают → площадка на паузе
        self.assertEqual(self.pool.status()["level"], 3)
        self.pool.reset()
        self.assertEqual(self.pool.breaker_open(), 0)
        self.assertEqual(guest_engine.backoff_for_level(0), 0.0)

    def test_03_retry_queue_persistent(self):
        self.queue.push("avito", "https://www.avito.ru/x?q=a", "a (стр. 1)", query="a", attempts=2)
        self.queue.push("avito", "https://www.avito.ru/x?q=a", "a (стр. 1)", query="a", attempts=3)  # без дублей
        self.queue.push("youla", "https://youla.ru/x", "y")
        self.assertEqual(self.queue.pending("avito"), 1)
        again = RetryQueue(self.queue.path)  # переживает перезапуск
        got = guest_engine.tasks_from_queue("avito", 3, queue=again)
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0].from_queue)
        self.assertEqual(got[0].attempts, 3)
        self.assertEqual(again.pending("avito"), 0)
        self.assertEqual(again.pending("youla"), 1)

    def test_04_limiter_max_two_parallel(self):
        lim = guest_engine.SiteLimiter()
        active, peak = [0], [0]
        lock = threading.Lock()

        def job():
            with lim.slot():
                with lock:
                    active[0] += 1
                    peak[0] = max(peak[0], active[0])
                time.sleep(0.05)
                with lock:
                    active[0] -= 1

        with patch.object(guest_engine, "request_gap", return_value=0.0):
            ts = [threading.Thread(target=job) for _ in range(6)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(peak[0], 2)
        g = guest_engine.request_gap()
        lo, hi = guest_engine.gap_range()  # v4.3: пауза берётся из профиля скорости (по умолчанию 1.3–2.8 с)
        self.assertTrue(min(lo, 0.5) <= g <= hi, (g, lo, hi))

    def test_05_sniper_night_mode(self):
        night = datetime(2026, 12, 2, 3, 15)
        day = datetime(2026, 12, 2, 14, 0)
        for _ in range(20):
            self.assertTrue(240 <= guest_engine.sniper_interval({"sniper_interval_sec": 45}, night) <= 420)
            self.assertTrue(30 <= guest_engine.sniper_interval({"sniper_interval_sec": 45}, day) <= 52)
        self.assertLessEqual(guest_engine.sniper_interval({"sniper_interval_sec": 45, "sniper_night_mode": False}, night), 52)
        self.assertTrue(guest_engine.is_night(datetime(2026, 12, 2, 0, 0)))
        self.assertFalse(guest_engine.is_night(datetime(2026, 12, 2, 8, 0)))
        self.assertTrue(settings.load_settings()["sniper_night_mode"])


class PageFetcherTest(TmpBase):
    def test_06_http_first_try(self):
        calls = []

        def http(url, prof):
            calls.append(prof.name)
            return 200, SAMPLE_AVITO_SEARCH_HTML if "p=1" in url else EMPTY_HTML, url

        pf = self.fetcher_for(http=http, browser=lambda ts: self.fail("браузер не нужен"))
        tasks = [PageTask(f"https://www.avito.ru/all?q=x&p={i}", f"стр {i}") for i in (1, 2, 3)]
        pf.run(tasks)
        m = pf.metrics.as_dict()
        self.assertEqual((m["first_try"], m["via_retry"], m["queued"]), (3, 0, 0))
        self.assertEqual([t.status for t in tasks], ["ok", "empty", "empty"])
        self.assertEqual(len(set(calls)), 2)  # два потока — два разных гостевых профиля

    def test_07_stub_goes_to_browser_and_counts_as_retry(self):
        pf = self.fetcher_for(http=lambda u, p: (200, STUB_HTML, u),
                              browser=lambda ts: [("ok", SAMPLE_RAF_SIMONS_HTML) for _ in ts], parallel=1)
        tasks = [PageTask("https://www.avito.ru/all?q=raf", "raf")]
        pf.run(tasks)
        self.assertEqual(tasks[0].status, "ok")
        self.assertEqual(len(tasks[0].cards), 2)
        m = pf.metrics.as_dict()
        self.assertEqual((m["first_try"], m["via_retry"], m["stubs"]), (0, 1, 1))
        self.assertEqual(self.sleeps, [])  # смена движка без паузы

    def test_08_captcha_rotates_profile_pauses_and_retries(self):
        seen = []

        def browser(ts):
            seen.append(self.pool.current().name)
            if len(seen) == 1:  # первая попытка — капча на первой ссылке, остальные не трогаем
                return [("ok", CAPTCHA_HTML)] + [("skipped", "")] * (len(ts) - 1)
            return [("ok", SAMPLE_AVITO_SEARCH_HTML) for _ in ts]

        pf = self.fetcher_for(http=None, browser=browser, engine_mode="browser")
        tasks = [PageTask(f"https://www.avito.ru/all?q=x&p={i}", f"стр {i}") for i in (1, 2)]
        pf.run(tasks)
        self.assertEqual([t.status for t in tasks], ["ok", "ok"])
        self.assertNotEqual(seen[0], seen[1])  # повтор — уже на другом гостевом профиле
        self.assertEqual(len(self.sleeps), 1)
        self.assertTrue(22 <= self.sleeps[0] <= 38)  # 1-я ступень паузы ~30 с
        m = pf.metrics.as_dict()
        self.assertEqual((m["captchas"], m["rotations"], m["first_try"], m["via_retry"]), (1, 1, 1, 1))

    def test_09_no_time_left_parks_pages_for_next_scan(self):
        fetcher.set_scan_deadline(time.time() + 40)  # 30-секундная пауза не помещается
        pf = self.fetcher_for(http=None, browser=lambda ts: [("ok", CAPTCHA_HTML) for _ in ts], engine_mode="browser")
        tasks = [PageTask("https://www.avito.ru/all?q=x&p=1", "стр 1", query="x")]
        pf.run(tasks)
        fetcher.clear_scan_deadline()
        self.assertEqual(pf.metrics.queued, 1)
        self.assertEqual(self.queue.pending("avito"), 1)
        self.assertEqual(self.sleeps, [])
        self.assertTrue(any("очереди повторов" in w for w in pf.warnings))
        # следующий скан: страница из очереди догружается и считается «через повтор»
        self.pool.reset()
        pf2 = self.fetcher_for(http=lambda u, p: (200, SAMPLE_AVITO_SEARCH_HTML, u), browser=None)
        t2 = guest_engine.tasks_from_queue("avito", queue=self.queue)
        pf2.run(t2)
        self.assertEqual(pf2.metrics.via_retry, 1)
        self.assertEqual(self.queue.pending("avito"), 0)

    def test_10_breaker_open_skips_site(self):
        for p in self.pool.profiles:
            p.cooldown_until = time.time() + 600
        fetcher.set_scan_deadline(time.time() + 100)
        pf = self.fetcher_for(http=lambda u, p: self.fail("площадка на паузе"), browser=None)
        tasks = [PageTask("https://www.avito.ru/all?q=x", "x")]
        pf.run(tasks)
        self.assertEqual(self.queue.pending("avito"), 1)
        self.assertTrue(any("антибот-пауза" in w for w in pf.warnings))

    def test_11_http_captcha_then_browser(self):
        def http(url, prof):
            raise fetcher.BlockedError("Avito включил антибот-защиту (HTTP 429)", status_code=429)

        pf = self.fetcher_for(http=http, browser=lambda ts: [("ok", SAMPLE_AVITO_SEARCH_HTML) for _ in ts], parallel=1)
        tasks = [PageTask("https://www.avito.ru/all?q=x&p=1", "1"), PageTask("https://www.avito.ru/all?q=x&p=2", "2")]
        pf.run(tasks)
        self.assertEqual([t.status for t in tasks], ["ok", "ok"])
        m = pf.metrics.as_dict()
        self.assertEqual((m["first_try"], m["via_retry"], m["captchas"]), (1, 1, 1))
        self.assertGreater(self.pool.profiles[0].cooldown_until, time.time())


class PipelineTest(TmpBase):
    def test_12_scan_reports_fetch_metrics(self):
        resp_block = fetcher.BlockedError("Avito включил антибот-защиту (HTTP 403)", status_code=403)
        with patch.object(avito.AvitoHttpSession, "get", side_effect=resp_block), \
             patch.object(avito.AvitoHttpSession, "warmup", return_value=None), \
             patch.object(avito, "_fetch_urls_via_browser",
                          side_effect=lambda urls, **kw: ([SAMPLE_RAF_SIMONS_HTML] * len(urls), "browser:chrome", [],
                                                          [("ok", SAMPLE_RAF_SIMONS_HTML)] * len(urls))):
            r = avito.scan_avito_pipeline(query="RAF Simons", pages=1)
        self.assertEqual(len(r["items"]), 2)
        self.assertIn("browser", r["engine"])
        f = r["fetch"]
        self.assertEqual(f["pages_total"], len(r["urls_scanned"]))
        self.assertEqual(f["captchas"], 1)
        self.assertEqual(f["first_try"] + f["via_retry"], f["pages_total"])
        self.assertIn("elapsed_sec", f)
        merged = guest_engine.merge_metrics([f, {"first_try": 2, "pages_total": 2}])
        self.assertEqual(merged["pages_total"], f["pages_total"] + 2)

    def test_13_browser_outcomes_compat_and_xhr(self):
        self.assertEqual(avito.browser_outcomes(([], "browser", ["таймаут"]), 2), [("error", ""), ("error", "")])
        self.assertEqual(avito.browser_outcomes((["<a>"], "b", []), 2), [("ok", "<a>"), ("empty", "")])
        self.assertEqual(avito.browser_outcomes(([], "b", [], [("captcha", "")]), 2), [("captcha", ""), ("skipped", "")])
        body = ('{"items":[{"id":4321987654,"title":"Куртка Stone Island","urlPath":"/moskva/odezhda_obuv_aksessuary/kurtka_4321987654",'
                '"priceDetailed":{"value":5500},"images":[{"640x480":"https://img.avito.st/1.jpg"}]}]}')
        html = "<html><body></body></html>".replace("</body>", avito._xhr_scripts([body]) + "</body>")
        items = avito._parse_search_html(html, config.AVITO_BASE)
        self.assertEqual(items[0]["external_id"], "4321987654")
        self.assertEqual(items[0]["price"], 5500)
        self.assertEqual(items[0]["images"], ["https://img.avito.st/1.jpg"])
        self.assertTrue(avito._has_page_data('<script>window.__initialData__ = "x"</script>', avito._DATA_MARKERS_AVITO))
        self.assertNotIn("stylesheet", guest_engine.BLOCK_TYPES_SEARCH)  # v4.4: CSS не режем (антибот)
        self.assertNotIn("image", guest_engine.BLOCK_TYPES_DEEP)
        for d in ("mc.yandex.ru", "google-analytics.com", "doubleclick.net", "adfox", "an.yandex.ru"):
            self.assertIn(d, avito.BLOCKED_TRACKER_DOMAINS)

    def test_14_scanner_merges_metrics(self):
        fake = {"items": [], "raw_found": 0, "junk_filtered": 0, "engine": "chrome_tls", "warnings": [],
                "fetch": {"pages_total": 3, "first_try": 2, "via_retry": 1, "elapsed_sec": 4.2}}
        with patch.object(scanner, "_run_source", return_value=fake):
            r = scanner.scan_marketplaces({"query": "x"}, ["avito", "youla"])
        self.assertEqual(r["fetch_metrics"]["pages_total"], 6)
        self.assertEqual(r["by_source"]["avito"]["fetch"]["via_retry"], 1)


def _assess(title, desc, price, **kw):
    d = {"source": "avito", "title": title, "description": desc, "params": "", "price": price,
         "images": ["a", "b", "c"], "location": "Москва"}
    d.update(kw)
    common.enrich_item(d)
    return matcher.full_assessment(d, commission_pct=7.0, cfg={"season_month_override": 12})


class PriceLegitTest(unittest.TestCase):
    def test_15_cheap_worn_private_is_not_fake(self):
        r = _assess("Худи Stone Island", "носил пару сезонов, продаю вещи мужа, есть следы носки", 1500,
                    seller_type="private")
        self.assertNotEqual(r["legit"]["light"], "red")
        self.assertNotEqual(r["ai"]["verdict"], "replica")
        self.assertNotEqual(r["auth"]["level"], "high")
        self.assertGreater(r["econ"]["est_profit"], 0)

    def test_16_price_alone_never_red(self):
        for title, price in (("Куртка Arc'teryx Beta", 2500), ("Свитшот Stone Island", 1200), ("Кроссовки Nike Air Max 90", 900)):
            r = _assess(title, "состояние хорошее, размер L", price)
            self.assertNotEqual(r["legit"]["light"], "red", title)
            self.assertNotEqual(r["auth"]["level"], "high", title)

    def test_17_real_replica_still_caught(self):
        r = _assess("Худи Stone Island новое", "реплика 1:1, качество люкс, все размеры в наличии", 1500)
        self.assertEqual(r["ai"]["verdict"], "replica")
        self.assertEqual(r["legit"]["light"], "red")

    def test_18_cheap_threshold(self):
        # v4.4: порог снова 300 ₽ (как в 4.1)
        ok = {"source": "avito", "title": "Футболка Barbour", "description": "носил", "price": 350}
        common.enrich_item(ok)
        self.assertFalse(matcher.is_junk_listing(ok)[0])
        bad = {"source": "avito", "title": "Футболка Barbour", "description": "носил", "price": 250}
        common.enrich_item(bad)
        self.assertTrue(matcher.is_junk_listing(bad)[0])


if __name__ == "__main__":
    unittest.main()
