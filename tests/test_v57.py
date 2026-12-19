"""v5.7: режимы поиска v2 / v3 / v5, «О программе», лицензия MIT, аудит ИИ и безопасности."""
from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as app_meta
from app import ai_json, avito, blind_hunt, hunt_ai, hunter, scanner, search_modes, settings, vision_ai

ROOT = Path(__file__).resolve().parent.parent


class _TmpSettings(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self._p = patch.object(settings, "SETTINGS_PATH", Path(self._d.name) / "settings.json")
        self._p.start()

    def tearDown(self):
        self._p.stop()
        self._d.cleanup()


class TestSearchModes(_TmpSettings):
    def test_normalize(self):
        self.assertEqual(search_modes.normalize("v2"), "v2")
        self.assertEqual(search_modes.normalize("V3"), "v3")
        self.assertEqual(search_modes.normalize("5"), "v5")
        self.assertEqual(search_modes.normalize("v5.6"), "v5")
        self.assertEqual(search_modes.normalize("v4"), "v5")
        self.assertEqual(search_modes.normalize(None), "v5")
        self.assertEqual(search_modes.normalize("мусор"), "v5")

    def test_resolve_request_over_settings(self):
        self.assertEqual(search_modes.resolve("v2", {"search_mode": "v3"}), "v2")
        self.assertEqual(search_modes.resolve("", {"search_mode": "v3"}), "v3")
        self.assertEqual(search_modes.resolve(None, {}), "v5")

    def test_restrict_sources(self):
        self.assertEqual(search_modes.restrict_sources("v2", ["avito", "youla", "meshok"])[0], ["avito"])
        self.assertTrue(search_modes.restrict_sources("v2", ["avito", "youla"])[1])
        self.assertEqual(search_modes.restrict_sources("v2", ["avito"]), (["avito"], ""))
        self.assertEqual(search_modes.restrict_sources("v2", ["youla"])[0], ["avito"])  # без Avito v2 не ищет
        self.assertEqual(search_modes.restrict_sources("v3", ["avito", "youla", "meshok"]),
                         (["avito", "youla", "meshok"], ""))
        self.assertEqual(search_modes.restrict_sources("v5", ["meshok"]), (["meshok"], ""))

    def test_public_list(self):
        ids = [m["id"] for m in search_modes.public_list()]
        self.assertEqual(ids, ["v2", "v3", "v5"])
        self.assertTrue(all(m["desc"] and m["label"] for m in search_modes.public_list()))

    def test_setting_default_and_saved(self):
        self.assertEqual(settings.load_settings()["search_mode"], "v5")
        self.assertTrue(settings.load_settings()["blind_double_check"])
        settings.save_settings({"search_mode": "v2"})
        self.assertEqual(settings.load_settings()["search_mode"], "v2")
        settings.save_settings({"search_mode": "v9"})
        self.assertEqual(settings.load_settings()["search_mode"], "v5")
        settings.save_settings({"blind_double_check": False})
        s = settings.load_settings()
        self.assertFalse(s["blind_double_check"])
        self.assertEqual(s["search_mode"], "v5")  # частичное сохранение не сбрасывает остальное

    def test_scan_model_field(self):
        from app.models import ScanManual

        self.assertEqual(ScanManual().search_mode, "")
        self.assertEqual(ScanManual(search_mode="v3").search_mode, "v3")


class TestScannerModes(_TmpSettings):
    def _run(self, params, sources):
        seen: list[tuple[str, str]] = []

        def fake(src, p, mode, cb):
            seen.append((src, p.get("search_mode")))
            return scanner._empty_result(src)

        with patch.object(scanner, "_run_source", side_effect=fake):
            res = scanner.scan_marketplaces(params, sources)
        return res, seen

    def test_v2_avito_only(self):
        res, seen = self._run({"query": "Stone Island", "search_mode": "v2"}, ["avito", "youla", "meshok"])
        self.assertEqual(seen, [("avito", "v2")])
        self.assertEqual(res["search_mode"], "v2")
        self.assertTrue(res["search_mode_note"])
        self.assertEqual(res["warnings"], [])

    def test_v3_all_sources(self):
        res, seen = self._run({"query": "Stone Island", "search_mode": "v3"}, ["avito", "youla", "meshok"])
        self.assertEqual(sorted(s for s, _ in seen), ["avito", "meshok", "youla"])
        self.assertTrue(all(m == "v3" for _, m in seen))
        self.assertEqual(res["search_mode"], "v3")

    def test_mode_from_settings(self):
        settings.save_settings({"search_mode": "v2"})
        res, seen = self._run({"query": "Nike"}, ["avito", "youla"])
        self.assertEqual(seen, [("avito", "v2")])
        res, seen = self._run({"query": "Nike", "search_mode": "v5"}, ["avito", "youla"])
        self.assertEqual(len(seen), 2)


class TestAvitoPlanByMode(_TmpSettings):
    def _plan(self, search_mode, mode="normal"):
        cap: dict = {}

        def fake(queries, **kw):
            cap.update(kw, queries=queries)
            return []

        def fake_pages(urls_plan, engine_mode="auto", on_progress=None, bonus=None, bonus_max=0):
            cap["bonus_max"] = bonus_max
            return [], [], False, "chrome_tls", {}

        # загрузку выдачи подменяем — тест не ходит на Avito
        with patch.object(hunter, "build_plan", side_effect=fake), \
                patch.object(avito, "classic_avito_pages", side_effect=fake_pages):
            res = avito.scan_avito_pipeline("Stone Island", search_mode=search_mode, mode=mode)
        return res, cap

    def test_v2_v3_classic_plan(self):
        for sm in ("v2", "v3"):
            res, cap = self._plan(sm)
            self.assertEqual(res["search_mode"], sm)
            self.assertFalse(cap["cfg"]["hunter_enabled"])
            self.assertEqual(cap["cap"]("Stone Island", None), None)  # без умного потолка цены
            self.assertEqual(cap["cap"]("Stone Island", 5000), 5000)

    def test_v3_cyrillic(self):
        _res, cap = self._plan("v3")
        self.assertGreaterEqual(len(cap["queries"]), 2)  # «Stone Island» + «стон айленд»
        _res, cap = self._plan("v2")
        self.assertEqual(cap["queries"], ["Stone Island"])

    def test_v5_smart_hunter(self):
        res, cap = self._plan("v5")
        self.assertEqual(res["search_mode"], "v5")
        self.assertTrue(cap["cfg"].get("hunter_enabled", True))
        self.assertIs(cap["cap"], avito.smart_price_cap)

    def test_sniper_ignores_mode(self):
        res, cap = self._plan("v2", mode="sniper")
        self.assertEqual(res["search_mode"], "v5")

    def test_v2_no_bonus(self):
        # v2/v3 без ⛏ дожима (bonus_max = 0), v5 — с дожимом
        self.assertEqual(self._plan("v2")[1]["bonus_max"], 0)
        self.assertEqual(self._plan("v3")[1]["bonus_max"], 0)
        settings.save_settings({"extra_pages": 6})
        self.assertGreater(self._plan("v5")[1]["bonus_max"], 0)
        rows = hunter.build_plan(["Stone Island"], pages=2, build=lambda q, pg, a, b, fresh=False: f"{q}|{pg}",
                                 cap=lambda q, m: m, cfg={"hunter_enabled": False})
        self.assertEqual(rows, [("Stone Island|1", "Stone Island (стр. 1)"), ("Stone Island|2", "Stone Island (стр. 2)")])


class TestAiJson(unittest.TestCase):
    def test_extract_variants(self):
        self.assertEqual(ai_json.extract_json('```json\n{"a": 1,}\n```'), {"a": 1})
        self.assertEqual(ai_json.extract_json("<think>хм {x}</think> Ответ: {'answer': 'ДА'}"), {"answer": "ДА"})
        self.assertEqual(ai_json.extract_json('{"answer": "ДА", "x": True, "y": None}')["x"], True)
        self.assertEqual(ai_json.extract_json("«{»answer»: »НЕТ»}"), {"answer": "НЕТ"})  # «ёлочки» вместо кавычек
        self.assertIsNone(ai_json.extract_json("{{{{ ]]] :: }"))  # совсем не JSON — без падения
        self.assertIsNone(ai_json.extract_json("не могу ответить"))
        self.assertIsNone(ai_json.extract_json(None))

    def test_two_objects_not_glued(self):
        # жадный «{.*}» склеивал пример из подсказки и ответ — объект терялся целиком
        t = 'Пример: {"answer": "ДА или НЕТ"}. Мой ответ: {"answer": "НЕТ", "brand": ""}'
        self.assertEqual(ai_json.extract_json(t)["answer"], "ДА или НЕТ")
        self.assertEqual(ai_json.extract_json('{"x": 1} {"verdict": "мимо"}', want=("verdict",))["verdict"], "мимо")

    def test_truncated(self):
        self.assertEqual(ai_json.extract_json('{"answer": "ДА", "confidence": 80')["confidence"], 80)
        self.assertEqual(ai_json.extract_json('{"answer": "ДА", "style": "авангард')["answer"], "ДА")

    def test_confidence(self):
        cases = {82: 82, "82%": 82, 0.82: 82, "0,7": 70, "8/10": 80, "высокая": 80, "Средняя": 55,
                 "low": 25, "": 0, None: 0, 150: 100, -5: 0, "очень высокая": 90}
        for v, want in cases.items():
            self.assertEqual(ai_json.confidence(v), want, v)
        self.assertEqual(ai_json.confidence("", default=70), 70)

    def test_to_bool(self):
        self.assertIs(ai_json.to_bool("false"), False)
        self.assertIs(ai_json.to_bool("Да"), True)
        self.assertIs(ai_json.to_bool(True), True)
        self.assertIsNone(ai_json.to_bool("может быть"))

    def test_rub(self):
        cases = {15000: 15000, "15 000 ₽": 15000, "~15000 руб": 15000, "15k": 15000, "15 тыс": 15000,
                 "12–18 тыс": 15000, "15.000": 15000, "7 990": 7990, "0": 0, "нет данных": 0, None: 0, True: 0,
                 "1 200 000": 1200000}
        for v, want in cases.items():
            self.assertEqual(ai_json.rub(v), want, v)


class TestVisionAiAudit(unittest.TestCase):
    def test_brand_visible_string_false(self):
        r = vision_ai.normalize_result({"verdict": "original", "brand_visible": "false", "confidence": "высокая"})
        self.assertFalse(r["brand_visible"])
        self.assertEqual(r["confidence"], 80)
        self.assertTrue(vision_ai.normalize_result({"brand_visible": "да"})["brand_visible"])
        self.assertEqual(vision_ai.normalize_result({"confidence": "7/10"})["confidence"], 70)

    def test_photo_plan_bad_vision(self):
        imgs = ["https://x/1.jpg", "https://x/2.jpg"]
        for vis in ("строка", ["список"], {"local": "x"}, {"local": {"per_photo": "x", "hashes": 5}},
                    {"local": {"per_photo": ["x", None]}}):
            plan = vision_ai.photo_plan({"images": imgs, "vision": vis}, 3)
            self.assertEqual(sorted(u for u, _ in plan), imgs)


class TestHuntAiAudit(unittest.TestCase):
    def test_parse_look_robust(self):
        r = hunt_ai.parse_look('<think>…</think>```json\n{"answer": "ДА", "brand": "Rick Owens", "confidence": "высокая",}\n```')
        self.assertTrue(r["yes"])
        self.assertEqual(r["brand"], "Rick Owens")
        self.assertEqual(r["confidence"], 80)
        self.assertFalse(hunt_ai.parse_look('{"answer": "Данных мало"}')["yes"])
        self.assertTrue(hunt_ai.parse_look('{"answer": true, "brand": "Margiela"}')["yes"])

    def test_parse_decision_prices(self):
        d = hunt_ai.parse_decision('{"verdict": "брать", "retail_rub": "45 000 ₽", "resale_rub": "~18k"}')
        self.assertEqual((d["verdict"], d["retail"], d["resale"]), ("брать", 45000, 18000))

    def _rs(self, resale_n=0):
        web = {"retail": 0, "resale": 0, "retail_n": 0, "resale_n": 0, "sources": []}
        return {"web": web, "comps": {"n": 0}, "brand": "Rick Owens", "info": "", "what": ""}

    def test_decide_unverified_take(self):
        item = {"title": "Кофта", "price": 3000, "source": "avito"}
        ans = '{"verdict": "брать", "retail_rub": 40000, "resale_rub": 90000, "summary": "огонь"}'
        with patch.object(vision_ai, "configured", return_value=True), \
                patch.object(vision_ai, "call_model", return_value=ans), \
                patch.object(hunt_ai, "fallback_prices", return_value=(0, 0, "нет данных")):
            d = hunt_ai.decide(item, self._rs(), {"commission_pct": 10})
        self.assertEqual(d["verdict"], "смотреть")  # «брать» без цен из интернета/базы — не сделка
        self.assertTrue(d.get("unverified"))
        self.assertEqual(d["resale"], 24000)  # б/у дороже розницы ×1.5 — поправлено до 60 % розницы


class TestBlindHuntAudit(unittest.TestCase):
    def setUp(self):
        blind_hunt._CACHE.clear()

    def test_parse_answer(self):
        r = blind_hunt.parse_answer('```json\n{"answer": "ДА", "brand": "Yohji Yamamoto", "confidence": "высокая",}\n```')
        self.assertTrue(r["yes"] and r["parsed"])
        self.assertEqual(r["confidence"], 80)
        r = blind_hunt.parse_answer('{"answer": "ДА", "brand": "Zara", "confidence": 90}')
        self.assertFalse(r["yes"])
        self.assertTrue(r["mass_market"])
        self.assertFalse(blind_hunt.parse_answer("думаю…")["parsed"])
        self.assertTrue(blind_hunt.parse_answer("НЕТ")["parsed"])
        self.assertTrue(blind_hunt.parse_answer('{"answer": true, "brand": "Rick Owens"}')["yes"])
        self.assertFalse(blind_hunt.is_mass_market("Maison Margiela"))
        self.assertTrue(blind_hunt.is_mass_market("H&M"))

    def _item(self, n=3):
        return {"source": "avito", "external_id": "1", "title": "Кофта", "price": 2000,
                "images": [f"https://x/{i}.jpg" for i in range(n)]}

    def _ask(self, answers, cfg=None):
        calls = []

        def fake_call(b64, prompt, cfg, timeout=90):
            calls.append((list(b64), prompt))
            return answers[len(calls) - 1]

        with patch.object(vision_ai, "_download", side_effect=lambda urls: [(i, f"b{i}") for i, _ in enumerate(urls)]), \
                patch.object(vision_ai, "call_model", side_effect=fake_call), \
                patch.object(hunt_ai, "prompt_knowledge", return_value=""):
            res = blind_hunt.ask(self._item(), cfg or {"blind_photos": 3})
        return res, calls

    def test_repair_retry(self):
        res, calls = self._ask(["Сложно сказать, вещь интересная", '{"answer": "НЕТ", "brand": ""}'])
        self.assertEqual(len(calls), 2)
        self.assertIn("не удалось разобрать", calls[1][1])
        self.assertFalse(res["yes"])
        self.assertTrue(res["repaired"])

    def test_double_check_rejects(self):
        res, calls = self._ask(['{"answer": "ДА", "brand": "Rick Owens", "confidence": 60}', '{"answer": "НЕТ"}'])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][0], list(reversed(calls[0][0])))  # другой порядок фото
        self.assertFalse(res["yes"])
        self.assertEqual(res["second_opinion"], "НЕТ")

    def test_double_check_confirms_and_skip(self):
        res, calls = self._ask(['{"answer": "ДА", "brand": "Rick Owens", "confidence": 70}',
                                '{"answer": "ДА", "confidence": 65}'])
        self.assertTrue(res["yes"])
        self.assertEqual(res["confidence"], 65)
        blind_hunt._CACHE.clear()
        res, calls = self._ask(['{"answer": "ДА", "brand": "Rick Owens", "confidence": 90}'])
        self.assertEqual(len(calls), 1)  # уверенный ответ не перепроверяем
        blind_hunt._CACHE.clear()
        res, calls = self._ask(['{"answer": "ДА", "confidence": 60}'], {"blind_double_check": False})
        self.assertEqual(len(calls), 1)

    def test_judge_stops_on_errors_in_row(self):
        items = [dict(self._item(), external_id=str(i)) for i in range(8)]
        seq = iter([{"yes": True, "confidence": 90, "brand": "", "style": ""}] + [{"error": "down"}] * 10)
        with patch.object(blind_hunt, "ask", side_effect=lambda it, cfg: next(seq)), \
                patch.object(blind_hunt, "web_check", return_value=None):
            found, st = blind_hunt.judge(items, {})
        self.assertEqual(len(found), 1)
        self.assertEqual(st["asked"], 4)  # 1 «ДА» + 3 ошибки подряд → стоп (раньше шли все 8)
        self.assertTrue(st["stopped"])


class TestSecurity(unittest.TestCase):
    def test_public_url(self):
        from app.main import _public_http_url

        for u in ("https://i.avito.st/x.jpg", "http://example.com/a.png", "https://8.8.8.8/x.jpg"):
            self.assertTrue(_public_http_url(u), u)
        for u in ("http://localhost:8000/api/settings", "http://127.0.0.1/x", "http://192.168.1.1/a.jpg",
                  "http://10.0.0.5/x", "http://[::1]/x", "file:///etc/passwd", "ftp://example.com/x",
                  "http://router.local/x", "http://169.254.169.254/latest", "javascript:alert(1)", "http://intranet/x"):
            self.assertFalse(_public_http_url(u), u)

    def test_cors_not_wildcard(self):
        src = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertNotIn('allow_origins=["*"]', src)
        rx = re.search(r'allow_origin_regex=r"([^"]+)"', src).group(1)
        self.assertTrue(re.match(rx, "http://localhost:8000"))
        self.assertTrue(re.match(rx, "http://127.0.0.1:8010"))
        self.assertFalse(re.match(rx, "https://evil.example"))
        self.assertFalse(re.match(rx, "http://localhost.evil.com"))

    def test_run_host_default_local(self):
        src = (ROOT / "run.py").read_text(encoding="utf-8")
        self.assertIn('os.getenv("HOST") or "127.0.0.1"', src)
        self.assertNotIn('host="0.0.0.0"', src)

    def test_frontend_safe_url(self):
        js = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function safeUrl(", js)
        self.assertNotRegex(js, r'href="\$\{esc\((?:s|x|l)\.(?:url|seller_url)\)\}"')


class TestAboutAndLicense(unittest.TestCase):
    def test_license_mit(self):
        lic = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertTrue(lic.startswith("MIT License"))
        self.assertIn("ger69184-star", lic)
        self.assertIn('THE SOFTWARE IS PROVIDED "AS IS"', lic)

    def test_meta(self):
        self.assertEqual(app_meta.REPO_URL, "https://github.com/ger69184-star/Auto-")
        self.assertEqual(app_meta.REPO_BRANCH, "main")
        self.assertEqual(app_meta.TELEGRAM, "@Negroid333larp")
        self.assertEqual(app_meta.LICENSE_NAME, "MIT")

    def test_about_endpoint(self):
        from app import main

        with tempfile.TemporaryDirectory() as d, patch.object(settings, "SETTINGS_PATH", Path(d) / "s.json"):
            a = main.about()
            m = main.search_modes_list()
        self.assertEqual(a["version"], app_meta.__version__)
        self.assertEqual(a["repo_branch_url"], "https://github.com/ger69184-star/Auto-/tree/main")
        self.assertEqual(a["telegram_url"], "https://t.me/Negroid333larp")
        self.assertEqual([x["id"] for x in a["search_modes"]], ["v2", "v3", "v5"])
        self.assertEqual(m["current"], "v5")
        json.dumps(a, ensure_ascii=False)

    def test_about_tab_and_links(self):
        page = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-tab="about"', page)
        self.assertIn('id="tab-about"', page)
        self.assertIn("@Negroid333larp", page)
        self.assertIn("https://github.com/ger69184-star/Auto-/tree/main", page)
        self.assertIn('name="search-mode"', page)
        self.assertIn('id="set-search-mode"', page)

    def test_download_branch_everywhere(self):
        # v5.8: скачивание и обновления — рабочая ветка; ссылка «Официальный репозиторий» осталась на main
        self.assertIn(b'set "BRANCH=arena/937230a2-auto"\r\n', (ROOT / "update.bat").read_bytes())
        self.assertIn(b"'LICENSE'", (ROOT / "update.bat").read_bytes())
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("archive/refs/heads/arena/937230a2-auto.zip", readme)
        self.assertIn("git clone -b arena/937230a2-auto ", readme)
        self.assertNotIn("archive/refs/heads/main.zip", readme)
        self.assertNotIn("git clone -b main ", readme)
        self.assertIn("https://github.com/ger69184-star/Auto-/tree/main", readme)
        self.assertIn("[MIT](LICENSE)", readme)

    def test_scan_log_tag(self):
        from app import scheduler

        self.assertEqual(scheduler._mode_tag({"search_mode": "v2"}), "[v2] ")
        self.assertEqual(scheduler._mode_tag({"search_mode": "v5"}), "")
        self.assertEqual(scheduler._mode_tag({}), "")


if __name__ == "__main__":
    unittest.main()

