"""
Локальные настройки приложения (data/settings.json).
Без регистрации и облачных аккаунтов.
"""
import json
import os
import pickle
import threading

from app.config import BLIND_HUNT_MAX_PRICE, BLIND_HUNT_QUERIES
from app.config import DEFAULT_PACKAGING_COST, DEFAULT_PVZ_COST, HUNTER_DEFAULTS, HUNTER_LIMITS
from app.config import ALL_SOURCES, DATA_DIR, DEFAULT_REGION, MAX_PAGES, SOURCES, normalize_region, normalize_sources

SETTINGS_PATH = DATA_DIR / "settings.json"

# v4.3: готовые профили «скорость ↔ безопасность» подбора лотов. «balanced» — рекомендуемый по умолчанию:
# ~1 запрос/с на площадку суммарно (2 потока × пауза 1.3–2.8 с) — антибот Avito почти не срабатывает,
# а скан 2 страниц × 3 площадок укладывается в 40–70 с. Ручные значения — профиль «custom».
SPEED_PROFILES = {
    "safe": {
        "label": "🛡️ Бережный — минимум капч (медленно, 1 поток)",
        "delay_min": 2.4, "delay_max": 4.8, "parallel_per_site": 1, "max_pages": 2, "deep_fetch_limit": 6,
        "sniper_interval_sec": 90, "photo_check_limit": 16, "extra_pages": 4,
    },
    "balanced": {
        "label": "⚖️ Сбалансированный — рекомендуется",
        "delay_min": 1.3, "delay_max": 2.8, "parallel_per_site": 2, "max_pages": 3, "deep_fetch_limit": 10,
        "sniper_interval_sec": 60, "photo_check_limit": 24, "extra_pages": 14,
    },
    "fast": {
        "label": "⚡ Быстрый — больше лотов, выше риск капчи",
        "delay_min": 0.9, "delay_max": 2.0, "parallel_per_site": 2, "max_pages": 4, "deep_fetch_limit": 14,
        "sniper_interval_sec": 40, "photo_check_limit": 32, "extra_pages": 24,
    },
}
SPEED_KEYS = ("delay_min", "delay_max", "parallel_per_site", "max_pages", "deep_fetch_limit", "sniper_interval_sec",
              "photo_check_limit", "extra_pages")
DEFAULT_SPEED_PROFILE = "balanced"

# v4.3: 👁️ ИИ-зрение — пресеты подключения (OpenAI-совместимый API или локальная Ollama)
VISION_PRESETS = {
    # v5.8 🧠 встроенный ИИ: программа сама скачивает движок llama.cpp и модель (~1,6 ГБ) — Ollama не нужна
    "builtin": {"label": "Встроенный ИИ — без Ollama и без установки", "base_url": "http://127.0.0.1:9931",
                "model": "auto-hunter"},
    "ollama": {"label": "Ollama на этом ПК (бесплатно, офлайн)", "base_url": "http://localhost:11434", "model": "auto-hunter"},
    "proxyapi": {"label": "ProxyAPI.ru (оплата в рублях)", "base_url": "https://api.proxyapi.ru/openai/v1", "model": "gpt-4.1-mini"},
    "openrouter": {"label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "model": "google/gemini-2.5-flash"},
    "custom": {"label": "Свой OpenAI-совместимый сервер", "base_url": "", "model": ""},
}



SETTINGS_REV = 53  # v5.3: версия схемы настроек (миграции в _migrate)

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
        # v3.0: площадки и «Весь жир»
        "sources_enabled": list(ALL_SOURCES),
        "ship_cost_avito": SOURCES["avito"]["ship_cost"],
        "ship_cost_youla": SOURCES["youla"]["ship_cost"],
        "ship_cost_meshok": SOURCES["meshok"]["ship_cost"],
        "fat_min_profit": 4000,
        "fat_min_roi": 40,
        "hide_high_fake": False,
        # v3.5: полная экономика сделки, сезонность, проверка фото
        "pvz_cost": DEFAULT_PVZ_COST,
        "packaging_cost": DEFAULT_PACKAGING_COST,
        "season_enabled": True,
        "photo_check_scan": True,
        # v3.6: 🤖 ИИ-антиреплика (локально, без внешних API); строгость max = максимальная осознанность
        "replica_ai_enabled": True,
        "replica_ai_strictness": "max",
        "replica_ai_drop": True,
        # v4.4: отсев перекупов/магазинов и режим загрузки как в 4.1 (основной профиль Avito, гостевой — по желанию)
        "hide_resellers": True,
        # v4.0: двухступенчатый парсинг, синонимы, снайпер, Telegram, размер, бюджет выкупа
        # v4.5: «народные» запросы («кофта с компасом») по умолчанию выключены — они съедали страницы основного
        # запроса и приносили вещи без бренда; как в 3.x, основной запрос сканируется на всю глубину
        "folk_queries": False,
        "default_min_price": 300,  # v5.9: пол цены, если «Цена от» не задана (0 = без пола; явная «Цена от» — любая)
        "smart_price_cap": True,  # v4.5: потолок цены в запросе ≈ 1.6× рынка бренда — на странице только потенциальные сделки
        "settings_rev": SETTINGS_REV,
        # v5.0: 🎯 Smart Hunter — веса 5-этапного алгоритма (config.HUNTER_DEFAULTS)
        **HUNTER_DEFAULTS,
        "deep_fetch": True,
        "browser_block_media": True,  # v4.1: не грузить картинки/шрифты в браузере при скане
        "deep_fetch_limit": 8,
        "sniper_enabled": False,
        "sniper_interval_sec": 45,
        "sniper_night_mode": True,  # v4.2: 00:00–08:00 — интервал 240–420 с
        "sniper_queries": "",
        "sniper_max_price": 1500,
        "sniper_only_delivery": True,
        "tg_enabled": False,
        "tg_token": "",
        "tg_chat_id": "",
        "tg_min_profit": 2000,
        "tg_only_green": True,
        "my_size": "",
        "my_shoe_size": "",
        "buy_budget": 5000,
        "my_city": "",  # v4.1: лоты в моём городе — забираю сам, без ПВЗ/пересылки
        # v4.3: профиль скорости/безопасности и параметры, которые он задаёт
        "speed_profile": DEFAULT_SPEED_PROFILE,
        "parallel_per_site": 2,
        "photo_check_limit": 24,
        "extra_pages": 14,  # v5.1 ⛏ дожим
        # v4.3: 👁️ зрение — осмотр всех фото кандидатов (локально) и ИИ-зрение (vision-модель)
        "vision_local": True,
        "vision_ai_enabled": False,
        "vision_ai_provider": "builtin",  # v5.8: по умолчанию встроенный ИИ (Ollama не нужна)
        "vision_ai_base_url": VISION_PRESETS["builtin"]["base_url"],
        "vision_ai_model": VISION_PRESETS["builtin"]["model"],
        "local_ai_backend": "cpu",  # v5.8 🧠 ускорение встроенного ИИ: cpu (любой ПК) | gpu (Vulkan, Windows x64)
        "local_ai_model": "2b",  # v5.9 🧠 модель встроенного ИИ: 2b (быстрая, ~1,6 ГБ) | 4b (умнее, ~3 ГБ)
        "vision_ai_key": "",
        "vision_ai_auto": 5,  # v5.2: 3 → 5 лотов на скан
        "vision_ai_photos": 6,  # v5.2: 4 → 6 (бирки, швы и фурнитура чаще попадают в выборку)
        "vision_ai_second_pass": True,  # v5.2: «не видно деталей» → второй заход с оставшимися фото
        "vision_ai_hide": True,  # v5.2: скрывать лоты, где ИИ-зрение увидело другой бренд / другую вещь
        # v5.2 🧾 достоверность: минимум фото и порог доверия (1 фото / приманка ценой / противоречия → скрыть)
        "cred_enabled": True,
        "min_photos": 2,
        "cred_min_score": 45,
        # v5.3 📉 трекер снижения цены: порог события, Telegram-алерт, сколько часов лот держится наверху ленты
        "price_drop_pct": 10,
        "price_drop_tg": True,
        "price_drop_top_hours": 24,
        # v5.3 🔥 пик-тайм снайпера: Пт 16:00 – Вс 23:59 — 30–45 с, будни днём — 180–300 с
        "sniper_peak_mode": True,
        # v5.3 👁 слепая охота (по желанию): широкие запросы без бренда + vision-модель
        "blind_hunt_enabled": False,
        "blind_queries": ", ".join(BLIND_HUNT_QUERIES),
        "blind_max_price": BLIND_HUNT_MAX_PRICE,
        "blind_vision_limit": 8,
        "blind_interval_min": 30,
        # v5.6 🎯 Авто-Охотник: свой ИИ ищет цену, бренд и похожие вещи в интернете; слепая охота и по Юле
        "hunt_ai_web": True,
        "hunter_model_sig": "",
        "blind_youla": True,
        "youla_api": True,  # поиск Юлы через её JSON-API (выкл. — только старый HTML-путь)
        # v5.7 🔀 режим поиска объявлений: v2 «Классика» / v3 «Мульти-площадки» / v5 «Smart Hunter»
        "search_mode": "v5",
        # v5.7 🧠 ИИ: вторая проверка спорных «ДА» слепой охоты (другой порядок фото) — меньше ложных находок
        "blind_double_check": True,
        # v5.10 ⏱ длительность охоты: normal / long / xlong / max (app/hunt_time.py)
        "hunt_duration": "long",
    }


def _to_int(v, default: int) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _to_float(v, default: float) -> float:
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return default


def _to_bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on", "да")
    return bool(v)


def _normalize(s: dict) -> dict:
    s["region"] = normalize_region(s.get("region"))
    s["max_pages"] = max(1, min(5, _to_int(s.get("max_pages"), 2)))  # v4.3: как в avito.py (>5 стр. — капчи)
    s["max_retries"] = max(1, min(5, _to_int(s.get("max_retries"), 2)))
    s["delay_min"] = max(0.5, _to_float(s.get("delay_min"), 1.4))
    s["delay_max"] = max(s["delay_min"], _to_float(s.get("delay_max"), 3.2))
    s["scan_interval_min"] = max(2, _to_int(s.get("scan_interval_min"), 15))
    s["auto_scan"] = _to_bool(s.get("auto_scan", False))
    s["strict_junk_filter"] = _to_bool(s.get("strict_junk_filter", True))
    s["expand_cyrillic_brands"] = _to_bool(s.get("expand_cyrillic_brands", False))
    s["commission_pct"] = max(0.0, min(50.0, _to_float(s.get("commission_pct"), 7.0)))

    s["sources_enabled"] = normalize_sources(s.get("sources_enabled"))
    for src in ALL_SOURCES:
        key = f"ship_cost_{src}"
        try:
            s[key] = max(0, min(5000, int(float(s.get(key, SOURCES[src]["ship_cost"]) or 0))))
        except (TypeError, ValueError):
            s[key] = SOURCES[src]["ship_cost"]
    try:
        s["fat_min_profit"] = max(500, min(200000, int(float(s.get("fat_min_profit", 4000) or 4000))))
    except (TypeError, ValueError):
        s["fat_min_profit"] = 4000
    try:
        s["fat_min_roi"] = max(5, min(500, int(float(s.get("fat_min_roi", 40) or 40))))
    except (TypeError, ValueError):
        s["fat_min_roi"] = 40
    s["hide_high_fake"] = _to_bool(s.get("hide_high_fake", False))
    s["pvz_cost"] = max(0, min(3000, _to_int(s.get("pvz_cost"), DEFAULT_PVZ_COST)))
    s["packaging_cost"] = max(0, min(1000, _to_int(s.get("packaging_cost"), DEFAULT_PACKAGING_COST)))
    s["season_enabled"] = _to_bool(s.get("season_enabled", True))
    s["photo_check_scan"] = _to_bool(s.get("photo_check_scan", True))
    s["replica_ai_enabled"] = _to_bool(s.get("replica_ai_enabled", True))
    strict = str(s.get("replica_ai_strictness") or "max").strip().lower()
    s["replica_ai_strictness"] = strict if strict in ("max", "high", "hunter", "normal") else "max"
    s["replica_ai_drop"] = _to_bool(s.get("replica_ai_drop", True))
    s["hide_resellers"] = _to_bool(s.get("hide_resellers", True))
    s["folk_queries"] = _to_bool(s.get("folk_queries", False))
    s["smart_price_cap"] = _to_bool(s.get("smart_price_cap", True))
    s["default_min_price"] = max(0, min(1_000_000, _to_int(s.get("default_min_price"), 300)))
    s["settings_rev"] = SETTINGS_REV
    s["deep_fetch"] = _to_bool(s.get("deep_fetch", True))
    s["browser_block_media"] = _to_bool(s.get("browser_block_media", True))
    s["deep_fetch_limit"] = max(0, min(30, _to_int(s.get("deep_fetch_limit"), 8)))
    s["sniper_enabled"] = _to_bool(s.get("sniper_enabled", False))
    s["sniper_interval_sec"] = max(30, min(600, _to_int(s.get("sniper_interval_sec"), 45)))
    s["sniper_night_mode"] = _to_bool(s.get("sniper_night_mode", True))
    sq = s.get("sniper_queries") or ""
    if isinstance(sq, list):
        sq = ", ".join(str(x).strip() for x in sq if str(x).strip())
    s["sniper_queries"] = ", ".join([p.strip() for p in str(sq).replace("\n", ",").split(",") if p.strip()][:10])
    s["sniper_max_price"] = max(0, min(1_000_000, _to_int(s.get("sniper_max_price"), 1500)))
    s["sniper_only_delivery"] = _to_bool(s.get("sniper_only_delivery", True))
    s["tg_enabled"] = _to_bool(s.get("tg_enabled", False))
    s["tg_token"] = str(s.get("tg_token") or "").strip()
    s["tg_chat_id"] = str(s.get("tg_chat_id") or "").strip()
    s["tg_min_profit"] = max(0, min(1_000_000, _to_int(s.get("tg_min_profit"), 2000)))
    s["tg_only_green"] = _to_bool(s.get("tg_only_green", True))
    s["my_size"] = str(s.get("my_size") or "").strip()[:20]
    s["my_shoe_size"] = str(s.get("my_shoe_size") or "").strip()[:20]
    s["buy_budget"] = max(0, min(10_000_000, _to_int(s.get("buy_budget"), 5000)))
    s["my_city"] = str(s.get("my_city") or "").strip()[:60]

    # v4.3: профиль скорости — выбранный пресет перезаписывает свои параметры (custom — ручные значения)
    prof = str(s.get("speed_profile") or DEFAULT_SPEED_PROFILE).strip().lower()
    s["speed_profile"] = prof if prof in SPEED_PROFILES or prof == "custom" else DEFAULT_SPEED_PROFILE
    s["parallel_per_site"] = max(1, min(2, _to_int(s.get("parallel_per_site"), 2)))
    s["photo_check_limit"] = max(0, min(60, _to_int(s.get("photo_check_limit"), 24)))
    # v5.1 ⛏ дожим: сколько доп. страниц выдачи брать за скан, пока есть время (0 — выключить)
    s["extra_pages"] = max(0, min(40, _to_int(s.get("extra_pages"), 14)))
    if s["speed_profile"] in SPEED_PROFILES:
        for k in SPEED_KEYS:
            s[k] = SPEED_PROFILES[s["speed_profile"]][k]
    s["vision_local"] = _to_bool(s.get("vision_local", True))
    s["vision_ai_enabled"] = _to_bool(s.get("vision_ai_enabled", False))
    vp = str(s.get("vision_ai_provider") or "builtin").strip().lower()
    s["vision_ai_provider"] = vp if vp in VISION_PRESETS else "custom"
    s["vision_ai_base_url"] = str(s.get("vision_ai_base_url") or "").strip().rstrip("/")[:200]
    s["vision_ai_model"] = str(s.get("vision_ai_model") or "").strip()[:120]
    if s["vision_ai_provider"] == "builtin":
        # встроенный ИИ — всегда свой «Авто-Охотник»; адрес сервера программа выбирает сама
        s["vision_ai_base_url"] = VISION_PRESETS["builtin"]["base_url"]
        s["vision_ai_model"] = VISION_PRESETS["builtin"]["model"]
    lb = str(s.get("local_ai_backend") or "cpu").strip().lower()
    s["local_ai_backend"] = lb if lb in ("cpu", "gpu") else "cpu"
    lm = str(s.get("local_ai_model") or "2b").strip().lower()
    s["local_ai_model"] = lm if lm in ("2b", "4b") else "2b"
    s["vision_ai_key"] = str(s.get("vision_ai_key") or "").strip()[:300]
    s["vision_ai_auto"] = max(0, min(15, _to_int(s.get("vision_ai_auto"), 5)))
    s["vision_ai_photos"] = max(1, min(8, _to_int(s.get("vision_ai_photos"), 6)))
    s["vision_ai_second_pass"] = _to_bool(s.get("vision_ai_second_pass", True))
    s["vision_ai_hide"] = _to_bool(s.get("vision_ai_hide", True))
    s["cred_enabled"] = _to_bool(s.get("cred_enabled", True))
    s["min_photos"] = max(1, min(5, _to_int(s.get("min_photos"), 2)))
    s["cred_min_score"] = max(0, min(90, _to_int(s.get("cred_min_score"), 45)))
    s["price_drop_pct"] = max(3, min(50, _to_int(s.get("price_drop_pct"), 10)))
    s["price_drop_tg"] = _to_bool(s.get("price_drop_tg", True))
    s["price_drop_top_hours"] = max(1, min(168, _to_int(s.get("price_drop_top_hours"), 24)))
    s["sniper_peak_mode"] = _to_bool(s.get("sniper_peak_mode", True))
    s["blind_hunt_enabled"] = _to_bool(s.get("blind_hunt_enabled", False))
    bq = s.get("blind_queries") or ""
    if isinstance(bq, list):
        bq = ", ".join(str(x).strip() for x in bq if str(x).strip())
    bq_parts = [p.strip() for p in str(bq).replace("\n", ",").replace(";", ",").split(",") if p.strip()][:6]
    s["blind_queries"] = ", ".join(bq_parts) or ", ".join(BLIND_HUNT_QUERIES)
    s["blind_max_price"] = max(100, min(1_000_000, _to_int(s.get("blind_max_price"), BLIND_HUNT_MAX_PRICE)))
    s["blind_vision_limit"] = max(1, min(20, _to_int(s.get("blind_vision_limit"), 8)))
    s["blind_interval_min"] = max(10, min(720, _to_int(s.get("blind_interval_min"), 30)))
    s["hunt_ai_web"] = _to_bool(s.get("hunt_ai_web", True))
    s["blind_youla"] = _to_bool(s.get("blind_youla", True))
    s["youla_api"] = _to_bool(s.get("youla_api", True))
    from app import search_modes

    s["search_mode"] = search_modes.normalize(s.get("search_mode"))
    s["blind_double_check"] = _to_bool(s.get("blind_double_check", True))
    from app import hunt_time

    s["hunt_duration"] = hunt_time.normalize(s.get("hunt_duration"))
    s["hunter_model_sig"] = str(s.get("hunter_model_sig") or "")[:40]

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

    _normalize_hunter(s)
    return s


def _normalize_hunter(s: dict) -> None:
    """v5.0: веса Smart Hunter — булевы, числа в пределах HUNTER_LIMITS, шаблон сообщения ≤ 500 символов."""
    for k, dv in HUNTER_DEFAULTS.items():
        v = s.get(k, dv)
        if isinstance(dv, bool):
            s[k] = _to_bool(v)
        elif isinstance(dv, int):
            lo, hi = HUNTER_LIMITS.get(k, (0, 10**6))
            s[k] = int(max(lo, min(hi, _to_int(v, dv))))
        elif isinstance(dv, float):
            lo, hi = HUNTER_LIMITS.get(k, (0.0, 10.0))
            s[k] = round(float(max(lo, min(hi, _to_float(v, dv)))), 3)
        else:
            s[k] = (str(v).strip() or dv)[:500]
    if s["hunter_fresh_hi"] <= s["hunter_fresh_lo"]:
        s["hunter_fresh_hi"] = round(min(1.5, s["hunter_fresh_lo"] + 0.3), 3)


_LOAD_CACHE: dict = {"key": None, "blob": None}


def load_settings() -> dict:
    """
    Настройки (по умолчанию + сохранённые). v5.4.1 ⚡: результат кэшируется по (путь, mtime, размер) файла —
    раньше файл читался и нормализовался заново десятки раз за скан. Каждый вызов получает свою копию.
    """
    try:
        st = os.stat(SETTINGS_PATH)
        key = (str(SETTINGS_PATH), st.st_mtime_ns, st.st_size)
    except OSError:
        key = (str(SETTINGS_PATH), None, None)
    if _LOAD_CACHE["key"] == key and _LOAD_CACHE["blob"] is not None:
        try:
            return pickle.loads(_LOAD_CACHE["blob"])
        except Exception:  # noqa: BLE001
            pass
    s = _load_settings_raw()
    try:
        _LOAD_CACHE.update(key=key, blob=pickle.dumps(s, protocol=pickle.HIGHEST_PROTOCOL))
    except Exception:  # noqa: BLE001
        _LOAD_CACHE.update(key=None, blob=None)
    return s


def _load_settings_raw() -> dict:
    s = defaults()
    if SETTINGS_PATH.exists():
        try:
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if saved.get("use_playwright") and "engine_mode" not in saved:
                s["engine_mode"] = "browser"
            for k in s:
                if k in saved:
                    s[k] = saved[k]
            try:
                rev = int(saved.get("settings_rev") or 0)
            except (TypeError, ValueError):
                rev = 0
            s = _migrate(s, rev)
        except Exception:
            pass
    return _normalize(s)


def _migrate(s: dict, rev: int) -> dict:
    """v4.5: разовые правки сохранённых настроек, ухудшавших подбор в 4.0–4.4."""
    if rev < 45:
        s["folk_queries"] = False
    if rev < 52 and _to_int(s.get("vision_ai_photos"), 4) == 4:
        s["vision_ai_photos"] = 6  # v5.2: старое значение по умолчанию → новое
    if rev < 52 and _to_int(s.get("vision_ai_auto"), 3) == 3:
        s["vision_ai_auto"] = 5
    return s


_SAVE_LOCK = threading.Lock()


def save_settings(data: dict) -> dict:
    s = load_settings()
    allowed_keys = (
        "region", "max_pages", "delay_min", "delay_max", "max_retries",
        "engine_mode", "proxies", "auto_scan", "scan_interval_min",
        "strict_junk_filter", "expand_cyrillic_brands", "commission_pct",
        "blocked_sellers", "sources_enabled", "ship_cost_avito", "ship_cost_youla", "ship_cost_meshok",
        "fat_min_profit", "fat_min_roi", "hide_high_fake",
        "pvz_cost", "packaging_cost", "season_enabled", "photo_check_scan",
        "replica_ai_enabled", "replica_ai_strictness", "replica_ai_drop", "hide_resellers",
        "folk_queries", "smart_price_cap", "default_min_price", "deep_fetch", "deep_fetch_limit", "sniper_enabled", "sniper_interval_sec", "sniper_night_mode", "sniper_queries",
        "sniper_max_price", "sniper_only_delivery", "tg_enabled", "tg_token", "tg_chat_id", "tg_min_profit",
        "tg_only_green", "my_size", "my_shoe_size", "buy_budget", "my_city",
        "browser_block_media",
        "speed_profile", "parallel_per_site", "photo_check_limit", "extra_pages",
        "vision_local", "vision_ai_enabled", "vision_ai_provider", "vision_ai_base_url", "vision_ai_model",
        "vision_ai_key", "vision_ai_auto", "vision_ai_photos", "vision_ai_second_pass", "vision_ai_hide",
        "local_ai_backend", "local_ai_model", "price_drop_pct", "price_drop_tg", "price_drop_top_hours", "sniper_peak_mode",
        "blind_hunt_enabled", "blind_queries", "blind_max_price", "blind_vision_limit", "blind_interval_min",
        "hunt_ai_web", "hunter_model_sig", "blind_youla", "youla_api", "search_mode", "blind_double_check", "hunt_duration",
        "cred_enabled", "min_photos", "cred_min_score",
        *HUNTER_DEFAULTS.keys(),
    )
    # v4.3: ручная правка параметра пресета без явного выбора профиля → профиль «custom»
    if "speed_profile" not in data and s.get("speed_profile") in SPEED_PROFILES:
        preset = SPEED_PROFILES[s["speed_profile"]]
        for k in SPEED_KEYS:
            if k in data and str(data[k]).strip() != "" and _to_float(data[k], preset[k]) != float(preset[k]):
                data = {**data, "speed_profile": "custom"}
                break
    for k in allowed_keys:
        if k in data:
            s[k] = data[k]
    s = _normalize(s)
    # v5.4.1: атомарная запись (временный файл → replace) — сбой посреди записи больше не обнуляет все
    # настройки (битый JSON раньше молча заменялся значениями по умолчанию, терялись токен Telegram, ключ ИИ…)
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_name(SETTINGS_PATH.name + ".tmp")
    with _SAVE_LOCK:
        tmp.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, SETTINGS_PATH)
        _LOAD_CACHE.update(key=None, blob=None)
    from app.privacy import harden_file

    harden_file(SETTINGS_PATH)  # v5.10 🛡️ токен Telegram и ключ ИИ — файл только для владельца (Linux/macOS)
    try:
        from app import hunter

        hunter.reset_cfg_cache()
    except Exception:  # noqa: BLE001
        pass
    return s
