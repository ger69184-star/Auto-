"""
v5.5 📥 Модель для «👁 Слепой охоты» и ИИ-зрения — скачивание прямо из программы.

Модель работает в Ollama (бесплатно, офлайн, на этом ПК). Здесь:
  * статус: установлена ли Ollama, запущена ли, какие модели уже скачаны, сколько памяти у ПК → рекомендация;
  * скачивание модели через API Ollama (POST /api/pull, поток прогресса) с процентами, скоростью и временем;
  * запуск сервера Ollama, если программа установлена, но не запущена;
  * Windows: скачивание и тихая установка самой Ollama (OllamaSetup.exe с ollama.com, запасной адрес — GitHub);
  * после скачивания ИИ-зрение сразу включается на этой модели (провайдер Ollama) — «Слепую охоту» можно запускать.

Одновременно идёт только одна задача (установка или скачивание); прогресс — в STATE, UI опрашивает /api/vision-ai/ollama.
Прерванное скачивание Ollama продолжает с того же места при следующем запуске.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

from app import hunt_ai, settings

log = logging.getLogger("ollama_setup")

DEFAULT_ROOT = "http://localhost:11434"
DEFAULT_MODEL = "auto-hunter"  # v5.6: свой ИИ программы (qwen3-vl:2b-instruct + знания), ~1,9 ГБ
INSTALLER_URLS = (
    "https://ollama.com/download/OllamaSetup.exe",
    "https://github.com/ollama/ollama/releases/latest/download/OllamaSetup.exe",
)
DOWNLOAD_PAGE = "https://ollama.com/download"

# Vision-модели, которые умеют смотреть на фото (размеры — примерные, по библиотеке Ollama)
MODELS: tuple[dict, ...] = (
    {"id": "auto-hunter", "label": "🎯 Авто-Охотник — свой ИИ программы", "size_gb": 1.9, "ram_gb": 4,
     "note": "маленький (в 3 раза легче 8B), знает архивные бренды, цены и народные названия, сам ищет цену и похожие "
             "вещи в интернете; идёт даже на слабом ПК без видеокарты", "custom": True,
     "base": "qwen3-vl:2b-instruct"},
    {"id": "qwen3-vl:8b", "label": "Qwen3-VL 8B — лучший выбор", "size_gb": 6.1, "ram_gb": 12,
     "note": "точнее всех читает бирки и логотипы; нужна видеокарта 8 ГБ или 16 ГБ ОЗУ"},
    {"id": "qwen3-vl:4b", "label": "Qwen3-VL 4B — для слабых ПК", "size_gb": 3.3, "ram_gb": 8,
     "note": "в 2 раза легче, чуть слабее на мелком тексте бирок; хватит 8 ГБ ОЗУ"},
    {"id": "qwen2.5vl:7b", "label": "Qwen2.5-VL 7B — проверенная", "size_gb": 6.0, "ram_gb": 12,
     "note": "предыдущее поколение, стабильный JSON-ответ"},
    {"id": "gemma3:4b", "label": "Gemma 3 4B — запасная", "size_gb": 3.3, "ram_gb": 8,
     "note": "от Google, быстрая, хуже читает кириллицу на бирках"},
)
_MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._\-/]{0,80}(?::[a-z0-9._\-]{1,40})?$")

_LOCK = threading.Lock()
_CANCEL = threading.Event()
_THREAD: list[threading.Thread | None] = [None]
STATE: dict = {
    "phase": "idle",  # idle | installer | installing | starting | pulling | done | error | cancelled
    "model": "",
    "status": "",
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
ACTIVE_PHASES = ("installer", "installing", "starting", "pulling")


# ---------------------------------------------------------------------------
# Окружение: адрес сервера, установленная программа, память ПК
# ---------------------------------------------------------------------------
def ollama_root(cfg: dict | None = None) -> str:
    """Адрес сервера Ollama: из настроек ИИ-зрения (если там Ollama), иначе localhost:11434."""
    cfg = cfg if cfg is not None else settings.load_settings()
    base = str(cfg.get("vision_ai_base_url") or "").strip().rstrip("/")
    if (cfg.get("vision_ai_provider") or "") == "ollama" and base.startswith("http"):
        return re.sub(r"/v1$", "", base)
    return DEFAULT_ROOT


def valid_model(name: str) -> bool:
    return bool(_MODEL_RE.match((name or "").strip().lower()))


def find_exe() -> str:
    """Путь к ollama(.exe), если программа установлена (PATH или стандартные папки установки)."""
    exe = shutil.which("ollama")
    if exe:
        return exe
    cands: list[Path] = []
    if sys.platform == "win32":
        for env in ("LOCALAPPDATA", "ProgramFiles", "ProgramW6432"):
            base = os.environ.get(env)
            if base:
                cands += [Path(base) / "Programs" / "Ollama" / "ollama.exe", Path(base) / "Ollama" / "ollama.exe"]
    else:
        cands += [Path("/usr/local/bin/ollama"), Path("/usr/bin/ollama"), Path("/opt/homebrew/bin/ollama"),
                  Path("/Applications/Ollama.app/Contents/Resources/ollama")]
    for c in cands:
        try:
            if c.is_file():
                return str(c)
        except OSError:
            continue
    return ""


def total_ram_gb() -> float | None:
    """Объём оперативной памяти ПК, ГБ (для рекомендации модели); None — не удалось узнать."""
    try:
        if sys.platform == "win32":
            import ctypes

            class _MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            ms = _MS()
            ms.dwLength = ctypes.sizeof(_MS)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):  # type: ignore[attr-defined]
                return round(ms.ullTotalPhys / 2 ** 30, 1)
            return None
        pages, size = os.sysconf("SC_PHYS_PAGES"), os.sysconf("SC_PAGE_SIZE")
        return round(pages * size / 2 ** 30, 1)
    except Exception:  # noqa: BLE001
        return None


def recommended_model(ram_gb: float | None) -> str:
    """v5.6: свой «Авто-Охотник» подходит любому ПК (от 4 ГБ ОЗУ) — рекомендуем его всегда."""
    return DEFAULT_MODEL


def server_version(root: str, timeout: float = 2.0) -> str | None:
    try:
        r = requests.get(f"{root}/api/version", timeout=timeout)
        if r.status_code == 200:
            return str((r.json() or {}).get("version") or "?")
    except Exception:  # noqa: BLE001
        return None
    return None


def local_models(root: str, timeout: float = 4.0) -> list[dict]:
    """Скачанные модели: [{name, size_gb}]."""
    try:
        r = requests.get(f"{root}/api/tags", timeout=timeout)
        if r.status_code != 200:
            return []
        out = []
        for m in (r.json() or {}).get("models") or []:
            name = str(m.get("name") or m.get("model") or "")
            if name:
                out.append({"name": name, "size_gb": round(float(m.get("size") or 0) / 1e9, 1)})
        return out
    except Exception:  # noqa: BLE001
        return []


def _same_model(a: str, b: str) -> bool:
    """«qwen3-vl» = «qwen3-vl:latest»; сравнение без регистра."""
    def norm(x: str) -> str:
        x = (x or "").strip().lower()
        return x if ":" in x else x + ":latest"
    return norm(a) == norm(b)


def has_model(names: list[str], model: str) -> bool:
    return any(_same_model(n, model) for n in names)


def status(cfg: dict | None = None) -> dict:
    cfg = cfg if cfg is not None else settings.load_settings()
    root = ollama_root(cfg)
    ver = server_version(root)
    models = local_models(root) if ver else []
    names = [m["name"] for m in models]
    exe = find_exe()
    ram = total_ram_gb()
    current = str(cfg.get("vision_ai_model") or "") if (cfg.get("vision_ai_provider") or "") == "ollama" else ""
    catalog = [{**m, "installed": has_model(names, m["id"]), "fits": ram is None or ram >= m["ram_gb"] - 0.5}
               for m in MODELS]
    hunter_ok = has_model(names, hunt_ai.HUNTER_MODEL)
    hunter = {"model": hunt_ai.HUNTER_MODEL, "base": hunt_ai.HUNTER_BASE, "installed": hunter_ok,
              "base_installed": has_model(names, hunt_ai.HUNTER_BASE),
              "up_to_date": hunter_ok and str(cfg.get("hunter_model_sig") or "") == hunt_ai.model_signature(),
              "web": bool(cfg.get("hunt_ai_web", True))}
    for m in catalog:
        if m.get("custom"):
            m["needs_update"] = hunter_ok and not hunter["up_to_date"]
    with _LOCK:
        job = dict(STATE)
    ready = bool(ver) and bool(current) and has_model(names, current) and bool(cfg.get("vision_ai_enabled"))
    return {
        "os": sys.platform,
        "root": root,
        "running": bool(ver),
        "version": ver or "",
        "installed": bool(ver) or bool(exe),
        "exe": exe,
        "can_auto_install": sys.platform == "win32",
        "download_page": DOWNLOAD_PAGE,
        "models": models,
        "catalog": catalog,
        "ram_gb": ram,
        "recommended": recommended_model(ram),
        "current_model": current,
        "provider": cfg.get("vision_ai_provider") or "",
        "vision_enabled": bool(cfg.get("vision_ai_enabled")),
        "ready": ready,
        "hunter": hunter,
        "job": job,
    }


def blind_ready(cfg: dict) -> tuple[bool, str]:
    """
    Готова ли модель для «Слепой охоты». Для облачных провайдеров — только «настроено»; для Ollama ещё и
    сервер запущен, и модель скачана (иначе каждый лот падал бы с ошибкой «model not found»).
    """
    from app import vision_ai

    if not vision_ai.configured(cfg):
        return False, ("нужен ИИ — Настройки → 👁️ ИИ-зрение → 📥 Скачать встроенный ИИ (без Ollama, ~1,6 ГБ) "
                       "или подключите облако")
    provider = cfg.get("vision_ai_provider") or ""
    if provider == "builtin":
        from app import local_ai

        return local_ai.ready_check(cfg)
    if provider != "ollama":
        return True, ""
    root = ollama_root(cfg)
    if not server_version(root):
        if find_exe():
            return False, "Ollama установлена, но не запущена — Настройки → 👁️ ИИ-зрение → ▶ Запустить Ollama"
        return False, "Ollama не установлена — Настройки → 👁️ ИИ-зрение → 📥 Установить Ollama и модель"
    model = str(cfg.get("vision_ai_model") or "")
    if not has_model([m["name"] for m in local_models(root)], model):
        return False, f"модель {model} ещё не скачана — Настройки → 👁️ ИИ-зрение → 📥 Скачать модель"
    return True, ""


# ---------------------------------------------------------------------------
# Фоновые задачи
# ---------------------------------------------------------------------------
def _set(**kw) -> None:
    with _LOCK:
        STATE.update(kw)


def _busy() -> bool:
    t = _THREAD[0]
    return bool(t and t.is_alive())


def _start(target, *args) -> dict:
    with _LOCK:
        if _THREAD[0] is not None and _THREAD[0].is_alive():
            return {"ok": False, "error": "Уже идёт скачивание/установка — дождитесь окончания или отмените"}
        _CANCEL.clear()
        STATE.update(phase="starting", status="подготовка…", completed=0, total=0, pct=0, speed_bps=0, eta_sec=None,
                     error="", message="", started_at=time.time(), finished_at=0.0, applied=False)
        t = threading.Thread(target=_run_guarded, args=(target, *args), name="ollama-setup", daemon=True)
        _THREAD[0] = t
        t.start()
    return {"ok": True}


def _run_guarded(target, *args) -> None:
    try:
        target(*args)
    except _Cancelled:
        _set(phase="cancelled", status="отменено", finished_at=time.time(), eta_sec=None, speed_bps=0)
    except Exception as e:  # noqa: BLE001
        log.warning("Модель ИИ-зрения: %s", e)
        _set(phase="error", error=str(e)[:300], status="ошибка", finished_at=time.time(), eta_sec=None, speed_bps=0)


class _Cancelled(Exception):
    pass


def cancel() -> dict:
    if not _busy():
        return {"ok": False, "error": "Сейчас ничего не скачивается"}
    _CANCEL.set()
    return {"ok": True}


def _check_cancel() -> None:
    if _CANCEL.is_set():
        raise _Cancelled()


def _launch_server(exe: str) -> None:
    kw: dict = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "stdin": subprocess.DEVNULL}
    if sys.platform == "win32":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    else:
        kw["start_new_session"] = True
    subprocess.Popen([exe, "serve"], **kw)  # noqa: S603 — путь к установленной Ollama


def ensure_server(root: str, wait_sec: float = 25.0) -> str:
    """Сервер Ollama запущен? Если нет, но программа установлена, — запускаем и ждём. Возвращает версию."""
    ver = server_version(root)
    if ver:
        return ver
    exe = find_exe()
    if not exe:
        raise RuntimeError("Ollama не установлена. Нажмите «📥 Установить Ollama и модель» "
                           f"или скачайте её с {DOWNLOAD_PAGE}")
    _set(phase="starting", status="запускаю Ollama…")
    _launch_server(exe)
    t_end = time.time() + wait_sec
    while time.time() < t_end:
        _check_cancel()
        time.sleep(1.0)
        ver = server_version(root)
        if ver:
            return ver
    raise RuntimeError("Ollama не отвечает после запуска — запустите её вручную из меню «Пуск» и повторите")


def start_server_job() -> dict:
    root = ollama_root()

    def job() -> None:
        ver = ensure_server(root)
        _set(phase="done", status=f"Ollama {ver} запущена", message=f"Ollama {ver} запущена", finished_at=time.time())

    return _start(job)


def apply_model(model: str, root: str | None = None) -> dict:
    """Включить ИИ-зрение на этой модели Ollama (после скачивания или если модель уже есть)."""
    return settings.save_settings({"vision_ai_enabled": True, "vision_ai_provider": "ollama",
                                   "vision_ai_base_url": root or ollama_root(), "vision_ai_model": model})


def _create_hunter(root: str) -> None:
    """
    v5.6 🎯 «Авто-Охотник»: своя модель поверх скачанной qwen3-vl:2b-instruct — знания программы зашиваются в
    системную подсказку (POST /api/create). Секунды, без скачивания. Старые Ollama (< 0.5) — через Modelfile.
    """
    _set(phase="pulling", model=hunt_ai.HUNTER_MODEL, status="собираю «Авто-Охотника»: зашиваю знания…",
         eta_sec=None, speed_bps=0)
    payload = hunt_ai.create_payload()
    err = ""
    with requests.post(f"{root}/api/create", json=payload, stream=True, timeout=(10, 600)) as r:
        if r.status_code >= 400:
            err = f"HTTP {r.status_code}: {r.text[:200]}"
        else:
            for raw in r.iter_lines(decode_unicode=False):
                _check_cancel()
                if not raw:
                    continue
                try:
                    ev = json.loads(raw)
                except ValueError:
                    continue
                if ev.get("error"):
                    err = str(ev["error"])[:300]
                    break
                st = str(ev.get("status") or "")
                if st:
                    _set(status=f"«Авто-Охотник»: {st[:80]}")
    if err:
        # Ollama < 0.5 не знает полей from/system — собираем по-старому, из текста Modelfile
        r2 = requests.post(f"{root}/api/create", json={"name": hunt_ai.HUNTER_MODEL, "modelfile": hunt_ai.modelfile(),
                                                        "stream": False}, timeout=(10, 600))
        if r2.status_code >= 400 or '"error"' in (r2.text or "")[:300]:
            raise RuntimeError(f"не удалось собрать «Авто-Охотника»: {err} / {r2.text[:160]}")
    if not has_model([m["name"] for m in local_models(root)], hunt_ai.HUNTER_MODEL):
        raise RuntimeError("Ollama не создала модель «auto-hunter» — обновите Ollama (ollama.com/download) и повторите")
    settings.save_settings({"hunter_model_sig": hunt_ai.model_signature()})


def _pull(model: str, root: str, apply: bool) -> None:
    if hunt_ai.is_hunter_model(model):
        # свой ИИ: скачать основу (если ещё нет) → собрать «Авто-Охотника» со знаниями программы
        ensure_server(root)
        if not has_model([m["name"] for m in local_models(root)], hunt_ai.HUNTER_BASE):
            _pull_raw(hunt_ai.HUNTER_BASE, root)
        _create_hunter(root)
        model = hunt_ai.HUNTER_MODEL
        applied = False
        if apply:
            apply_model(model, root)
            applied = True
        _set(phase="done", model=model, pct=100, status="готово", eta_sec=None, speed_bps=0, finished_at=time.time(),
             applied=applied, message=("«Авто-Охотник» готов" + (": ИИ-зрение и 👁 Слепая охота работают на нём, "
                                                                 "цены и похожие вещи он ищет в интернете"
                                                                 if applied else "")))
        return
    _pull_raw(model, root)
    applied = False
    if apply:
        apply_model(model, root)
        applied = True
    _set(phase="done", pct=100, status="готово", eta_sec=None, speed_bps=0, finished_at=time.time(), applied=applied,
         message=(f"Модель {model} скачана" + (" и включена: ИИ-зрение → Ollama. Можно запускать 👁 Слепую охоту"
                                               if applied else "")))


def _pull_raw(model: str, root: str) -> None:
    """Скачивание модели из библиотеки Ollama с прогрессом (POST /api/pull, поток NDJSON)."""
    ver = ensure_server(root)
    _set(phase="pulling", model=model, status=f"Ollama {ver}: запрашиваю модель…")
    layers: dict[str, tuple[int, int]] = {}
    last_t, last_done, speed = time.time(), 0, 0.0
    success = False
    with requests.post(f"{root}/api/pull", json={"model": model, "stream": True}, stream=True,
                       timeout=(10, 600)) as r:
        if r.status_code >= 400:
            raise RuntimeError(f"Ollama ответила HTTP {r.status_code}: {r.text[:200]}")
        for raw in r.iter_lines(decode_unicode=False):
            _check_cancel()
            if not raw:
                continue
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            if ev.get("error"):
                err = str(ev["error"])
                if "file does not exist" in err or "not found" in err:
                    err = f"модели «{model}» нет в библиотеке Ollama (проверьте название) — {err}"
                raise RuntimeError(err[:300])
            st = str(ev.get("status") or "")
            dg = ev.get("digest")
            if dg and ev.get("total"):
                layers[dg] = (int(ev.get("completed") or 0), int(ev["total"]))
            done = sum(c for c, _ in layers.values())
            total = sum(t for _, t in layers.values())
            now = time.time()
            if now - last_t >= 1.0:
                inst = max(0.0, (done - last_done) / (now - last_t))
                speed = inst if speed <= 0 else speed * 0.7 + inst * 0.3
                last_t, last_done = now, done
            eta = int((total - done) / speed) if speed > 0 and total > done else None
            nice = {"pulling manifest": "получаю список файлов модели…", "verifying sha256 digest": "проверяю файлы…",
                    "writing manifest": "сохраняю модель…", "removing any unused layers": "убираю лишнее…",
                    "success": "готово"}.get(st, "скачиваю…" if st.startswith("pulling") else st)
            _set(status=nice, completed=done, total=total, pct=int(done * 100 / total) if total else 0,
                 speed_bps=int(speed), eta_sec=eta)
            if st == "success":
                success = True
                break
    _check_cancel()
    if not success and not has_model([m["name"] for m in local_models(root)], model):
        raise RuntimeError("скачивание оборвалось — нажмите «Скачать» ещё раз, Ollama продолжит с того же места")


def start_pull(model: str, apply: bool = True) -> dict:
    model = (model or "").strip().lower() or DEFAULT_MODEL
    if not valid_model(model):
        return {"ok": False, "error": f"Непонятное название модели: «{model[:60]}»"}
    root = ollama_root()
    _set(model=model)
    return _start(_pull, model, root, apply)


def _download_installer(dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    last_err = ""
    for url in INSTALLER_URLS:
        _check_cancel()
        tmp = dest.with_suffix(".part")
        try:
            _set(phase="installer", status="скачиваю установщик Ollama…", completed=0, total=0, pct=0)
            with requests.get(url, stream=True, timeout=(15, 120), allow_redirects=True) as r:
                if r.status_code >= 400:
                    last_err = f"HTTP {r.status_code} ({url})"
                    continue
                total = int(r.headers.get("content-length") or 0)
                done, t0, last_t, last_done, speed = 0, time.time(), time.time(), 0, 0.0
                with open(tmp, "wb") as fh:
                    for chunk in r.iter_content(chunk_size=1 << 20):
                        _check_cancel()
                        if not chunk:
                            continue
                        fh.write(chunk)
                        done += len(chunk)
                        now = time.time()
                        if now - last_t >= 1.0:
                            inst = (done - last_done) / (now - last_t)
                            speed = inst if speed <= 0 else speed * 0.7 + inst * 0.3
                            last_t, last_done = now, done
                        _set(completed=done, total=total, pct=int(done * 100 / total) if total else 0,
                             speed_bps=int(speed), eta_sec=int((total - done) / speed) if speed > 0 and total else None)
                if total and done < total:
                    last_err = "установщик скачался не полностью"
                    continue
                os.replace(tmp, dest)
                log.info("Установщик Ollama скачан за %.0f с (%s)", time.time() - t0, url)
                return dest
        except _Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {str(e)[:160]}"
            continue
    raise RuntimeError(f"Не удалось скачать установщик Ollama ({last_err}). Скачайте вручную: {DOWNLOAD_PAGE}")


def _install_and_pull(model: str, apply: bool) -> None:
    if sys.platform != "win32":
        raise RuntimeError(f"Автоустановка Ollama — только для Windows. Установите Ollama: {DOWNLOAD_PAGE}")
    if not find_exe() and not server_version(DEFAULT_ROOT):
        from app.config import DATA_DIR

        exe = _download_installer(Path(DATA_DIR) / "downloads" / "OllamaSetup.exe")
        _set(phase="installing", status="устанавливаю Ollama (1–3 минуты)…", pct=0, eta_sec=None, speed_bps=0)
        # Inno Setup: тихая установка в профиль пользователя, без перезагрузки
        proc = subprocess.run([str(exe), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-"],  # noqa: S603
                              timeout=900, check=False)
        if proc.returncode not in (0, None):
            raise RuntimeError(f"установщик Ollama завершился с кодом {proc.returncode} — запустите {exe} вручную")
        t_end = time.time() + 60
        while not find_exe() and time.time() < t_end:
            _check_cancel()
            time.sleep(2)
        try:
            exe.unlink()
        except OSError:
            pass
    _pull(model, ollama_root(), apply)


def start_install(model: str, apply: bool = True) -> dict:
    model = (model or "").strip().lower() or DEFAULT_MODEL
    if not valid_model(model):
        return {"ok": False, "error": f"Непонятное название модели: «{model[:60]}»"}
    if sys.platform != "win32":
        return {"ok": False, "error": f"Автоустановка — только для Windows. Установите Ollama: {DOWNLOAD_PAGE}"}
    _set(model=model)
    return _start(_install_and_pull, model, apply)
