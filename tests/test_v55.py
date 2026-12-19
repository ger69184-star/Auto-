"""
v5.5 📥 Скачивание модели для «👁 Слепой охоты» / ИИ-зрения через Ollama.
Поднимаем фейковый сервер Ollama (/api/version, /api/tags, /api/pull с потоком NDJSON) на localhost.
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from app import ollama_setup, scheduler, settings


class FakeOllama(BaseHTTPRequestHandler):
    models: list[str] = []
    pull_error: str = ""
    slow: float = 0.0
    pulls: list[dict] = []

    def log_message(self, *a):  # тишина в тестах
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
            return self._json({"version": "0.40.21"})
        if self.path == "/api/tags":
            return self._json({"models": [{"name": n, "size": 6_100_000_000} for n in type(self).models]})
        return self._json({"error": "nf"}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        req = json.loads(self.rfile.read(n) or b"{}")
        cls = type(self)
        cls.pulls.append(req)
        if self.path != "/api/pull":
            return self._json({"error": "nf"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()

        def emit(obj):
            self.wfile.write((json.dumps(obj) + "\n").encode())
            self.wfile.flush()

        try:
            emit({"status": "pulling manifest"})
            if cls.pull_error:
                emit({"error": cls.pull_error})
                return
            total = 1000
            for done in range(0, total + 1, 100):
                emit({"status": "pulling abc", "digest": "sha256:abc", "total": total, "completed": done})
                emit({"status": "pulling def", "digest": "sha256:def", "total": 10, "completed": min(10, done)})
                if cls.slow:
                    time.sleep(cls.slow)
            for st in ("verifying sha256 digest", "writing manifest", "success"):
                emit({"status": st})
            cls.models.append(req["model"])
        except (BrokenPipeError, ConnectionResetError):
            pass


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        FakeOllama.models, FakeOllama.pull_error, FakeOllama.slow, FakeOllama.pulls = [], "", 0.0, []
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        self.root = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.patches = [patch.object(settings, "SETTINGS_PATH", Path(self.tmp.name) / "settings.json"),
                        patch.object(ollama_setup, "find_exe", lambda: "")]
        for p in self.patches:
            p.start()
        settings.save_settings({"vision_ai_provider": "ollama", "vision_ai_base_url": self.root + "/v1",
                                "vision_ai_model": "qwen3-vl:8b", "vision_ai_enabled": False})

    def tearDown(self):
        ollama_setup._CANCEL.set()
        t = ollama_setup._THREAD[0]
        if t:
            t.join(5)
        ollama_setup._THREAD[0] = None
        ollama_setup.STATE.update(phase="idle", error="", message="")
        for p in reversed(self.patches):
            p.stop()
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def wait_job(self, timeout=10.0):
        t_end = time.time() + timeout
        while time.time() < t_end:
            t = ollama_setup._THREAD[0]
            if t is None or not t.is_alive():
                return dict(ollama_setup.STATE)
            time.sleep(0.05)
        self.fail("задача Ollama не завершилась")


class TestStatus(Base):
    def test_root_from_settings_strips_v1(self):
        self.assertEqual(ollama_setup.ollama_root(), self.root)
        self.assertEqual(ollama_setup.ollama_root({"vision_ai_provider": "proxyapi",
                                                   "vision_ai_base_url": "https://x/v1"}), ollama_setup.DEFAULT_ROOT)

    def test_status_running_no_model(self):
        st = ollama_setup.status()
        self.assertTrue(st["running"])
        self.assertTrue(st["installed"])
        self.assertEqual(st["version"], "0.40.21")
        self.assertFalse(st["ready"])
        self.assertEqual(st["recommended"], "auto-hunter")  # v5.6: свой ИИ рекомендуем всегда
        self.assertTrue(any(m["id"] == "qwen3-vl:8b" for m in st["catalog"]))

    def test_status_not_running(self):
        settings.save_settings({"vision_ai_base_url": "http://127.0.0.1:1"})
        st = ollama_setup.status()
        self.assertFalse(st["running"])
        self.assertFalse(st["installed"])
        self.assertFalse(st["ready"])

    def test_same_model_latest(self):
        self.assertTrue(ollama_setup.has_model(["llava:latest"], "llava"))
        self.assertTrue(ollama_setup.has_model(["Qwen3-VL:8b"], "qwen3-vl:8b"))
        self.assertFalse(ollama_setup.has_model(["qwen3-vl:4b"], "qwen3-vl:8b"))

    def test_valid_model(self):
        for ok in ("qwen3-vl:8b", "qwen2.5vl:7b", "library/llava:13b", "gemma3"):
            self.assertTrue(ollama_setup.valid_model(ok), ok)
        for bad in ("", "rm -rf /", "a b", "x:y:z", "../../etc"):
            self.assertFalse(ollama_setup.valid_model(bad), bad)

    def test_recommended_by_ram(self):
        # v5.6: свой «Авто-Охотник» (~1,9 ГБ) подходит любому ПК — рекомендуется всегда
        for ram in (4.0, 8.0, 32.0, None):
            self.assertEqual(ollama_setup.recommended_model(ram), "auto-hunter")


class TestPull(Base):
    def test_pull_success_applies_settings(self):
        res = ollama_setup.start_pull("qwen3-vl:8b")
        self.assertTrue(res["ok"])
        st = self.wait_job()
        self.assertEqual(st["phase"], "done", st)
        self.assertEqual(st["pct"], 100)
        self.assertTrue(st["applied"])
        self.assertEqual(FakeOllama.pulls[-1], {"model": "qwen3-vl:8b", "stream": True})
        cfg = settings.load_settings()
        self.assertTrue(cfg["vision_ai_enabled"])
        self.assertEqual(cfg["vision_ai_provider"], "ollama")
        self.assertEqual(cfg["vision_ai_model"], "qwen3-vl:8b")
        self.assertTrue(ollama_setup.status()["ready"])

    def test_pull_no_apply_keeps_cloud(self):
        settings.save_settings({"vision_ai_provider": "proxyapi", "vision_ai_base_url": "https://api.proxyapi.ru/openai/v1",
                                "vision_ai_model": "gpt-4.1-mini", "vision_ai_enabled": True})
        with patch.object(ollama_setup, "ollama_root", lambda cfg=None: self.root):
            self.assertTrue(ollama_setup.start_pull("qwen3-vl:4b", apply=False)["ok"])
            st = self.wait_job()
        self.assertEqual(st["phase"], "done", st)
        self.assertFalse(st["applied"])
        self.assertEqual(settings.load_settings()["vision_ai_provider"], "proxyapi")
        self.assertIn("qwen3-vl:4b", FakeOllama.models)

    def test_pull_error_unknown_model(self):
        FakeOllama.pull_error = "pull model manifest: file does not exist"
        ollama_setup.start_pull("nosuch-vl:1b")
        st = self.wait_job()
        self.assertEqual(st["phase"], "error")
        self.assertIn("нет в библиотеке", st["error"])
        self.assertFalse(settings.load_settings()["vision_ai_enabled"])

    def test_bad_name_rejected(self):
        res = ollama_setup.start_pull("rm -rf /")
        self.assertFalse(res["ok"])
        self.assertIsNone(ollama_setup._THREAD[0])

    def test_progress_and_cancel(self):
        FakeOllama.slow = 0.25
        self.assertTrue(ollama_setup.start_pull("qwen3-vl:8b")["ok"])
        t_end = time.time() + 5
        while time.time() < t_end and not ollama_setup.STATE.get("total"):
            time.sleep(0.05)
        self.assertEqual(ollama_setup.STATE["total"], 1010)  # сумма всех слоёв
        self.assertEqual(ollama_setup.STATE["phase"], "pulling")
        busy = ollama_setup.start_pull("qwen3-vl:8b")
        self.assertFalse(busy["ok"])
        self.assertIn("Уже идёт", busy["error"])
        self.assertTrue(ollama_setup.cancel()["ok"])
        st = self.wait_job()
        self.assertEqual(st["phase"], "cancelled")
        self.assertFalse(settings.load_settings()["vision_ai_enabled"])
        self.assertFalse(ollama_setup.cancel()["ok"])

    def test_not_installed_error(self):
        settings.save_settings({"vision_ai_base_url": "http://127.0.0.1:1"})
        ollama_setup.start_pull("qwen3-vl:8b")
        st = self.wait_job()
        self.assertEqual(st["phase"], "error")
        self.assertIn("не установлена", st["error"])

    def test_install_only_windows(self):
        with patch.object(ollama_setup.sys, "platform", "linux"):
            res = ollama_setup.start_install("qwen3-vl:8b")
        self.assertFalse(res["ok"])
        self.assertIn("ollama.com", res["error"])

    def test_install_skips_installer_when_present(self):
        """Windows-ветка: Ollama уже запущена → установщик не качаем, сразу модель."""
        with patch.object(ollama_setup.sys, "platform", "win32"), \
                patch.object(ollama_setup, "DEFAULT_ROOT", self.root), \
                patch.object(ollama_setup, "_download_installer", side_effect=AssertionError("не должен качать")):
            self.assertTrue(ollama_setup.start_install("qwen3-vl:8b")["ok"])
            st = self.wait_job()
        self.assertEqual(st["phase"], "done", st)


class TestBlindReady(Base):
    def test_blind_ready_states(self):
        cfg = settings.load_settings()
        ok, why = ollama_setup.blind_ready(cfg)
        self.assertFalse(ok)
        self.assertIn("Скачать встроенный ИИ", why)  # ИИ-зрение выключено (v5.8: первым предлагаем ИИ без Ollama)
        settings.save_settings({"vision_ai_enabled": True})
        ok, why = ollama_setup.blind_ready(settings.load_settings())
        self.assertFalse(ok)
        self.assertIn("ещё не скачана", why)
        FakeOllama.models = ["qwen3-vl:8b"]
        self.assertEqual(ollama_setup.blind_ready(settings.load_settings()), (True, ""))
        settings.save_settings({"vision_ai_base_url": "http://127.0.0.1:1"})
        ok, why = ollama_setup.blind_ready(settings.load_settings())
        self.assertFalse(ok)
        self.assertIn("Установить Ollama", why)
        with patch.object(ollama_setup, "find_exe", lambda: "C:/ollama.exe"):
            ok, why = ollama_setup.blind_ready(settings.load_settings())
        self.assertIn("Запустить Ollama", why)

    def test_cloud_provider_no_network_check(self):
        cfg = {"vision_ai_enabled": True, "vision_ai_provider": "proxyapi", "vision_ai_base_url": "https://x/v1",
               "vision_ai_model": "gpt-4.1-mini"}
        with patch.object(ollama_setup, "server_version", side_effect=AssertionError("сеть не нужна")):
            self.assertEqual(ollama_setup.blind_ready(cfg), (True, ""))

    def test_run_blind_hunt_skips_without_model(self):
        settings.save_settings({"vision_ai_enabled": True})
        res = asyncio.run(scheduler.run_blind_hunt(settings.load_settings()))
        self.assertTrue(res.get("skipped"))
        self.assertIn("qwen3-vl:8b ещё не скачана", res["message"])


class TestEndpoints(unittest.TestCase):
    def test_routes_registered(self):
        from app.main import app

        paths = {getattr(r, "path", "") for r in app.routes}
        for p in ("/api/vision-ai/ollama", "/api/vision-ai/ollama/pull", "/api/vision-ai/ollama/install",
                  "/api/vision-ai/ollama/start", "/api/vision-ai/ollama/use", "/api/vision-ai/ollama/cancel"):
            self.assertIn(p, paths)


if __name__ == "__main__":
    unittest.main()
