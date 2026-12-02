"""
Настройки приложения (runtime).
Хранятся в data/settings.json, управляются из UI (вкладка «Настройки»).
При первом запуске подхватываются значения из переменных окружения.
Никакой регистрации/аккаунтов — всё локально.
"""
import json
import os
from pathlib import Path

from app.config import DATA_DIR, DEFAULT_REGION, MAX_PAGES, USE_PLAYWRIGHT

SETTINGS_PATH = DATA_DIR / "settings.json"


def _env_proxies() -> list[str]:
    raw = os.getenv("AVITO_PROXIES", "")
    proxies = [p.strip() for p in raw.split(",") if p.strip()]
    single = os.getenv("AVITO_PROXY", "").strip()
    if single:
        proxies.append(single)
    return proxies


def defaults() -> dict:
    return {
        "region": os.getenv("AVITO_REGION", DEFAULT_REGION),
        "max_pages": int(os.getenv("AVITO_MAX_PAGES", MAX_PAGES)),
        "delay_min": float(os.getenv("AVITO_DELAY_MIN", "2.0")),
        "delay_max": float(os.getenv("AVITO_DELAY_MAX", "5.0")),
        "max_retries": int(os.getenv("AVITO_MAX_RETRIES", "3")),
        "use_playwright": USE_PLAYWRIGHT,
        "proxies": _env_proxies(),
        # авто-скан и «живой» режим
        "auto_scan": os.getenv("AUTO_SCAN", "1") == "1",
        "scan_interval_min": int(os.getenv("SCAN_INTERVAL_MIN", "5")),
        "demo_stream": os.getenv("DEMO_STREAM", "1") == "1",
    }


def load_settings() -> dict:
    s = defaults()
    if SETTINGS_PATH.exists():
        try:
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            for k, v in saved.items():
                if k in s:
                    s[k] = v
        except Exception:
            pass
    # нормализация
    s["max_pages"] = max(1, int(s.get("max_pages", 2)))
    s["max_retries"] = max(1, int(s.get("max_retries", 3)))
    s["delay_min"] = float(s.get("delay_min", 2.0))
    s["delay_max"] = max(s["delay_min"], float(s.get("delay_max", 5.0)))
    s["scan_interval_min"] = max(1, int(s.get("scan_interval_min", 5)))
    s["auto_scan"] = bool(s.get("auto_scan", True))
    s["demo_stream"] = bool(s.get("demo_stream", True))
    if isinstance(s.get("proxies"), str):
        s["proxies"] = [p.strip() for p in s["proxies"].split(",") if p.strip()]
    return s


def save_settings(data: dict) -> dict:
    s = load_settings()
    # берём только известные ключи
    for k in ("region", "max_pages", "delay_min", "delay_max",
             "max_retries", "use_playwright", "proxies",
             "auto_scan", "scan_interval_min", "demo_stream"):
        if k in data:
            s[k] = data[k]
    s["max_pages"] = max(1, int(s["max_pages"]))
    s["max_retries"] = max(1, int(s["max_retries"]))
    s["delay_min"] = float(s["delay_min"])
    s["delay_max"] = max(s["delay_min"], float(s["delay_max"]))
    s["scan_interval_min"] = max(1, int(s["scan_interval_min"]))
    s["auto_scan"] = bool(s["auto_scan"])
    s["demo_stream"] = bool(s["demo_stream"])
    if isinstance(s["proxies"], str):
        s["proxies"] = [p.strip() for p in s["proxies"].splitlines() if p.strip()]
    elif isinstance(s["proxies"], list):
        s["proxies"] = [str(p).strip() for p in s["proxies"] if str(p).strip()]
    SETTINGS_PATH.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    return s
