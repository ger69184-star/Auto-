"""
Локальные настройки приложения (data/settings.json).
Без регистрации и облачных аккаунтов.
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
        "delay_min": float(os.getenv("AVITO_DELAY_MIN", "1.4")),
        "delay_max": float(os.getenv("AVITO_DELAY_MAX", "3.2")),
        "max_retries": int(os.getenv("AVITO_MAX_RETRIES", "2")),
        "engine_mode": os.getenv("AVITO_ENGINE", "auto"),  # auto | browser | http
        "proxies": _env_proxies(),
        "auto_scan": os.getenv("AUTO_SCAN", "0") == "1",
        "scan_interval_min": int(os.getenv("SCAN_INTERVAL_MIN", "15")),
        "strict_junk_filter": True,
        "expand_cyrillic_brands": False,
        "commission_pct": 7.0,
        "blocked_sellers": [],
    }


def _normalize(s: dict) -> dict:
    s["region"] = normalize_region(s.get("region"))
    s["max_pages"] = max(1, min(10, int(s.get("max_pages", 2))))
    s["max_retries"] = max(1, min(5, int(s.get("max_retries", 2))))
    s["delay_min"] = max(0.5, float(s.get("delay_min", 1.4)))
    s["delay_max"] = max(s["delay_min"], float(s.get("delay_max", 3.2)))
    s["scan_interval_min"] = max(2, int(s.get("scan_interval_min", 15)))
    s["auto_scan"] = bool(s.get("auto_scan", False))
    s["strict_junk_filter"] = bool(s.get("strict_junk_filter", True))
    s["expand_cyrillic_brands"] = bool(s.get("expand_cyrillic_brands", False))
    s["commission_pct"] = max(0.0, min(50.0, float(s.get("commission_pct", 7.0))))

    mode = str(s.get("engine_mode") or "auto").lower()
    if mode not in ("auto", "browser", "http"):
        mode = "auto"
    s["engine_mode"] = mode

    for list_key in ("proxies", "blocked_sellers"):
        val = s.get(list_key) or []
        if isinstance(val, str):
            val = [x.strip() for x in val.splitlines() if x.strip()]
        elif isinstance(val, list):
            val = [str(x).strip() for x in val if str(x).strip()]
        s[list_key] = val

    return s


def load_settings() -> dict:
    s = defaults()
    if SETTINGS_PATH.exists():
        try:
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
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
    allowed_keys = (
        "region", "max_pages", "delay_min", "delay_max", "max_retries",
        "engine_mode", "proxies", "auto_scan", "scan_interval_min",
        "strict_junk_filter", "expand_cyrillic_brands", "commission_pct",
        "blocked_sellers",
    )
    for k in allowed_keys:
        if k in data:
            s[k] = data[k]
    s = _normalize(s)
    SETTINGS_PATH.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    return s
