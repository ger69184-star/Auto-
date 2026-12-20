"""
v5.8: 🧠 встроенный ИИ без Ollama (llama.cpp + Qwen3-VL-2B в data\\ai), скачивание/обновления из рабочей ветки,
глубокий аудит ИИ (brand_match «нет», «оригинал другого бренда», вторая проверка слепой охоты, прозрачные PNG, SSRF).

Настоящие файлы (~1,6 ГБ) в тестах не качаются: локальный HTTP-сервер отдаёт маленькие «модели» и архив с
поддельным llama-server (Python-скрипт с тем же API: /health, /v1/models, /v1/chat/completions).
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import socket
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import app as app_meta
from app import blind_hunt, config, hunt_ai, local_ai, ollama_setup, replica_ai, settings, vision_ai

ROOT = Path(__file__).resolve().parent.parent

FAKE_SERVER = r'''#!{python}
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

args = sys.argv[1:]
def arg(name, default=""):
    return args[args.index(name) + 1] if name in args else default

if "{mode}" == "fail":
    print("llama_model_load: error: failed to load model - not enough memory", flush=True)
    sys.exit(3)
port = int(arg("--port", "0"))
alias = arg("--alias", "x")
with open("args.json", "w") as fh:
    json.dump(args, fh)

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        if self.path == "/health":
            self._send(200, {{"status": "ok"}})
        elif self.path == "/v1/models":
            self._send(200, {{"data": [{{"id": alias}}]}})
        else:
            self._send(404, {{}})
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        req = json.loads(self.rfile.read(n) or b"{{}}")
        content = json.dumps({{"verdict": "original", "confidence": 77, "echo": req}})
        self._send(200, {{"choices": [{{"message": {{"content": content}}}}]}})

ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
'''


def fake_server_script(mode: str = "ok") -> bytes:
    return FAKE_SERVER.format(python=sys.executable, mode=mode).encode()


def make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


class FileServer:
    """Локальный HTTP-сервер с поддержкой Range: path → bytes; счётчик запросов и заголовки Range."""

    def __init__(self, files: dict[str, bytes]):
        self.files = files
        self.ranges: list[str] = []
        self.hits: list[str] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.hits.append(self.path)
                data = outer.files.get(self.path)
                if data is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                rng = self.headers.get("Range")
                start = 0
                if rng:
                    outer.ranges.append(rng)
                    start = int(rng.split("=")[1].split("-")[0])
                    if start >= len(data):
                        self.send_response(416)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                else:
                    self.send_response(200)
                body = data[start:]
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.patches = [patch.object(settings, "SETTINGS_PATH", d / "settings.json"),
                        patch.object(config, "DATA_DIR", d)]
        for p in self.patches:
            p.start()
        local_ai._SERVER.update(proc=None, port=0, pid=0, variant="", log=None)
        local_ai.STATE.update(phase="idle", error="", message="")

    def tearDown(self):
        local_ai.stop_server()
        t = local_ai._THREAD[0]
        if t is not None:
            local_ai._CANCEL.set()
            t.join(10)
        local_ai._THREAD[0] = None
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def wait_job(self, timeout: float = 30.0) -> dict:
        t_end = time.time() + timeout
        while time.time() < t_end:
            if not local_ai.busy():
                break
            time.sleep(0.05)
        return dict(local_ai.STATE)


# ---------------------------------------------------------------------------
# Платформа и настройки
# ---------------------------------------------------------------------------
class TestPlatformAndSettings(Base):
    def test_variants(self):
        rv = local_ai.runtime_variant
        self.assertEqual(rv("cpu", "win32", "x64"), "win-cpu-x64.zip")
        self.assertEqual(rv("gpu", "win32", "x64"), "win-vulkan-x64.zip")
        self.assertEqual(rv("gpu", "win32", "arm64"), "win-cpu-arm64.zip")
        self.assertEqual(rv("cpu", "linux", "x64"), "ubuntu-x64.tar.gz")
        self.assertEqual(rv("cpu", "linux", "arm64"), "ubuntu-arm64.tar.gz")
        self.assertEqual(rv("cpu", "darwin", "arm64"), "macos-arm64.tar.gz")
        self.assertEqual(rv("cpu", "darwin", "x64"), "")
        self.assertTrue(local_ai.gpu_option_available("win32", "x64"))
        self.assertFalse(local_ai.gpu_option_available("linux", "x64"))
        for v in ("win-cpu-x64.zip", "win-vulkan-x64.zip", "ubuntu-x64.tar.gz", "macos-arm64.tar.gz"):
            size, sha = local_ai.RUNTIME_ASSETS[v]
            self.assertGreater(size, 10_000_000)
            self.assertEqual(len(sha), 64)
        self.assertTrue(local_ai.runtime_urls("win-cpu-x64.zip")[0].endswith(
            f"/releases/download/{local_ai.RUNTIME_TAG}/llama-{local_ai.RUNTIME_TAG}-bin-win-cpu-x64.zip"))

    def test_model_files_pinned(self):
        self.assertEqual({f["role"] for f in local_ai.MODEL_FILES}, {"model", "mmproj"})
        for f in local_ai.MODEL_FILES:
            self.assertEqual(len(f["sha256"]), 64)
        total = sum(f["size"] for f in local_ai.MODEL_FILES)
        self.assertTrue(1.4e9 < total < 1.7e9, total)  # «~1,6 ГБ» в интерфейсе

    def test_settings_defaults_and_normalize(self):
        s = settings.load_settings()
        self.assertEqual(s["vision_ai_provider"], "builtin")  # v5.8: по умолчанию ИИ без Ollama
        self.assertEqual(s["vision_ai_model"], "auto-hunter")
        self.assertEqual(s["local_ai_backend"], "cpu")
        s = settings.save_settings({"vision_ai_provider": "builtin", "vision_ai_base_url": "http://evil:1",
                                    "vision_ai_model": "other", "local_ai_backend": "GPU"})
        self.assertEqual(s["vision_ai_base_url"], settings.VISION_PRESETS["builtin"]["base_url"])
        self.assertEqual(s["vision_ai_model"], "auto-hunter")
        self.assertEqual(settings.load_settings()["local_ai_backend"], "gpu")
        self.assertEqual(settings.save_settings({"local_ai_backend": "tpu"})["local_ai_backend"], "cpu")
        # Ollama и облако — по-прежнему работают как раньше
        s = settings.save_settings({"vision_ai_provider": "ollama", "vision_ai_base_url": "http://localhost:11434",
                                    "vision_ai_model": "qwen3-vl:8b"})
        self.assertEqual((s["vision_ai_provider"], s["vision_ai_model"]), ("ollama", "qwen3-vl:8b"))

    def test_configured_and_blind_ready_builtin(self):
        cfg = {"vision_ai_enabled": True, "vision_ai_provider": "builtin"}
        self.assertFalse(vision_ai.configured(cfg))  # не скачан
        ok, why = ollama_setup.blind_ready(cfg)
        self.assertFalse(ok)
        self.assertIn("Скачать встроенный ИИ", why)
        self.assertNotIn("Установить Ollama", why)
        ok, why = local_ai.ready_check(cfg)
        self.assertFalse(ok)
        self.assertIn("без Ollama", why)

    def test_prompt_knowledge_builtin(self):
        self.assertEqual(hunt_ai.prompt_knowledge({"vision_ai_provider": "builtin", "vision_ai_model": "auto-hunter"}),
                         "")
        self.assertIn("ЦЕННЫЕ БРЕНДЫ", hunt_ai.prompt_knowledge({"vision_ai_provider": "proxyapi",
                                                                 "vision_ai_model": "gpt-4.1-mini"}))

    def test_status_not_installed(self):
        st = local_ai.status()
        self.assertFalse(st["installed"])
        self.assertFalse(st["running"])
        self.assertFalse(st["ready"])
        self.assertGreater(st["download_left"], 1_400_000_000)
        self.assertEqual(st["job"]["phase"], "idle")
        json.dumps(st)


# ---------------------------------------------------------------------------
# Скачивание и распаковка
# ---------------------------------------------------------------------------
class TestDownload(Base):
    def setUp(self):
        super().setUp()
        self.data = os.urandom(300_000)
        self.sha = hashlib.sha256(self.data).hexdigest()
        self.srv = FileServer({"/f.bin": self.data})

    def tearDown(self):
        self.srv.close()
        super().tearDown()

    def test_download_verify_and_mirror(self):
        dest = Path(self.tmp.name) / "ai" / "f.bin"
        prog = local_ai._Progress(len(self.data))
        local_ai.download_file([self.srv.url + "/missing", self.srv.url + "/f.bin"], dest, len(self.data), self.sha,
                               prog, "файл")
        self.assertEqual(dest.read_bytes(), self.data)
        self.assertFalse(dest.with_name("f.bin.part").exists())
        self.assertEqual(prog.done, len(self.data))
        self.assertEqual(local_ai.STATE["pct"], 100)
        # уже скачан — повторно не качает
        n = len(self.srv.hits)
        local_ai.download_file([self.srv.url + "/f.bin"], dest, len(self.data), self.sha, local_ai._Progress(1), "файл")
        self.assertEqual(len(self.srv.hits), n)

    def test_resume_with_range(self):
        dest = Path(self.tmp.name) / "ai" / "f.bin"
        dest.parent.mkdir(parents=True)
        dest.with_name("f.bin.part").write_bytes(self.data[:120_000])
        prog = local_ai._Progress(len(self.data))
        local_ai.download_file([self.srv.url + "/f.bin"], dest, len(self.data), self.sha, prog, "файл")
        self.assertEqual(self.srv.ranges, ["bytes=120000-"])
        self.assertEqual(dest.read_bytes(), self.data)
        self.assertEqual(prog.done, len(self.data))

    def test_bad_checksum_removed(self):
        dest = Path(self.tmp.name) / "ai" / "f.bin"
        with self.assertRaises(RuntimeError) as cm:
            local_ai.download_file([self.srv.url + "/f.bin"], dest, len(self.data), "0" * 64,
                                   local_ai._Progress(len(self.data)), "модель")
        self.assertIn("контрольная сумма", str(cm.exception))
        self.assertFalse(dest.exists())
        self.assertFalse(dest.with_name("f.bin.part").exists())

    def test_cancel(self):
        dest = Path(self.tmp.name) / "ai" / "f.bin"
        local_ai._CANCEL.set()
        try:
            with self.assertRaises(local_ai.Cancelled):
                local_ai.download_file([self.srv.url + "/f.bin"], dest, len(self.data), self.sha,
                                       local_ai._Progress(len(self.data)), "файл")
        finally:
            local_ai._CANCEL.clear()

    def test_extract_zip_safe(self):
        arc = Path(self.tmp.name) / "rt.zip"
        exe = local_ai._exe_name()
        arc.write_bytes(make_zip({f"build/bin/{exe}": b"x", "build/bin/ggml.dll": b"y", "../evil.txt": b"z"}))
        path = local_ai.extract_runtime(arc, "win-cpu-x64.zip")
        self.assertTrue(path.endswith(exe))
        self.assertTrue(Path(path).with_name("ggml.dll").is_file())
        self.assertFalse((Path(self.tmp.name) / "ai" / "evil.txt").exists())
        self.assertFalse((Path(self.tmp.name) / "evil.txt").exists())
        self.assertEqual(local_ai.find_server_exe("win-cpu-x64.zip"), path)

    def test_extract_tar_with_symlink(self):
        arc = Path(self.tmp.name) / "rt.tar.gz"
        exe = local_ai._exe_name()
        with tarfile.open(arc, "w:gz") as tf:
            for name, data, mode in ((f"build/bin/{exe}", b"#!/bin/sh\n", 0o755), ("build/bin/libggml.so.0", b"so", 0o644)):
                ti = tarfile.TarInfo(name)
                ti.size, ti.mode = len(data), mode
                tf.addfile(ti, io.BytesIO(data))
            ln = tarfile.TarInfo("build/bin/libggml.so")
            ln.type, ln.linkname = tarfile.SYMTYPE, "libggml.so.0"
            tf.addfile(ln)
            bad = tarfile.TarInfo("build/bin/escape")
            bad.type, bad.linkname = tarfile.SYMTYPE, "../../../../etc/passwd"
            tf.addfile(bad)
        path = Path(local_ai.extract_runtime(arc, "ubuntu-x64.tar.gz"))
        self.assertTrue(path.is_file())
        if sys.platform != "win32":
            self.assertTrue(os.access(path, os.X_OK))
            self.assertTrue((path.parent / "libggml.so").is_symlink())
            self.assertFalse((path.parent / "escape").exists())


# ---------------------------------------------------------------------------
# Полный путь: скачать → запустить → спросить модель → подхватить после перезапуска → остановить
# ---------------------------------------------------------------------------
@unittest.skipIf(sys.platform == "win32", "поддельный llama-server — Python-скрипт с shebang")
class TestInstallAndRun(Base):
    def setUp(self):
        super().setUp()
        self.variant = local_ai.runtime_variant("cpu")
        if not self.variant:
            self.skipTest("нет сборки для этой платформы")
        exe = local_ai._exe_name()
        self.archive = make_zip({f"llama-bin/{exe}": fake_server_script()})
        self.model = os.urandom(50_000)
        self.mmproj = os.urandom(20_000)
        self.srv = FileServer({
            "/rt.zip": self.archive,
            f"/{local_ai.MODEL_REPO}/resolve/main/m.gguf": self.model,
            f"/{local_ai.MODEL_REPO}/resolve/main/mm.gguf": self.mmproj,
        })
        files = ({"name": "m.gguf", "role": "model", "size": len(self.model),
                  "sha256": hashlib.sha256(self.model).hexdigest()},
                 {"name": "mm.gguf", "role": "mmproj", "size": len(self.mmproj),
                  "sha256": hashlib.sha256(self.mmproj).hexdigest()})
        self.more = [
            patch.object(local_ai, "MODEL_FILES", files),
            patch.object(local_ai, "HF_HOSTS", ("http://127.0.0.1:9/dead", self.srv.url)),
            patch.object(local_ai, "RUNTIME_ASSETS", {self.variant: (len(self.archive),
                                                                     hashlib.sha256(self.archive).hexdigest())}),
            patch.object(local_ai, "runtime_urls", lambda variant, tag=local_ai.RUNTIME_TAG: [self.srv.url + "/rt.zip"]),
            patch.object(local_ai, "system_server_exe", lambda: ""),
        ]
        for p in self.more:
            p.start()

    def tearDown(self):
        local_ai.stop_server()
        for p in reversed(self.more):
            p.stop()
        self.srv.close()
        super().tearDown()

    def test_full_flow(self):
        settings.save_settings({"vision_ai_provider": "proxyapi", "vision_ai_enabled": False})
        res = local_ai.start_install(apply=True)
        self.assertTrue(res["ok"], res)
        self.assertFalse(local_ai.start_install()["ok"] and local_ai.busy())  # вторая задача не стартует
        st = self.wait_job()
        self.assertEqual(st["phase"], "done", st)
        self.assertTrue(st["applied"])
        self.assertEqual(st["pct"], 100)
        cfg = settings.load_settings()
        self.assertEqual(cfg["vision_ai_provider"], "builtin")
        self.assertTrue(cfg["vision_ai_enabled"])
        status = local_ai.status(cfg)
        self.assertTrue(status["installed"] and status["running"] and status["ready"], status)
        self.assertEqual(status["download_left"], 0)
        self.assertTrue(vision_ai.configured(cfg))
        self.assertEqual(ollama_setup.blind_ready(cfg), (True, ""))
        # аргументы запуска: только 127.0.0.1, контекст, mmproj, своё имя модели, выгрузка при простое
        args = json.loads((Path(local_ai.find_server_exe(self.variant)).parent / "args.json").read_text())
        self.assertEqual(args[args.index("--host") + 1], "127.0.0.1")
        self.assertEqual(args[args.index("-c") + 1], str(local_ai.CTX))
        self.assertEqual(args[args.index("--alias") + 1], "auto-hunter")
        self.assertIn("--mmproj", args)
        self.assertIn("--sleep-idle-seconds", args)
        # запрос модели: системная подсказка «Авто-Охотника», JSON-режим, фото data-URI
        img = base64.b64encode(b"\xff\xd8fake").decode()
        text = vision_ai.call_model([img], "Что на фото?", cfg, timeout=5)
        echo = json.loads(text)["echo"]
        self.assertEqual(echo["model"], "auto-hunter")
        self.assertEqual(echo["response_format"], {"type": "json_object"})
        self.assertEqual(echo["messages"][0]["role"], "system")
        self.assertIn("Авто-Охотник", echo["messages"][0]["content"])
        self.assertIn("ЦЕННЫЕ БРЕНДЫ", echo["messages"][0]["content"])
        user = echo["messages"][1]["content"]
        self.assertEqual(user[0], {"type": "text", "text": "Что на фото?"})
        self.assertTrue(user[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        # текстовый запрос (решение охотника) — строкой, без списка частей
        echo2 = json.loads(vision_ai.call_model([], "Оцени сделку", cfg, timeout=5))["echo"]
        self.assertEqual(echo2["messages"][1]["content"], "Оцени сделку")
        # тест подключения из настроек
        self.assertTrue(vision_ai.test_connection(cfg)["ok"])

        # программу перезапустили, а сервер остался — подхватываем по server.json, а не запускаем второй
        port = local_ai._SERVER["port"]
        proc = local_ai._SERVER["proc"]
        local_ai._SERVER["log"].close()
        local_ai._SERVER.update(proc=None, port=0, pid=0, variant="", log=None)
        base = local_ai.ensure_running(cfg)
        self.assertEqual(base, f"http://127.0.0.1:{port}/v1")
        self.assertEqual(local_ai._SERVER["pid"], proc.pid)
        self.assertTrue(local_ai.stop_server()["was_running"])
        proc.wait(10)
        self.assertFalse(local_ai.server_alive())
        self.assertFalse((Path(self.tmp.name) / "ai" / "server.json").exists())

        # выгрузили из памяти — следующий запрос поднимет сервер сам
        self.assertTrue(json.loads(vision_ai.call_model([], "ещё раз", cfg, timeout=5))["echo"])
        self.assertTrue(local_ai.server_alive())

        # удалить файлы
        res = local_ai.remove()
        self.assertTrue(res["ok"], res)
        self.assertGreater(res["freed"], 60_000)
        self.assertFalse(local_ai.installed(cfg))
        self.assertFalse(local_ai.server_alive())

    def test_resume_after_cancel_and_mirror(self):
        part = Path(self.tmp.name) / "ai" / "models" / "m.gguf.part"
        part.parent.mkdir(parents=True)
        part.write_bytes(self.model[:10_000])
        self.assertTrue(local_ai.start_install(apply=False)["ok"])
        st = self.wait_job()
        self.assertEqual(st["phase"], "done", st)
        self.assertFalse(st["applied"])
        self.assertIn("bytes=10000-", self.srv.ranges)
        self.assertEqual(settings.load_settings()["vision_ai_enabled"], False)

    def test_server_crash_reports_log(self):
        exe = local_ai._exe_name()
        settings.save_settings({"vision_ai_provider": "proxyapi"})
        self.srv.files["/rt.zip"] = make_zip({f"llama-bin/{exe}": fake_server_script("fail")})
        with patch.object(local_ai, "RUNTIME_ASSETS", {self.variant: (len(self.srv.files["/rt.zip"]), "")}):
            self.assertTrue(local_ai.start_install(apply=True)["ok"])
            st = self.wait_job()
        self.assertEqual(st["phase"], "error", st)
        self.assertIn("not enough memory", st["error"])
        self.assertIn("памяти", st["error"])
        self.assertNotEqual(settings.load_settings()["vision_ai_provider"], "builtin")


# ---------------------------------------------------------------------------
# Аудит ИИ
# ---------------------------------------------------------------------------
class TestAudit(unittest.TestCase):
    def test_brand_match_russian_and_bool(self):
        self.assertEqual(vision_ai.normalize_result({"verdict": "original", "brand_match": "нет"})["brand_match"], "no")
        self.assertEqual(vision_ai.normalize_result({"verdict": "original", "brand_match": False})["brand_match"], "no")
        self.assertEqual(vision_ai.normalize_result({"verdict": "original", "brand_match": "да"})["brand_match"], "yes")
        self.assertEqual(vision_ai.normalize_result({"brand_match": "maybe"})["brand_match"], "unknown")

    def test_verdict_synonyms(self):
        for raw, want in (("копия", "replica"), ("Подделка", "replica"), ("likely_replica", "replica"),
                          ("не оригинал", "replica"), ("genuine", "original"), ("скорее оригинал", "original"),
                          ("неясно", "unclear"), ("???", "unclear")):
            self.assertEqual(vision_ai.normalize_result({"verdict": raw})["verdict"], want, raw)

    def test_original_of_other_brand_is_not_proof(self):
        vai = {"verdict": "original", "confidence": 90, "brand_match": "no", "brand_seen": "Zara", "brand_visible": True}
        ev = replica_ai.ai_vision_evidence(vai, hype=True)
        self.assertFalse([e for e in ev if e[1] == "vision_ok"], ev)
        self.assertTrue([e for e in ev if e[1] == "vision_bad" and "Zara" in e[2]], ev)
        self.assertGreater(sum(w for w, _, _ in ev), 0)
        ok = replica_ai.ai_vision_evidence({**vai, "brand_match": "yes"}, hype=True)
        self.assertTrue([e for e in ok if e[1] == "vision_ok"])

    def test_blind_second_opinion_unreadable(self):
        answers = iter(['{"answer": "ДА", "brand": "Rick Owens", "style": "авангард", "confidence": 65}',
                        "", "мммм"])
        item = {"title": "кофта", "images": ["https://i.avito.st/a.jpg", "https://i.avito.st/b.jpg"]}
        cfg = {"blind_double_check": True}
        with patch.object(vision_ai, "_download", lambda urls: [(0, "a"), (1, "b")]), \
                patch.object(vision_ai, "call_model", lambda *a, **k: next(answers)), \
                patch.object(blind_hunt, "_remember", lambda *a: None):
            res = blind_hunt.ask(item, cfg)
        self.assertFalse(res["yes"])
        self.assertEqual(res["second_opinion"], "неразборчиво")
        self.assertTrue(res["double_checked"])

    def test_transparent_png_white_background(self):
        im = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
        for x in range(15, 25):
            for y in range(15, 25):
                im.putpixel((x, y), (200, 0, 0, 255))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        out = Image.open(io.BytesIO(base64.b64decode(vision_ai._img_b64(buf.getvalue()) or "")))
        r, g, b = out.convert("RGB").getpixel((2, 2))
        self.assertGreater(min(r, g, b), 240)  # было чёрным
        r, g, b = out.convert("RGB").getpixel((20, 20))
        self.assertGreater(r, 150)
        self.assertLess(g, 60)

    def test_ssrf_dns_rebinding(self):
        from app import main

        def fake_gai(host, *a, **k):
            ip = {"localtest.me": "127.0.0.1", "evil.example": "192.168.1.5", "v6.example": "::1"}.get(host, "93.184.216.34")
            fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
            return [(fam, socket.SOCK_STREAM, 6, "", (ip, 0))]

        with patch.object(socket, "getaddrinfo", fake_gai):
            for u in ("http://localtest.me:8000/api/settings", "https://evil.example/a.jpg", "http://v6.example/x"):
                self.assertFalse(main._public_http_url(u), u)
            self.assertTrue(main._public_http_url("https://i.avito.st/x.jpg"))

        def no_dns(*a, **k):
            raise socket.gaierror("no dns")

        with patch.object(socket, "getaddrinfo", no_dns):
            self.assertTrue(main._public_http_url("https://i.avito.st/x.jpg"))  # не резолвится — скачивание само упадёт


# ---------------------------------------------------------------------------
# Скачивание программы и обновления — рабочая ветка; витрина — main
# ---------------------------------------------------------------------------
class TestBranches(unittest.TestCase):
    def test_meta(self):
        self.assertGreaterEqual(tuple(int(x) for x in app_meta.__version__.split(".")), (5, 8, 0))
        self.assertEqual(app_meta.REPO_BRANCH, "main")
        self.assertEqual(app_meta.DOWNLOAD_BRANCH, "arena/937230a2-auto")
        self.assertEqual(app_meta.REPO_ZIP_URL,
                         "https://github.com/ger69184-star/Auto-/archive/refs/heads/arena/937230a2-auto.zip")

    def test_about(self):
        from app import main

        with tempfile.TemporaryDirectory() as d, patch.object(settings, "SETTINGS_PATH", Path(d) / "s.json"):
            a = main.about()
        self.assertEqual(a["repo_branch_url"], "https://github.com/ger69184-star/Auto-/tree/main")
        self.assertTrue(a["repo_zip_url"].endswith("/arena/937230a2-auto.zip"))
        self.assertEqual(a["download_branch"], "arena/937230a2-auto")

    def test_update_bat(self):
        raw = (ROOT / "update.bat").read_bytes()
        self.assertIn(b'set "BRANCH=arena/937230a2-auto"\r\n', raw)
        self.assertIn(b"git reset --hard FETCH_HEAD\r\n", raw)
        self.assertNotIn(b"origin/%BRANCH%", raw)
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))  # CRLF целиком

    def test_frontend(self):
        page = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="local-ai-card"', page)
        self.assertIn('id="local-ai-install-btn"', page)
        self.assertIn('<option value="builtin">', page)
        self.assertIn("archive/refs/heads/arena/937230a2-auto.zip", page)
        self.assertIn("https://github.com/ger69184-star/Auto-/tree/main", page)
        js = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
        for path in ("/api/vision-ai/local", "/api/vision-ai/local/install", "/api/vision-ai/local/use",
                     "/api/vision-ai/local/remove"):
            self.assertIn(f'"{path}"', js)

    def test_routes(self):
        from app import main

        paths = {getattr(r, "path", "") for r in main.app.routes}
        for p in ("/api/vision-ai/local", "/api/vision-ai/local/install", "/api/vision-ai/local/start",
                  "/api/vision-ai/local/stop", "/api/vision-ai/local/use", "/api/vision-ai/local/cancel",
                  "/api/vision-ai/local/remove"):
            self.assertIn(p, paths)


if __name__ == "__main__":
    unittest.main()
