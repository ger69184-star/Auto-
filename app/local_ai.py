"""
v5.8 🧠 Встроенный ИИ — «Авто-Охотник» БЕЗ Ollama и без установки программ.

Программа сама скачивает в data\\ai\\:
  * движок llama.cpp (``llama-server``, ~25–30 МБ, официальный релиз ggml-org/llama.cpp на GitHub) — просто папка
    с файлами, ничего не устанавливается в систему, права администратора не нужны;
  * модель Qwen3-VL-2B-Instruct в формате GGUF (Q4_K_M, ~1,1 ГБ) и её «глаза» — mmproj (~0,45 ГБ) с HuggingFace
    (запасное зеркало hf-mirror.com). Итого ~1,6 ГБ — меньше, чем Ollama + модель (~1,9 ГБ + установщик).
    v5.9: на выбор модель поумнее — Qwen3-VL-4B-Instruct (~3 ГБ, от 10 ГБ ОЗУ), настройка local_ai_model.

Файлы проверяются по sha256, прерванное скачивание продолжается с того же места (HTTP Range).
Сервер запускается сам при первом обращении к ИИ (только на 127.0.0.1, порт выбирается свободный), а через 15 минут
простоя выгружает модель из памяти (--sleep-idle-seconds). Он говорит на OpenAI-совместимом API — vision_ai
отправляет туда те же запросы, что и в облако, плюс системную подсказку «Авто-Охотника» со знаниями программы
(в Ollama она зашита в модель, здесь — передаётся в каждом запросе и кэшируется сервером).

Ускорение: «cpu» работает на любом ПК; «gpu» (Windows x64) — сборка Vulkan, использует любую видеокарту
(NVIDIA / AMD / Intel), а без неё сама работает на процессоре.
"""
from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import logging
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from pathlib import Path

import requests

from app import settings

log = logging.getLogger("local_ai")

PROVIDER = "builtin"
MODEL_ALIAS = "auto-hunter"  # имя модели в API сервера (= hunt_ai.HUNTER_MODEL)

# --- движок llama.cpp: проверенная сборка (sha256 из GitHub API) ----------------------------------------------
RUNTIME_REPO = "ggml-org/llama.cpp"
RUNTIME_TAG = "b13507"
RUNTIME_ASSETS: dict[str, tuple[int, str]] = {
    "win-cpu-x64.zip": (27716872, "6bfcfade5cbfec679932aaf2d81bcaf043359e5c93d7cbc9f163eb774b39030a"),
    "win-vulkan-x64.zip": (31039057, "cef20712c96ea2ab6ea4778ca8e50f21a09de4a4685361cadd4473e90c6cc53b"),
    "win-cpu-arm64.zip": (15549990, "5b0dae785836a3f51d32fc0017c68d7b09b79fff9286c7ec8d65462a11c6e2d2"),
    "ubuntu-x64.tar.gz": (24788675, "176821471f6bb1449933d41836e18b8df9ba024371da34309a9418bdeb861c52"),
    "ubuntu-arm64.tar.gz": (20189822, "8d3311243ce0d86ad58de8f0f393884466345abba0ea28339ae455064676f3e2"),
    "macos-arm64.tar.gz": (17854582, "b3bd554e745f7549698cdb0bcc70e6bc337641cbf379d46c1f404ba181b70018"),
}

# --- модель: Qwen3-VL-2B-Instruct (apache-2.0), официальный GGUF от Qwen ----------------------------------------
MODEL_REPO = "Qwen/Qwen3-VL-2B-Instruct-GGUF"
MODEL_FILES: tuple[dict, ...] = (
    {"name": "Qwen3VL-2B-Instruct-Q4_K_M.gguf", "role": "model", "size": 1107409952,
     "sha256": "089d75c52f4b7ffc56ba998ffc50aae89fcafc755f9e7208aacca281dca6c2ae"},
    {"name": "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf", "role": "mmproj", "size": 445053216,
     "sha256": "f9a68fabba69c3b81e153367b2c7521030b0fa8bb0de400c9599c8e6725f9c82"},
)
# --- v5.9 🧠 модель поумнее: Qwen3-VL-4B-Instruct (apache-2.0), ~3 ГБ — лучше узнаёт бренды, бирки и модели -------
MODEL_REPO_4B = "Qwen/Qwen3-VL-4B-Instruct-GGUF"
MODEL_FILES_4B: tuple[dict, ...] = (
    {"name": "Qwen3VL-4B-Instruct-Q4_K_M.gguf", "role": "model", "size": 2497281664,
     "sha256": "66358cb18bb6b3b1b6675aa412c7a88ef01d228f481184d13668e5201c730a0a"},
    {"name": "mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf", "role": "mmproj", "size": 453974304,
     "sha256": "30ba2c7dd3127a4561b6cba9d13d0f711c91bdb38742e2f56d73c8cb596bd06d"},
)
MODEL_SIZES = ("2b", "4b")
DEFAULT_MODEL_SIZE = "2b"
MODEL_INFO = {
    "2b": {"label": "Qwen3-VL-2B — быстрая", "short": "2B", "ram_gb": 6,
           "note": "~1,6 ГБ, от 6 ГБ ОЗУ, на процессоре 1–3 минуты на лот"},
    "4b": {"label": "Qwen3-VL-4B — умнее", "short": "4B", "ram_gb": 10,
           "note": "~3 ГБ, от 10 ГБ ОЗУ: точнее узнаёт бренды, бирки и модели, но в ~2 раза медленнее"},
}
HF_HOSTS = ("https://huggingface.co", "https://hf-mirror.com")

# --- сервер ------------------------------------------------------------------------------------------------------
PREFERRED_PORT = 9931
CTX = 12288  # как у «Авто-Охотника» в Ollama: системная подсказка + до 8 фото
IDLE_SLEEP_SEC = 900
START_WAIT_SEC = 180.0  # первый запуск на слабом ПК: чтение 1,5 ГБ с диска
MIN_TIMEOUT = {"cpu": 300, "gpu": 150}  # на процессоре 2B-модель с 6 фото думает 1–3 минуты
SLOW_FACTOR = {"2b": 1.0, "4b": 1.8}  # 4B на том же железе думает почти вдвое дольше
BACKENDS = ("cpu", "gpu")

_LOCK = threading.Lock()        # состояние задачи скачивания
_SRV_LOCK = threading.RLock()   # запуск/остановка сервера
_CANCEL = threading.Event()
_THREAD: list[threading.Thread | None] = [None]
_SERVER: dict = {"proc": None, "port": 0, "pid": 0, "variant": "", "log": None, "size": ""}
STATE: dict = {
    "phase": "idle",  # idle | downloading | extracting | starting | done | error | cancelled
    "status": "",
    "file": "",
    "completed": 0,
    "total": 0,
    "pct": 0,
    "speed_bps": 0,
    "eta_sec": None,
    "error": "",
    "message": "",
    "started_at": 0.0,
    "finished_at": 0.0,
    "applied": False,
}
ACTIVE_PHASES = ("downloading", "extracting", "starting")


class Cancelled(Exception):
    pass


# ---------------------------------------------------------------------------
# Пути и платформа
# ---------------------------------------------------------------------------
def ai_dir() -> Path:
    from app.config import DATA_DIR

    return Path(DATA_DIR) / "ai"


def models_dir() -> Path:
    return ai_dir() / "models"


def _machine() -> str:
    m = (platform.machine() or "").lower()
    if m in ("amd64", "x86_64", "x64"):
        return "x64"
    if m in ("arm64", "aarch64", "armv8", "armv8l"):
        return "arm64"
    return m


def runtime_variant(backend: str = "cpu", plat: str | None = None, machine: str | None = None) -> str:
    """Какая сборка llama.cpp нужна этому ПК ('' — сборки нет, тогда подойдёт только свой llama-server в PATH)."""
    plat = plat or sys.platform
    machine = machine or _machine()
    if plat == "win32":
        if machine == "x64":
            return "win-vulkan-x64.zip" if backend == "gpu" else "win-cpu-x64.zip"
        return "win-cpu-arm64.zip" if machine == "arm64" else ""
    if plat.startswith("linux"):
        return {"x64": "ubuntu-x64.tar.gz", "arm64": "ubuntu-arm64.tar.gz"}.get(machine, "")
    if plat == "darwin":
        return "macos-arm64.tar.gz" if machine == "arm64" else ""  # Metal (видеокарта Mac) — уже внутри сборки
    return ""


def gpu_option_available(plat: str | None = None, machine: str | None = None) -> bool:
    plat = plat or sys.platform
    return plat == "win32" and (machine or _machine()) == "x64"


def backend_of(cfg: dict | None) -> str:
    b = str((cfg or {}).get("local_ai_backend") or "cpu").lower()
    return b if b in BACKENDS else "cpu"


def runtime_dir(variant: str) -> Path:
    stem = variant.removesuffix(".zip").removesuffix(".tar.gz")
    return ai_dir() / f"llama-{stem}"


def _exe_name() -> str:
    return "llama-server.exe" if sys.platform == "win32" else "llama-server"


def find_server_exe(variant: str) -> str:
    """Путь к llama-server из скачанной сборки ('' — ещё не скачана)."""
    if not variant:
        return ""
    root = runtime_dir(variant)
    if not root.is_dir():
        return ""
    name = _exe_name()
    for p in sorted(root.rglob(name), key=lambda x: len(x.parts)):
        if p.is_file():
            return str(p)
    return ""


def system_server_exe() -> str:
    """llama-server, уже установленный в системе (например, через winget/brew/пакет) — тоже подойдёт."""
    return shutil.which("llama-server") or ""


def model_size(cfg: dict | None = None) -> str:
    """Выбранная модель встроенного ИИ: «2b» (быстрая, по умолчанию) или «4b» (умнее)."""
    if cfg is None:
        try:
            cfg = settings.load_settings()
        except Exception:  # noqa: BLE001
            cfg = {}
    v = str((cfg or {}).get("local_ai_model") or DEFAULT_MODEL_SIZE).strip().lower()
    return v if v in MODEL_SIZES else DEFAULT_MODEL_SIZE


def _sz(size: str | None) -> str:
    return size if size in MODEL_SIZES else model_size()


def model_files(size: str | None = None) -> tuple[dict, ...]:
    return MODEL_FILES_4B if _sz(size) == "4b" else MODEL_FILES


def model_repo(size: str | None = None) -> str:
    return MODEL_REPO_4B if _sz(size) == "4b" else MODEL_REPO


def model_path(role: str, size: str | None = None) -> Path:
    f = next(x for x in model_files(size) if x["role"] == role)
    return models_dir() / f["name"]


def _file_ok(path: Path, size: int) -> bool:
    try:
        return path.is_file() and path.stat().st_size == size
    except OSError:
        return False


def models_installed(size: str | None = None) -> bool:
    return all(_file_ok(models_dir() / f["name"], f["size"]) for f in model_files(size))


def _need_bytes(size: str) -> int:
    need = 0
    for f in model_files(size):
        p = models_dir() / f["name"]
        if not _file_ok(p, f["size"]):
            part = p.with_name(p.name + ".part")
            need += f["size"] - (part.stat().st_size if part.is_file() else 0)
    return need


def resolve_exe(cfg: dict | None = None) -> str:
    variant = runtime_variant(backend_of(cfg))
    exe = find_server_exe(variant)
    if not exe and backend_of(cfg) == "gpu":
        exe = find_server_exe(runtime_variant("cpu"))  # GPU-сборки ещё нет — работаем на CPU-сборке
    return exe or system_server_exe()


def installed(cfg: dict | None = None) -> bool:
    return models_installed(model_size(cfg)) and bool(resolve_exe(cfg))


def min_timeout(cfg: dict | None) -> int:
    return int(MIN_TIMEOUT.get(backend_of(cfg), 300) * SLOW_FACTOR.get(model_size(cfg), 1.0))


# ---------------------------------------------------------------------------
# Статус для интерфейса
# ---------------------------------------------------------------------------
def status(cfg: dict | None = None) -> dict:
    cfg = cfg if cfg is not None else settings.load_settings()
    from app import ollama_setup

    backend = backend_of(cfg)
    variant = runtime_variant(backend)
    size = model_size(cfg)
    files = []
    need = 0
    for f in model_files(size):
        p = models_dir() / f["name"]
        have = _file_ok(p, f["size"])
        part = p.with_name(p.name + ".part")
        got = part.stat().st_size if (not have and part.is_file()) else 0
        files.append({"name": f["name"], "role": f["role"], "size": f["size"], "installed": have, "partial": got})
        if not have:
            need += f["size"] - got
    exe = resolve_exe(cfg)
    own_exe = find_server_exe(variant)
    if not own_exe and variant:
        need += RUNTIME_ASSETS.get(variant, (0, ""))[0]
    with _LOCK:
        job = dict(STATE)
    running = server_alive()
    provider = str(cfg.get("vision_ai_provider") or "")
    is_installed = models_installed(size) and bool(exe)
    rt_need = RUNTIME_ASSETS.get(variant, (0, ""))[0] if (variant and not own_exe) else 0
    sizes = [{"id": k, **MODEL_INFO[k], "size": sum(f["size"] for f in model_files(k)),
              "installed": models_installed(k), "download_left": _need_bytes(k) + rt_need} for k in MODEL_SIZES]
    return {
        "supported": bool(variant) or bool(system_server_exe()),
        "os": sys.platform,
        "variant": variant,
        "backend": backend,
        "gpu_option": gpu_option_available(),
        "runtime_installed": bool(exe),
        "runtime_exe": exe,
        "runtime_tag": RUNTIME_TAG,
        "models_installed": models_installed(size),
        "installed": is_installed,
        "files": files,
        "model_size": size,
        "model_label": MODEL_INFO[size]["label"],
        "model_sizes": sizes,
        "running_size": (_SERVER.get("size") or "") if running else "",
        "size_total": sum(f["size"] for f in model_files(size)) + RUNTIME_ASSETS.get(variant, (0, ""))[0],
        "download_left": need if not (is_installed and own_exe) else 0,
        "running": running,
        "port": _SERVER["port"] if running else 0,
        "model": MODEL_ALIAS,
        "provider": provider,
        "vision_enabled": bool(cfg.get("vision_ai_enabled")),
        "ready": is_installed and provider == PROVIDER and bool(cfg.get("vision_ai_enabled")),
        "ram_gb": ollama_setup.total_ram_gb(),
        "job": job,
        "dir": str(ai_dir()),
    }


def ready_check(cfg: dict) -> tuple[bool, str]:
    """Для «Слепой охоты»: файлы скачаны и сервер поднимается (ошибку видно сразу, а не на каждом лоте)."""
    if not installed(cfg):
        return False, ("встроенный ИИ ещё не скачан — Настройки → 👁️ ИИ-зрение → 📥 Скачать встроенный ИИ "
                       f"({MODEL_INFO[model_size(cfg)]['note'].split(',')[0]}, без Ollama)")
    try:
        ensure_running(cfg)
    except Exception as e:  # noqa: BLE001
        return False, f"встроенный ИИ не запустился: {str(e)[:200]}"
    return True, ""


# ---------------------------------------------------------------------------
# Фоновая задача скачивания
# ---------------------------------------------------------------------------
def _set(**kw) -> None:
    with _LOCK:
        STATE.update(kw)


def busy() -> bool:
    t = _THREAD[0]
    return bool(t and t.is_alive())


def _check_cancel() -> None:
    if _CANCEL.is_set():
        raise Cancelled()


def cancel() -> dict:
    if not busy():
        return {"ok": False, "error": "Сейчас ничего не скачивается"}
    _CANCEL.set()
    return {"ok": True}


def _run_guarded(target, *args) -> None:
    try:
        target(*args)
    except Cancelled:
        _set(phase="cancelled", status="отменено — потом продолжится с того же места", finished_at=time.time(),
             eta_sec=None, speed_bps=0)
    except Exception as e:  # noqa: BLE001
        log.warning("Встроенный ИИ: %s", e)
        _set(phase="error", error=str(e)[:300], status="ошибка", finished_at=time.time(), eta_sec=None, speed_bps=0)


def start_install(apply: bool = True, backend: str | None = None, model: str | None = None) -> dict:
    """📥 Скачать движок + модель (фоном), проверить, запустить и (apply) включить ИИ-зрение на встроенном ИИ."""
    if backend is not None:
        b = str(backend).lower()
        if b not in BACKENDS:
            return {"ok": False, "error": "Ускорение: «cpu» или «gpu»"}
        settings.save_settings({"local_ai_backend": b})
    if model is not None:
        m = str(model).strip().lower()
        if m not in MODEL_SIZES:
            return {"ok": False, "error": "Модель: «2b» (быстрая) или «4b» (умнее)"}
        if busy():
            return {"ok": False, "error": "Уже идёт скачивание — дождитесь окончания или отмените"}
        settings.save_settings({"local_ai_model": m})
    cfg = settings.load_settings()
    if not runtime_variant(backend_of(cfg)) and not system_server_exe():
        return {"ok": False, "error": (f"Для этого ПК ({sys.platform}, {_machine() or '?'}) нет готовой сборки llama.cpp. "
                                       "Установите llama-server сами или используйте Ollama / облако")}
    with _LOCK:
        if _THREAD[0] is not None and _THREAD[0].is_alive():
            return {"ok": False, "error": "Уже идёт скачивание — дождитесь окончания или отмените"}
        _CANCEL.clear()
        STATE.update(phase="starting", status="подготовка…", file="", completed=0, total=0, pct=0, speed_bps=0,
                     eta_sec=None, error="", message="", started_at=time.time(), finished_at=0.0, applied=False)
        t = threading.Thread(target=_run_guarded, args=(_install, apply), name="local-ai-setup", daemon=True)
        _THREAD[0] = t
        t.start()
    return {"ok": True}


class _Progress:
    """Общий прогресс по всем файлам задачи: проценты, скорость (сглаженная) и оставшееся время."""

    def __init__(self, total: int) -> None:
        self.total = max(0, int(total))
        self.done = 0
        self.speed = 0.0
        self.last_t = time.time()
        self.last_done = 0

    def add(self, n: int, force: bool = False) -> None:
        self.done += n
        now = time.time()
        if now - self.last_t >= 1.0:
            inst = max(0.0, (self.done - self.last_done) / (now - self.last_t))
            self.speed = inst if self.speed <= 0 else self.speed * 0.7 + inst * 0.3
            self.last_t, self.last_done = now, self.done
        elif not force:
            return
        left = max(0, self.total - self.done)
        _set(completed=self.done, total=self.total, pct=min(100, int(self.done * 100 / self.total)) if self.total else 0,
             speed_bps=int(self.speed), eta_sec=int(left / self.speed) if self.speed > 0 and left else None)

    def skip(self, n: int) -> None:
        """Уже скачанная часть файла (продолжение) — в прогресс, но не в скорость."""
        self.done += n
        self.last_done += n
        self.add(0, force=True)


def _sha256_file(path: Path, h=None):
    h = h or hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            _check_cancel()
            h.update(chunk)
    return h


def download_file(urls: list[str], dest: Path, size: int, sha256: str, prog: _Progress, label: str) -> Path:
    """
    Скачивание с продолжением (.part + Range) и проверкой размера и sha256. Перебирает адреса (зеркала) по очереди.
    Битый файл удаляется — следующая попытка скачает заново.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    if _file_ok(dest, size):
        return dest
    part = dest.with_name(dest.name + ".part")
    file_start = prog.done
    last_err = ""
    for url in urls:
        _check_cancel()
        prog.done = prog.last_done = file_start
        have = part.stat().st_size if part.is_file() else 0
        if size and have > size:
            part.unlink(missing_ok=True)
            have = 0
        _set(phase="downloading", file=label, status=f"скачиваю {label}…")
        try:
            headers = {"User-Agent": "Auto-Avito"}
            if have:
                headers["Range"] = f"bytes={have}-"
            with requests.get(url, stream=True, timeout=(15, 120), allow_redirects=True, headers=headers) as r:
                if r.status_code == 416 and size and have == size:
                    prog.skip(have)  # уже всё скачано — сервер не отдаёт «пустой» диапазон
                elif r.status_code >= 400:
                    last_err = f"HTTP {r.status_code} ({url.split('/')[2]})"
                    continue
                else:
                    if have and r.status_code != 206:
                        have = 0  # сервер не умеет продолжать — качаем заново
                    prog.skip(have)
                    with open(part, "ab" if have else "wb") as fh:
                        for chunk in r.iter_content(chunk_size=1 << 20):
                            _check_cancel()
                            if chunk:
                                fh.write(chunk)
                                prog.add(len(chunk))
            got = part.stat().st_size if part.is_file() else 0
            if size and got != size:
                if got > size:
                    part.unlink(missing_ok=True)
                last_err = f"{label}: скачано {got} из {size} байт — связь оборвалась"
                continue
            _set(status=f"проверяю {label}…")
            digest = _sha256_file(part).hexdigest()
            if sha256 and digest.lower() != sha256.lower():
                part.unlink(missing_ok=True)
                last_err = f"{label}: контрольная сумма не совпала (файл повреждён) — скачается заново"
                continue
            os.replace(part, dest)
            prog.done = file_start + (size or got)
            prog.add(0, force=True)
            return dest
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {str(e)[:160]}"
            continue
    prog.done = prog.last_done = file_start
    raise RuntimeError(f"не удалось скачать {label}: {last_err or 'нет ответа'}. Проверьте интернет и нажмите ещё раз — "
                       "скачивание продолжится с того же места")


def runtime_urls(variant: str, tag: str = RUNTIME_TAG) -> list[str]:
    return [f"https://github.com/{RUNTIME_REPO}/releases/download/{tag}/llama-{tag}-bin-{variant}"]


def latest_runtime_asset(variant: str) -> tuple[str, int, str] | None:
    """Запасной путь: свежая сборка из GitHub API (если закреплённая пропала) → (url, size, sha256)."""
    try:
        r = requests.get(f"https://api.github.com/repos/{RUNTIME_REPO}/releases?per_page=8", timeout=15,
                         headers={"Accept": "application/vnd.github+json", "User-Agent": "Auto-Avito"})
        if r.status_code != 200:
            return None
        for rel in r.json() or []:
            tag = str(rel.get("tag_name") or "")
            for a in rel.get("assets") or []:
                if a.get("name") == f"llama-{tag}-bin-{variant}":
                    dg = str(a.get("digest") or "")
                    return (str(a.get("browser_download_url") or runtime_urls(variant, tag)[0]), int(a.get("size") or 0),
                            dg.split(":", 1)[1] if dg.startswith("sha256:") else "")
    except Exception as e:  # noqa: BLE001
        log.debug("llama.cpp releases: %s", e)
    return None


def _safe_target(root: Path, name: str) -> Path | None:
    """Защита от «zip slip»: файл архива не должен выйти за пределы папки распаковки."""
    target = (root / name).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        return None
    return target


def extract_runtime(archive: Path, variant: str) -> str:
    """Распаковать сборку в data\\ai\\llama-<вариант>\\ (поверх старой) → путь к llama-server."""
    root = runtime_dir(variant)
    tmp = root.with_name(root.name + ".new")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    if zipfile.is_zipfile(archive):  # по содержимому, а не по имени (запасная свежая сборка может называться иначе)
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                _check_cancel()
                target = _safe_target(tmp, info.filename)
                if target is None:
                    continue
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    else:
        with tarfile.open(archive, "r:gz") as tf:
            for m in tf.getmembers():
                _check_cancel()
                target = _safe_target(tmp, m.name)
                if target is None:
                    continue
                if m.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif m.issym():
                    # библиотеки в сборках Linux/Mac — относительные симлинки (libggml.so → libggml.so.0)
                    link = _safe_target(target.parent, m.linkname)
                    if link is None:
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with contextlib.suppress(OSError):
                        target.unlink(missing_ok=True)
                        os.symlink(m.linkname, target)
                elif m.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src = tf.extractfile(m)
                    if src is None:
                        continue
                    with src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    if m.mode & 0o111:
                        target.chmod(0o755)
    exe = next((p for p in sorted(tmp.rglob(_exe_name()), key=lambda x: len(x.parts)) if p.is_file()), None)
    if exe is None:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(f"в архиве llama.cpp нет {_exe_name()} — сборка изменилась, сообщите автору программы")
    if sys.platform != "win32":
        exe.chmod(0o755)
    with _SRV_LOCK:
        if _SERVER.get("variant") == variant:
            stop_server()  # файлы заняты работающим сервером (Windows) — останавливаем перед заменой
        shutil.rmtree(root, ignore_errors=True)
        os.replace(tmp, root)
    return find_server_exe(variant)


def _install(apply: bool) -> None:
    cfg = settings.load_settings()
    backend = backend_of(cfg)
    variant = runtime_variant(backend)
    need_runtime = bool(variant) and not find_server_exe(variant)
    msize = model_size(cfg)
    todo = [f for f in model_files(msize) if not _file_ok(models_dir() / f["name"], f["size"])]
    total = sum(f["size"] for f in todo) + (RUNTIME_ASSETS.get(variant, (0, ""))[0] if need_runtime else 0)
    prog = _Progress(total)
    prog.add(0, force=True)
    if need_runtime:
        size, sha = RUNTIME_ASSETS.get(variant, (0, ""))
        archive = ai_dir() / "downloads" / f"llama-{RUNTIME_TAG}-bin-{variant}"
        try:
            download_file(runtime_urls(variant), archive, size, sha, prog, "движок llama.cpp")
        except Cancelled:
            raise
        except Exception as e:
            alt = latest_runtime_asset(variant)
            if not alt:
                raise
            log.info("Закреплённая сборка llama.cpp недоступна (%s) — беру свежую: %s", e, alt[0])
            prog.total += max(0, alt[1] - size)
            archive = archive.with_name(alt[0].rsplit("/", 1)[-1])
            download_file([alt[0]], archive, alt[1], alt[2], prog, "движок llama.cpp")
        _set(phase="extracting", status="распаковываю движок…", eta_sec=None, speed_bps=0)
        extract_runtime(archive, variant)
        archive.unlink(missing_ok=True)
    for f in todo:
        urls = [f"{h}/{model_repo(msize)}/resolve/main/{f['name']}" for h in HF_HOSTS]
        label = f"модель Qwen3-VL-{MODEL_INFO[msize]['short']}" if f["role"] == "model" else "«глаза» модели (mmproj)"
        download_file(urls, models_dir() / f["name"], f["size"], f["sha256"], prog, label)
    _check_cancel()
    if not resolve_exe(cfg):
        raise RuntimeError("движок llama.cpp не найден после скачивания — нажмите «📥 Скачать встроенный ИИ» ещё раз")
    _set(phase="starting", status="запускаю встроенный ИИ (первый раз — до минуты)…", eta_sec=None, speed_bps=0,
         pct=100, file="")
    if (_SERVER.get("variant") and _SERVER.get("variant") != variant) or \
            (_SERVER.get("size") and _SERVER.get("size") != msize):
        stop_server()  # переключили CPU ↔ GPU или 2B ↔ 4B — перезапуск на новой сборке / модели
    ensure_running(cfg)
    applied = False
    if apply:
        apply_settings()
        applied = True
    _set(phase="done", status="готово", finished_at=time.time(), applied=applied,
         message=(f"🧠 Встроенный ИИ «Авто-Охотник» ({MODEL_INFO[msize]['short']}) готов"
                  + (": ИИ-зрение и 👁 Слепая охота работают без Ollama" if applied else "")))


def apply_settings() -> dict:
    """Включить ИИ-зрение на встроенном ИИ."""
    return settings.save_settings({"vision_ai_enabled": True, "vision_ai_provider": PROVIDER,
                                   "vision_ai_base_url": settings.VISION_PRESETS[PROVIDER]["base_url"],
                                   "vision_ai_model": MODEL_ALIAS})


def remove() -> dict:
    """🗑 Удалить скачанные файлы встроенного ИИ (освободить ~1,6 ГБ). Настройки не трогаем."""
    if busy():
        return {"ok": False, "error": "Идёт скачивание — сначала отмените его"}
    stop_server()
    root = ai_dir()
    freed = 0
    if root.is_dir():
        for p in root.rglob("*"):
            with contextlib.suppress(OSError):
                if p.is_file() and not p.is_symlink():
                    freed += p.stat().st_size
        shutil.rmtree(root, ignore_errors=True)
    if root.exists():
        return {"ok": False, "error": "Часть файлов занята — закройте программу и удалите папку data\\ai вручную"}
    _set(phase="idle", status="", error="", message="", completed=0, total=0, pct=0, file="")
    return {"ok": True, "freed": freed}


# ---------------------------------------------------------------------------
# Сервер llama-server
# ---------------------------------------------------------------------------
def _pidfile() -> Path:
    return ai_dir() / "server.json"


def _log_path() -> Path:
    return ai_dir() / "server.log"


def _health(port: int, timeout: float = 2.0) -> int:
    """HTTP-код /health (200 — готов, 503 — грузит модель), 0 — не отвечает."""
    if not port:
        return 0
    try:
        return int(requests.get(f"http://127.0.0.1:{port}/health", timeout=timeout).status_code)
    except Exception:  # noqa: BLE001
        return 0


def _serves_our_model(port: int) -> bool:
    try:
        r = requests.get(f"http://127.0.0.1:{port}/v1/models", timeout=3)
        ids = [str(m.get("id") or "") for m in (r.json() or {}).get("data") or []]
        return MODEL_ALIAS in ids
    except Exception:  # noqa: BLE001
        return False


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def pick_port() -> int:
    for p in (PREFERRED_PORT, *range(PREFERRED_PORT + 1, PREFERRED_PORT + 20)):
        if _port_free(p):
            return p
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def server_alive() -> bool:
    proc = _SERVER.get("proc")
    if proc is not None and proc.poll() is not None:
        return False
    return bool(_SERVER.get("port")) and _health(int(_SERVER["port"]), 1.0) == 200


def server_cmd(exe: str, port: int, backend: str, size: str | None = None) -> list[str]:
    cmd = [exe, "-m", str(model_path("model", size)), "--mmproj", str(model_path("mmproj", size)),
           "--host", "127.0.0.1", "--port", str(port), "-c", str(CTX), "-np", "1", "--alias", MODEL_ALIAS,
           "--no-webui", "-cram", "256", "--sleep-idle-seconds", str(IDLE_SLEEP_SEC)]
    if backend == "cpu":
        cmd += ["-ngl", "0", "--image-max-tokens", "640"]  # на процессоре фото чуть мельче — вдвое быстрее
    return cmd


def _adopt_previous() -> bool:
    """Сервер остался от прошлого запуска программы (окно закрыли крестиком) — подхватываем, а не плодим второй."""
    try:
        info = json.loads(_pidfile().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    port = int(info.get("port") or 0)
    size = str(info.get("size") or DEFAULT_MODEL_SIZE)
    if port and size == model_size() and _health(port) in (200, 503) and _serves_our_model(port):
        _SERVER.update(proc=None, port=port, pid=int(info.get("pid") or 0), variant=str(info.get("variant") or ""),
                       size=size)
        return True
    if port and size != model_size() and _health(port) in (200, 503) and _serves_our_model(port):
        # сервер прошлого запуска держит другую модель (2B ↔ 4B) — гасим, чтобы не занимал память
        _SERVER.update(proc=None, port=port, pid=int(info.get("pid") or 0), variant="", size=size)
        stop_server()
        return False
    with contextlib.suppress(OSError):
        _pidfile().unlink()
    return False


def _log_tail(n: int = 6) -> str:
    try:
        lines = _log_path().read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    useful = [ln for ln in lines if any(k in ln.lower() for k in ("error", "failed", "unable", "cannot", "invalid"))]
    return " | ".join((useful or lines)[-n:])[-400:]


def ensure_running(cfg: dict | None = None, wait_sec: float = START_WAIT_SEC) -> str:
    """Запустить llama-server (если ещё не работает) и дождаться загрузки модели → base URL OpenAI-API (…/v1)."""
    cfg = cfg if cfg is not None else settings.load_settings()
    size = model_size(cfg)
    with _SRV_LOCK:
        if _SERVER.get("port") and _SERVER.get("size") and _SERVER.get("size") != size:
            stop_server()  # выбрали другую модель — перезапуск с ней
        port = int(_SERVER.get("port") or 0)
        proc = _SERVER.get("proc")
        if port and (proc is None or proc.poll() is None):
            code = _health(port)
            if code == 200:
                return f"http://127.0.0.1:{port}/v1"
            if code == 503:
                return _wait_ready(proc, port, wait_sec)
        if port:
            stop_server()  # процесс упал или завис — убираем и запускаем заново
        elif _adopt_previous():
            return _wait_ready(None, int(_SERVER["port"]), wait_sec)
        if not models_installed(size):
            raise RuntimeError(f"модель {MODEL_INFO[size]['short']} встроенного ИИ ещё не скачана — Настройки → "
                               "👁️ ИИ-зрение → 📥 Скачать встроенный ИИ")
        exe = resolve_exe(cfg)
        if not exe:
            raise RuntimeError("нет движка llama.cpp — нажмите «📥 Скачать встроенный ИИ» (докачает ~30 МБ)")
        backend = backend_of(cfg)
        variant = runtime_variant(backend)
        if find_server_exe(variant) != exe:
            backend = "cpu"  # запасная CPU-сборка / системный llama-server — без настроек видеокарты
            variant = runtime_variant("cpu") if find_server_exe(runtime_variant("cpu")) == exe else "system"
        port = pick_port()
        ai_dir().mkdir(parents=True, exist_ok=True)
        logf = open(_log_path(), "w", encoding="utf-8", errors="replace")  # noqa: SIM115 — живёт вместе с сервером
        kw: dict = {"stdout": logf, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL,
                    "cwd": str(Path(exe).parent)}
        if sys.platform == "win32":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cmd = server_cmd(exe, port, backend, size)
        log.info("Встроенный ИИ: запускаю %s (порт %d, %s)", exe, port, backend)
        try:
            proc = subprocess.Popen(cmd, **kw)  # noqa: S603 — свой скачанный и проверенный по sha256 движок
        except OSError as e:
            logf.close()
            raise RuntimeError(f"не удалось запустить llama-server: {e}") from e
        _SERVER.update(proc=proc, port=port, pid=proc.pid, variant=variant, log=logf, size=size)
        with contextlib.suppress(OSError):
            _pidfile().write_text(json.dumps({"pid": proc.pid, "port": port, "variant": variant, "size": size}),
                                  encoding="utf-8")
        return _wait_ready(proc, port, wait_sec)


def _wait_ready(proc, port: int, wait_sec: float) -> str:
    t_end = time.time() + wait_sec
    while time.time() < t_end:
        if proc is not None and proc.poll() is not None:
            code = proc.returncode
            lf = _SERVER.get("log")
            if lf is not None:
                with contextlib.suppress(Exception):
                    lf.close()
            _SERVER.update(proc=None, port=0, pid=0, variant="", log=None)
            tail = _log_tail()
            hint = ""
            if "memory" in tail.lower() or "alloc" in tail.lower():
                hint = " Не хватает памяти — закройте лишние программы."
            elif "vulkan" in tail.lower():
                hint = " Видеокарта не подошла — выберите ускорение «Процессор» и нажмите «📥 Скачать встроенный ИИ»."
            raise RuntimeError(f"llama-server завершился (код {code}).{hint} {tail}".strip())
        code = _health(port)
        if code == 200:
            return f"http://127.0.0.1:{port}/v1"
        time.sleep(0.5)
    raise RuntimeError("встроенный ИИ не загрузился за 3 минуты — на ПК мало памяти или диск очень медленный")


def stop_server() -> dict:
    with _SRV_LOCK:
        proc = _SERVER.get("proc")
        pid = int(_SERVER.get("pid") or 0)
        was = bool(_SERVER.get("port"))
        if proc is not None:
            with contextlib.suppress(Exception):
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
        elif pid and was:
            with contextlib.suppress(OSError):  # сервер прошлого запуска (подхвачен по server.json)
                os.kill(pid, signal.SIGTERM)
        lf = _SERVER.get("log")
        if lf is not None:
            with contextlib.suppress(Exception):
                lf.close()
        _SERVER.update(proc=None, port=0, pid=0, variant="", log=None, size="")
        if was:
            with contextlib.suppress(OSError):
                _pidfile().unlink()
    return {"ok": True, "was_running": was}


def start_server_job() -> dict:
    """▶ Запустить встроенный ИИ (фоном, с прогрессом в STATE)."""
    with _LOCK:
        if _THREAD[0] is not None and _THREAD[0].is_alive():
            return {"ok": False, "error": "Уже идёт скачивание — дождитесь окончания или отмените"}
        _CANCEL.clear()
        STATE.update(phase="starting", status="запускаю встроенный ИИ…", file="", error="", message="",
                     started_at=time.time(), finished_at=0.0, applied=False, eta_sec=None, speed_bps=0)

        def job() -> None:
            ensure_running(settings.load_settings())
            _set(phase="done", status="работает", message="🧠 Встроенный ИИ запущен", finished_at=time.time())

        t = threading.Thread(target=_run_guarded, args=(job,), name="local-ai-start", daemon=True)
        _THREAD[0] = t
        t.start()
    return {"ok": True}


atexit.register(stop_server)
