"""
v5.10: ⏱ долгая охота (длительность в Настройках, слепая охота не теряет находки по таймауту), 💛 «Поддержать
разработчика» (карта ЮMoney), 🛡️ безопасность данных (маскировка секретов, вырезание токенов из журналов,
защита локального сервера от DNS rebinding и CSRF).
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import app as app_meta
from app import blind_hunt, config, hunt_time, privacy, scheduler, settings, telegram

ROOT = Path(__file__).resolve().parent.parent


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.patches = [patch.object(settings, "SETTINGS_PATH", d / "settings.json"), patch.object(config, "DATA_DIR", d)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()


# ---------------------------------------------------------------------------
# ⏱ Длительность охоты
# ---------------------------------------------------------------------------
class TestHuntDuration(Base):
    def test_setting_default_and_normalize(self):
        self.assertEqual(settings.load_settings()["hunt_duration"], "long")  # по умолчанию — дольше, чем раньше
        self.assertEqual(settings.save_settings({"hunt_duration": "max"})["hunt_duration"], "max")
        self.assertEqual(settings.save_settings({"hunt_duration": "забыл"})["hunt_duration"], "long")

    def test_normal_keeps_old_limits(self):
        cfg = {"hunt_duration": "normal"}
        self.assertEqual(hunt_time.source_budget(cfg), 150.0)
        self.assertEqual(hunt_time.source_timeout(cfg), 172.0)
        self.assertEqual(hunt_time.scan_timeout(cfg), 215.0)
        self.assertEqual(hunt_time.stuck_after(cfg), 270.0)
        self.assertEqual(hunt_time.deep_fetch_budget(cfg), 35.0)
        self.assertEqual(hunt_time.blind_ai_budget(cfg), 240.0)

    def test_longer_presets_grow_and_stay_consistent(self):
        prev = 0.0
        for key in hunt_time.KEYS:
            cfg = {"hunt_duration": key}
            self.assertLess(hunt_time.source_budget(cfg), hunt_time.source_timeout(cfg))
            self.assertLess(hunt_time.source_timeout(cfg), hunt_time.scan_timeout(cfg))
            self.assertLess(hunt_time.scan_timeout(cfg), hunt_time.stuck_after(cfg))
            self.assertGreater(hunt_time.blind_total(cfg), hunt_time.blind_ai_budget(cfg))
            self.assertGreater(hunt_time.blind_ai_budget(cfg), prev)
            prev = hunt_time.blind_ai_budget(cfg)
        self.assertEqual(hunt_time.blind_ai_budget({"hunt_duration": "long"}), 20 * 60)
        self.assertEqual(hunt_time.blind_ai_budget({"hunt_duration": "max"}), 120 * 60)
        self.assertEqual(hunt_time.scan_timeout({"hunt_duration": "long"}), 365.0)

    def test_per_lot_ceiling_covers_builtin_4b(self):
        cfg = {"vision_ai_provider": "builtin", "local_ai_backend": "cpu", "local_ai_model": "4b"}
        self.assertGreaterEqual(hunt_time.per_lot_ceiling(cfg), 3 * 540)

    def test_stuck_limit_is_per_run(self):
        """Слепая охота на 20+ мин больше не «зависшая» через 270 с (раньше параллельно стартовал второй скан)."""
        saved = dict(scheduler.STATE)
        try:
            tok = scheduler._begin_run(3000)
            scheduler.STATE["started_ts"] = time.time() - 600
            self.assertTrue(scheduler._check_stuck_running())
            scheduler.STATE["started_ts"] = time.time() - 3100
            self.assertFalse(scheduler._check_stuck_running())
            scheduler._end_run(tok)
            tok = scheduler._begin_run(scheduler.SNIPER_TIMEOUT_SEC + 60)
            self.assertEqual(scheduler.STATE["stuck_after"], scheduler.SNIPER_TIMEOUT_SEC + 60)
            scheduler._end_run(tok)
        finally:
            scheduler.STATE.clear()
            scheduler.STATE.update(saved)


class TestBlindJudgeBudget(unittest.TestCase):
    def items(self, n):
        return [{"title": f"Куртка {i}", "url": f"https://x/{i}", "images": ["a", "b"]} for i in range(n)]

    def test_stops_between_lots_and_keeps_finds(self):
        calls = []

        def slow_yes(item, cfg):
            calls.append(item["title"])
            time.sleep(0.15)
            return {"yes": True, "confidence": 90, "brand": "Rick Owens", "style": "архив"}

        with patch.object(blind_hunt, "ask", slow_yes), patch.object(blind_hunt, "web_check", lambda *a: None):
            found, stats = blind_hunt.judge(self.items(10), {}, None, time.time() + 0.4)
        self.assertTrue(stats.get("time_up"))
        self.assertGreaterEqual(len(found), 2)
        self.assertLess(len(calls), 10)
        self.assertEqual(stats["asked"], len(calls))
        self.assertEqual(stats["left"], 10 - len(calls))

    def test_sink_receives_finds_as_they_come(self):
        sink = {"found": [], "stats": {}}

        def ask(item, cfg):
            return {"yes": True, "confidence": 95, "brand": "Undercover", "style": ""}

        with patch.object(blind_hunt, "ask", ask), patch.object(blind_hunt, "web_check", lambda *a: None):
            found, stats = blind_hunt.judge(self.items(3), {}, None, None, sink)
        self.assertIs(found, sink["found"])
        self.assertEqual(len(sink["found"]), 3)
        self.assertIs(stats, sink["stats"])
        self.assertNotIn("time_up", stats)

    def test_run_blind_saves_finds_when_model_hangs(self):
        """Модель зависла на лоте → жёсткий таймаут → уже найденное сохраняется (раньше терялся весь прогон)."""
        items = self.items(4)

        def judge(cands, cfg, on_progress, deadline, sink):
            sink["found"].append(cands[0])
            sink["stats"].update(asked=1, yes=1, errors=0, last_error="")
            time.sleep(1.5)  # «зависли» на втором лоте
            return sink["found"], sink["stats"]

        stored = []

        def store(found, vf):
            stored.extend(found)
            return len(found), len(found), 0, 0, 0, {}, 0

        cfg = {**settings.load_settings(), "hunt_duration": "normal"}
        with patch("app.ollama_setup.blind_ready", lambda c: (True, "")), \
                patch("app.avito.scan_avito_pipeline", lambda **kw: {"items": items, "raw_found": 4}), \
                patch.object(blind_hunt, "candidates", lambda its, c, n: its), \
                patch.object(blind_hunt, "judge", judge), \
                patch.object(hunt_time, "blind_ai_budget", lambda c: 0.2), \
                patch.object(hunt_time, "per_lot_ceiling", lambda c: 0.3), \
                patch.object(scheduler, "store_items_for_filter", store), \
                patch.object(scheduler.db, "add_scan_log", lambda e: None):
            res = asyncio.run(scheduler.run_blind_hunt({**cfg, "blind_youla": False}))
        self.assertFalse(res.get("error"), res)
        self.assertEqual(res["stored"], 1)
        self.assertTrue(res["time_up"])
        self.assertEqual(len(stored), 1)
        self.assertTrue(any("Время ИИ вышло" in w for w in res["warnings"]))


# ---------------------------------------------------------------------------
# 💛 Поддержать разработчика
# ---------------------------------------------------------------------------
class TestSupport(unittest.TestCase):
    def test_card_meta_and_luhn(self):
        card = app_meta.SUPPORT_CARD
        self.assertEqual(card, "5599002150134445")
        self.assertEqual(app_meta.SUPPORT_BANK, "ЮMoney")
        total = 0
        for i, d in enumerate(int(c) for c in reversed(card)):
            if i % 2:
                d = d * 2 - 9 if d * 2 > 9 else d * 2
            total += d
        self.assertEqual(total % 10, 0)

    def test_about_and_ui(self):
        from app import main

        a = main.about()
        self.assertEqual(a["support"]["card"], "5599002150134445")
        self.assertEqual(a["support"]["card_display"], "5599 0021 5013 4445")
        self.assertEqual(a["support"]["bank"], "ЮMoney")
        html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Поддержать разработчика", html)
        self.assertIn("5599 0021 5013 4445", html)
        self.assertIn('id="nav-support"', html)
        self.assertIn("5599 0021 5013 4445", (ROOT / "README.md").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 🛡️ Безопасность данных
# ---------------------------------------------------------------------------
TOKEN = "123456789:AAHfakefakefakefakefakefakefake12345"


class TestSecrets(Base):
    def test_settings_api_masks_and_restores(self):
        from app import main

        out = main.post_settings({"tg_token": TOKEN, "vision_ai_key": "sk-proj-abcdefghijklmnop1234",
                                  "proxies": ["http://bob:secret@1.2.3.4:8080", "socks5://5.6.7.8:1080"]})
        got = main.get_settings()
        for d in (out, got):
            self.assertNotIn(TOKEN, json.dumps(d, ensure_ascii=False))
            self.assertNotIn("secret", json.dumps(d["proxies"]))
            self.assertNotIn("abcdefghijklmnop", json.dumps(d))
            self.assertTrue(d["tg_token"].startswith(privacy.MASK))
            self.assertTrue(d["tg_token_set"])
        # форма прислала маски обратно — секреты на месте
        main.post_settings({"tg_token": got["tg_token"], "vision_ai_key": got["vision_ai_key"], "proxies": got["proxies"]})
        s = settings.load_settings()
        self.assertEqual(s["tg_token"], TOKEN)
        self.assertEqual(s["vision_ai_key"], "sk-proj-abcdefghijklmnop1234")
        self.assertEqual(s["proxies"], ["http://bob:secret@1.2.3.4:8080", "socks5://5.6.7.8:1080"])
        # стёрли поле — секрет удалён; новый — сохраняется
        main.post_settings({"tg_token": "", "vision_ai_key": "sk-new-key-0000000000000"})
        s = settings.load_settings()
        self.assertEqual(s["tg_token"], "")
        self.assertEqual(s["vision_ai_key"], "sk-new-key-0000000000000")

    def test_telegram_test_uses_saved_token_behind_mask(self):
        from app import main

        settings.save_settings({"tg_token": TOKEN, "tg_chat_id": "42"})
        seen = {}

        def fake_send(cfg):
            seen.update(cfg)
            return {"ok": True}

        with patch.object(telegram, "send_test", fake_send):
            asyncio.run(main.telegram_test({"tg_token": privacy.mask_secret(TOKEN), "tg_chat_id": "42"}))
        self.assertEqual(seen["tg_token"], TOKEN)

    def test_telegram_network_error_hides_token(self):
        import requests

        def boom(url, **kw):
            raise requests.ConnectionError(f"HTTPSConnectionPool(host='api.telegram.org'): Max retries exceeded with url: "
                                           f"/bot{TOKEN}/sendMessage")

        with patch.object(telegram.requests, "post", boom), patch.object(telegram, "MIN_GAP_SEC", 0):
            res = telegram._call(TOKEN, "sendMessage", {})
        self.assertFalse(res["ok"])
        self.assertNotIn("AAHfake", res["description"])

    def test_redact_and_log_filter(self):
        txt = (f"url /bot{TOKEN}/x; proxy http://bob:secret@1.2.3.4:8080; sk-or-v1abcdefghijklmnop; "
               "Authorization: Bearer abcdefghijkl; https://a/b?api_key=zzz&q=1")
        r = privacy.redact(txt)
        for bad in ("AAHfake", "secret", "abcdefghijklmnop", "Bearer abcdefghijkl", "zzz"):
            self.assertNotIn(bad, r)
        self.assertIn("q=1", r)
        privacy.install_log_redaction()
        buf = io.StringIO()
        lg = logging.getLogger("test_v510")
        h = logging.StreamHandler(buf)
        lg.addHandler(h)
        lg.setLevel(logging.INFO)
        prev_disable = logging.root.manager.disable  # другие тесты могут глушить журнал целиком
        logging.disable(logging.NOTSET)
        try:
            lg.warning("ошибка %s", f"/bot{TOKEN}/sendPhoto")
        finally:
            logging.disable(prev_disable)
            lg.removeHandler(h)
        self.assertNotIn("AAHfake", buf.getvalue())
        self.assertIn("/bot***/sendPhoto", buf.getvalue())

    def test_scan_log_redacted(self):
        from app import db

        captured = []

        class FakeConn:
            def execute(self, sql, params=()):
                captured.extend(str(x) for x in params)

            def commit(self):
                pass

            def close(self):
                pass

        with patch.object(db, "_connect", lambda: FakeConn()):
            db.add_scan_log({"warning_text": "прокси http://bob:secret@1.2.3.4:8080 не ответил"})
        blob = " ".join(captured)
        self.assertIn("bob:***@", blob)
        self.assertNotIn("secret", blob)


class TestServerGuard(unittest.TestCase):
    def v(self, method, **h):
        return privacy.request_verdict(method, {k.replace("_", "-"): v for k, v in h.items()})

    def test_hosts(self):
        for ok in ("localhost:8000", "127.0.0.1:8000", "[::1]:8000", "192.168.1.5:8000", "10.0.0.2", "desktop-pc:8000",
                   "myhost.local:8000"):
            self.assertTrue(privacy.host_allowed(ok), ok)
        for bad in ("evil.com", "evil.com:8000", "127.0.0.1.nip.io:8000", "8.8.8.8:8000", "a.b.c"):
            self.assertFalse(privacy.host_allowed(bad), bad)
        with patch.dict("os.environ", {"AUTO_ALLOWED_HOSTS": ".e2b.app"}):
            self.assertTrue(privacy.host_allowed("8000-abc.e2b.app"))
            self.assertFalse(privacy.host_allowed("e2b.app.evil.com"))

    def test_rebinding_blocked_even_for_get(self):
        self.assertIn("DNS rebinding", self.v("GET", host="evil.com:8000"))
        self.assertEqual(self.v("GET", host="localhost:8000"), "")

    def test_csrf(self):
        base = {"host": "localhost:8000"}
        self.assertIn("CSRF", self.v("POST", **base, sec_fetch_site="cross-site", origin="https://evil.com"))
        self.assertIn("CSRF", self.v("DELETE", **base, origin="https://evil.com"))
        self.assertIn("CSRF", self.v("POST", **base, origin="null"))
        self.assertEqual(self.v("POST", **base, sec_fetch_site="same-origin", origin="http://localhost:8000"), "")
        self.assertEqual(self.v("POST", **base, origin="http://localhost:8000"), "")
        self.assertEqual(self.v("POST", **base), "")  # curl / скрипт на этом ПК
        self.assertEqual(self.v("GET", **base, sec_fetch_site="cross-site", origin="https://evil.com"), "")

    def test_middleware_end_to_end(self):
        sent = []

        async def inner(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
            await send({"type": "http.response.body", "body": b"ok"})

        async def send(msg):
            sent.append(msg)

        async def receive():
            return {"type": "http.request", "body": b""}

        mw = privacy.SecurityMiddleware(inner)
        scope = {"type": "http", "method": "POST", "headers": [(b"host", b"localhost:8000"), (b"origin", b"https://evil.com"),
                                                                (b"sec-fetch-site", b"cross-site")]}
        asyncio.run(mw(scope, receive, send))
        self.assertEqual(sent[0]["status"], 403)
        sent.clear()
        scope = {"type": "http", "method": "GET", "headers": [(b"host", b"localhost:8000")]}
        asyncio.run(mw(scope, receive, send))
        self.assertEqual(sent[0]["status"], 200)
        hdrs = dict(sent[0]["headers"])
        self.assertEqual(hdrs[b"referrer-policy"], b"no-referrer")
        self.assertEqual(hdrs[b"x-frame-options"], b"SAMEORIGIN")

    def test_middleware_installed(self):
        from app import main

        self.assertIn(privacy.SecurityMiddleware, [m.cls for m in main.app.user_middleware])


class TestRepoHygiene(unittest.TestCase):
    def test_no_secrets_in_repo_files(self):
        """В коде и документации нет токенов, ключей и личных почт (кроме публичных Telegram автора и карты)."""
        rx = re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{30,}|\bsk-[A-Za-z0-9]{24,}|ghp_[A-Za-z0-9]{30,}|[\w.+-]+@gmail\.com")
        for p in list((ROOT / "app").glob("*.py")) + [ROOT / "README.md", ROOT / "CHANGELOG.md",
                                                       ROOT / "frontend" / "index.html", ROOT / "frontend" / "app.js"]:
            self.assertIsNone(rx.search(p.read_text(encoding="utf-8")), p.name)

    def test_gitignore_keeps_user_data_out(self):
        gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for pat in ("data/", "settings.json", "avito_cookies.json", ".env", "*.log"):
            self.assertIn(pat, gi)


if __name__ == "__main__":
    unittest.main()
