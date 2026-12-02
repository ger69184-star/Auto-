"""
Настройки приложения (runtime).
Хранятся в data/settings.json, управляются из UI (вкладка «Настройки»).
Никаких демо-потоков и регистраций — только реальная работа с Avito.
"""
import json
import os

from app.config import DATA_DIR, DEFAULT_REGION, MAX_PAGES, normalize_region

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
        "region": normalize_region(os.getenv("AVITO_REGION", DEFAULT_REGION)),
        "max_pages": int(os.getenv("AVITO_MAX_PAGES", str(MAX_PAGES))),
        "delay_min": float(os.getenv("AVITO_DELAY_MIN", "1.5")),
        "delay_max": float(os.getenv("AVITO_DELAY_MAX", "3.5")),
        "max_retries": int(os.getenv("AVITO_MAX_RETRIES", "2")),
        # engine_mode: "auto" (Chrome TLS -> при блоке браузер Edge/Chrome),
        #              "browser" (всегда через реальный браузер),
        #              "http" (только Chrome TLS)
        "engine_mode": os.getenv("AVITO_ENGINE", "auto"),
        "proxies": _env_proxies(),
        # Авто-скан по расписанию по умолчанию ВЫКЛЮЧЕН, чтобы не спамить без ведома пользователя
        "auto_scan": os.getenv("AUTO_SCAN", "0") == "1",
        "scan_interval_min": int(os.getenv("SCAN_INTERVAL_MIN", "15")),
        "strict_junk_filter": True,
    }


def _normalize(s: dict) -> dict:
    s["region"] = normalize_region(s.get("region"))
    s["max_pages"] = max(1, min(10, int(s.get("max_pages", 2))))
    s["max_retries"] = max(1, min(5, int(s.get("max_retries", 2))))
    s["delay_min"] = max(0.5, float(s.get("delay_min", 1.5)))
    s["delay_max"] = max(s["delay_min"], float(s.get("delay_max", 3.5)))
    s["scan_interval_min"] = max(2, int(s.get("scan_interval_min", 15)))
    s["auto_scan"] = bool(s.get("auto_scan", False))
    s["strict_junk_filter"] = bool(s.get("strict_junk_filter", True))
    mode = str(s.get("engine_mode") or "auto").lower()
    if mode not in ("auto", "browser", "http"):
        mode = "auto"
    s["engine_mode"] = mode

    proxies = s.get("proxies") or []
    if isinstance(proxies, str):
        proxies = [p.strip() for p in proxies.splitlines() if p.strip()]
    elif isinstance(proxies, list):
        proxies = [str(p).strip() for p in proxies if str(p).strip()]
    s["proxies"] = proxies
    return s


def load_settings() -> dict:
    s = defaults()
    if SETTINGS_PATH.exists():
        try:
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            # обратная совместимость со старым use_playwright
            if saved.get("use_playwright") and "engine_mode" not in saved:
                s["engine_mode"] = "browser"
            for k in s:
                if k in saved:
                    s[k] = saved[k]
        except Exception:
            pass
    return _normalize(s)


def save_settings(data: dict) -> dict:
    s = load_settings()
    for k in (
        "region", "max_pages", "delay_min", "delay_max", "max_retries",
        "engine_mode", "proxies", "auto_scan", "scan_interval_min", "strict_junk_filter",
    ):
        if k in data:
            s[k] = data[k]
    s = _normalize(s)
    SETTINGS_PATH.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    return s
