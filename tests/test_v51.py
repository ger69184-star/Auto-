"""
Тесты Auto-Avito v5.1 «чистка + максимум оригиналов»:
  * план Avito: цена бренда поделена на полосы БЕЗ пересечений (🎯 зона сделок / верх до потолка / 💸 низ);
  * ⛏ дожим: доп. страницы, пока есть время скана; лимит по профилю скорости; поток с кончившейся выдачей не листаем;
  * опечатки для обуви и масс-маркета, кириллица на Юле/Мешке, больше страниц по умолчанию;
  * исправленные баги: счётчики «перекупов» и «🔴 низкого доверия» в отчёте, дубль id в настройках;
  * удалённое: гостевой режим, очередь повторов, мёртвые функции и неиспользуемые API.
"""
import logging
import re
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from app import avito, config, db, fetcher, guest_engine, hunter, scanner, scheduler, settings

logging.disable(logging.CRITICAL)
ROOT = Path(__file__).resolve().parent.parent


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
        settings.save_settings({"photo_check_scan": False, "deep_fetch": False, "tg_enabled": False})
        hunter.reset_cfg_cache()
        hunter.stats_reset()

    def tearDown(self):
        fetcher.clear_scan_deadline()
        for p in self.patches:
            p.stop()
        hunter.reset_cfg_cache()
        self.tmp.cleanup()

    def plan(self, query, pages=2, item_type="clothing", mode="normal"):
        base, extra = [], []

        def fake(urls_plan, engine_mode, on_progress, bonus=None, bonus_max=0):
            base.extend(urls_plan)
            extra.extend((bonus or [])[:bonus_max])
            return [], [], False, "test", {}

        with patch.object(avito, "classic_avito_pages", fake):
            avito.scan_avito_pipeline(query, pages=pages, mode=mode, item_type=item_type)
        return base, extra


def _rng(url):
    m_lo = re.search(r"pmin=(\d+)", url)
    m_hi = re.search(r"pmax=(\d+)", url)
    return (int(m_lo.group(1)) if m_lo else None, int(m_hi.group(1)) if m_hi else None)


class PlanTest(Base):
    def test_01_price_bands_do_not_overlap(self):
        base, _ = self.plan("stone island")
        deal = [u for u, lbl in base if lbl.startswith("🎯")]
        top = [u for u, lbl in base if lbl.startswith("stone island ") and "–" in lbl]
        low = [u for u, lbl in base if lbl.startswith("💸")]
        self.assertTrue(deal and top and low)
        d_lo, d_hi = _rng(deal[0])
        t_lo, t_hi = _rng(top[0])
        l_lo, l_hi = _rng(low[0])
        self.assertEqual((d_lo, d_hi), (2600, 11000))
        self.assertEqual(t_lo, d_hi)           # верх начинается там, где кончается зона сделок
        self.assertEqual(t_hi, 27000)          # умный потолок 1.6×
        self.assertEqual(l_hi, d_lo)           # низ — до начала зоны сделок
        self.assertLessEqual(l_lo or 0, 300)  # низ — от порога «мусорной» цены
        self.assertEqual(len({u for u, _ in base}), len(base))  # ни одной повторной ссылки

    def test_02_bigger_plan_and_bonus(self):
        base, bonus = self.plan("stone island", pages=3)
        self.assertGreaterEqual(len(base), 10)  # в 5.0 было 6
        self.assertTrue(bonus)
        self.assertFalse({lbl for _u, lbl in base} & {lbl for _u, lbl in bonus})
        # в дожиме — другие опечатки и «народные» описания без бренда, даже если folk выключен
        self.assertFalse(settings.load_settings()["folk_queries"])
        self.assertTrue(any(lbl.startswith("💎 кофта с компасом") for _u, lbl in bonus))
        self.assertTrue(any(lbl.startswith("💎 стоун айленд") for _u, lbl in bonus))
        two, _ = self.plan("stone island, cp company")
        self.assertEqual(len(two), 14)  # в 5.0 было 10

    def test_03_footwear_gems_and_sniper(self):
        base, _ = self.plan("nike", item_type="footwear")
        self.assertIn("💎 найк кроссовки (стр. 1)", [lbl for _u, lbl in base])
        sn, bonus = self.plan("stone island", mode="sniper")
        self.assertEqual(len(sn), 1)
        self.assertEqual(bonus, [])  # снайпер без дожима

    def test_04_new_gem_aliases_keep_brand(self):
        from app.matcher import detect_brand

        for word, brand in (("найки", "Nike"), ("джорданы 4", "Jordan"), ("вансы олд скул", "Vans"),
                            ("калвин кляйн", "Calvin Klein"), ("стон айлэнд", "Stone Island")):
            self.assertEqual(detect_brand(word), brand, word)
        self.assertIn("найк", hunter.gem_queries("Nike", 4))

    def test_05_defaults_more_pages(self):
        s = settings.load_settings()
        self.assertEqual((s["speed_profile"], s["max_pages"], s["extra_pages"]), ("balanced", 3, 14))
        self.assertEqual(settings.save_settings({"speed_profile": "safe"})["extra_pages"], 4)
        self.assertEqual(settings.save_settings({"speed_profile": "fast"})["extra_pages"], 24)
        s = settings.save_settings({"speed_profile": "custom", "extra_pages": 99})
        self.assertEqual(s["extra_pages"], 40)
        self.assertEqual(avito.extra_pages_limit(s), 40)
        from app.models import ScanManual

        self.assertEqual(ScanManual().pages, 2)
        html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<option value="2" selected>', html)

    def test_06_youla_meshok_search_cyrillic_too(self):
        got = {}

        def fake_youla(queries, **kw):
            got["youla"] = queries
            return {"items": [], "raw_found": 0, "junk_filtered": 0, "engine": "x", "blocked": False, "warnings": []}

        with patch("app.youla.scan_youla", fake_youla):
            scanner._run_source("youla", {"query": "stone island", "pages": 2}, "normal", None)
        self.assertEqual(got["youla"][0], "stone island")
        self.assertTrue(any(re.search("[а-я]", q) for q in got["youla"][1:]), got["youla"])


def _resp(url):
    return fetcher.SimpleResponse(status_code=200, text=url, content=b"", url=url, headers={})


class BonusFetchTest(Base):
    def run_pages(self, plan, bonus, bonus_max, short=()):
        """short — подстроки ссылок, на которых выдача «кончилась» (3 карточки вместо 50)."""
        got = []

        def fake_get(self_, url, *a, **kw):
            got.append(url)
            return _resp(url)

        def fake_parse(html, base):
            n = 3 if any(s in html for s in short) else 50
            return [{"external_id": f"{html}#{i}", "url": f"{html}#{i}"} for i in range(n)]

        with patch.object(avito.AvitoHttpSession, "get", fake_get), \
             patch.object(avito.AvitoHttpSession, "warmup", lambda self_: None), \
             patch.object(avito, "_parse_search_html", fake_parse):
            res = avito.classic_avito_pages(plan, "http", None, bonus=bonus, bonus_max=bonus_max)
        return got, res

    def test_07_bonus_pages_loaded_up_to_limit(self):
        plan = [("u/a?p=1", "a (стр. 1)")]
        bonus = [(f"u/a?p={i}", f"a (стр. {i})") for i in range(2, 8)]
        got, (cards, _w, blocked, _e, metrics) = self.run_pages(plan, bonus, bonus_max=3)
        self.assertEqual(got, ["u/a?p=1", "u/a?p=2", "u/a?p=3", "u/a?p=4"])
        self.assertEqual(metrics["bonus_pages"], 3)
        self.assertEqual(metrics["pages_total"], 1)
        self.assertEqual(metrics["first_try"], 1)
        self.assertFalse(blocked)
        self.assertEqual(len(cards), 200)

    def test_08_exhausted_stream_is_not_paged_further(self):
        plan = [("u/a?p=1", "a (стр. 1)"), ("u/b?p=1", "b (стр. 1)"), ("u/a?p=2", "a (стр. 2)")]
        bonus = [("u/a?p=3", "a (стр. 3)"), ("u/b?p=2", "b (стр. 2)"), ("u/b?p=3", "b (стр. 3)")]
        got, (_c, _w, _b, _e, metrics) = self.run_pages(plan, bonus, bonus_max=10, short=("u/a?p=1",))
        self.assertNotIn("u/a?p=2", got)   # «a» кончилась на 1-й странице — 2-ю не грузим
        self.assertNotIn("u/a?p=3", got)
        self.assertIn("u/b?p=3", got)      # время ушло на другой запрос
        self.assertEqual(metrics["exhausted"], 1)

    def test_09_bonus_stops_when_scan_time_runs_out(self):
        plan = [("u/a?p=1", "a (стр. 1)")]
        bonus = [(f"u/a?p={i}", f"a (стр. {i})") for i in range(2, 6)]
        with patch.object(fetcher, "out_of_time", lambda reserve=0: reserve >= avito.BONUS_RESERVE_SEC):
            got, (_c, _w, _b, _e, metrics) = self.run_pages(plan, bonus, bonus_max=10)
        self.assertEqual(got, ["u/a?p=1"])
        self.assertEqual(metrics["bonus_pages"], 0)

    def test_10_hunter_counts_bonus_pages(self):
        plan = [("u/a?p=1", "a (стр. 1)")]
        self.run_pages(plan, [("u/a?p=2", "a (стр. 2)")], bonus_max=5)
        self.assertEqual(hunter.stats_snapshot().get("plan_bonus"), 1)
        self.assertIn("plan_bonus", hunter.TRIGGER_LABELS)


class BugfixTest(Base):
    def test_11_pipeline_counts_red_trust(self):
        def fake_score(raw, f, commission_pct=7.0, cfg=None):
            raw["trust_level"] = "red" if raw["external_id"] == "r1" else "green"
            return 50, [], True

        items = [{"source": "avito", "external_id": i, "title": "Куртка Stone Island", "price": 5000,
                  "url": f"https://www.avito.ru/x_{i}", "category": "clothing", "images": []} for i in ("r1", "g1")]
        scheduler.pipeline_reset()
        with patch.object(scheduler, "score_against_filter", fake_score):
            stored = scheduler.store_items_for_filter(items, None)[0]
        self.assertEqual(stored, 2)
        rep = scheduler.pipeline_report(0)
        self.assertEqual(rep["trust_red"], 1)
        self.assertIn("resellers", rep)

    def test_12_no_duplicate_ids_in_html(self):
        html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        ids = Counter(re.findall(r'\bid="([^"]+)"', html))
        self.assertEqual([k for k, v in ids.items() if v > 1], [])
        self.assertNotIn("set-guest-mode", html)
        self.assertRegex(html, r"Auto-Avito 5\.\d")

    def test_13_scan_time_budget_consistent(self):
        self.assertLess(scanner.SOURCE_BUDGET_SEC, scanner.SOURCE_TIMEOUT_SEC)
        self.assertLess(scanner.SOURCE_TIMEOUT_SEC, scheduler.SCAN_TIMEOUT_SEC)
        self.assertLess(scheduler.SCAN_TIMEOUT_SEC, scheduler.STUCK_AFTER_SEC)
        self.assertGreater(scanner.SOURCE_BUDGET_SEC, avito.BONUS_RESERVE_SEC)


class RemovedTest(unittest.TestCase):
    def test_14_dead_code_removed(self):
        from app import main, matcher, meshok, photo_match, vision, youla

        gone = {
            guest_engine: ("guest_mode", "PageFetcher", "PageTask", "RetryQueue", "RETRY_QUEUE", "tasks_from_queue",
                           "pool_for"),
            avito: ("avito_page_fetcher", "browser_outcomes", "search_avito", "is_avito_url", "_xhr_scripts"),
            fetcher: ("guest_mode", "load_saved_cookies", "save_cookies_dict", "human_delay", "save_cookie_records"),
            db: ("deep_fetched_keys",),
            matcher: ("kw_find",),
            meshok: ("is_meshok_url",),
            youla: ("is_youla_url",),
            photo_match: ("analyze_bytes",),
            vision: ("white_stats", "phash_url", "batch_compute_hashes", "similarity"),
        }
        for mod, names in gone.items():
            for n in names:
                self.assertFalse(hasattr(mod, n), f"{mod.__name__}.{n}")
        paths = {getattr(r, "path", "") for r in main.app.routes}
        for p in ("/api/brand-aliases", "/api/vision-ai/status", "/api/sizes/normalize", "/api/photo-dupes/refresh",
                  "/api/recompute-assessments"):
            self.assertNotIn(p, paths)
        for p in ("/api/health", "/api/sources", "/api/scan/manual", "/api/settings"):
            self.assertIn(p, paths)
        self.assertRegex(main.app.version, r"^5\.\d+\.\d+$")


if __name__ == "__main__":
    unittest.main()
