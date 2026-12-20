"""
v5.10 ⏱ Длительность охоты — сколько времени программа тратит на поиск и проверку.

Раньше всё было жёстко: скан ~3,5 мин, догрузка карточек 35 с, осмотр фото 18 с, а «👁 Слепой охоте» на ИИ
давалось 4 минуты на ВСЕ лоты. Встроенный ИИ на процессоре думает 1–5 минут над одним лотом — время
заканчивалось раньше, чем ИИ успевал посмотреть даже пару вещей, и по таймауту терялись все находки прогона.

Теперь длительность выбирается в Настройках (hunt_duration):
  ⚡ normal — как раньше, быстро;
  ⏱ long   — по умолчанию: вдвое больше времени на скан и догрузку, ИИ слепой охоты — до 20 минут;
  🕰 xlong  — втрое больше, ИИ — до 45 минут;
  🌙 max    — «без спешки»: вчетверо больше, ИИ — до 2 часов (на ночь, на слабом ПК).

Время ИИ — это бюджет: охота останавливается между лотами, когда следующий лот уже не успеть, и сохраняет
всё, что нашла (а не теряет прогон целиком).
"""
from __future__ import annotations

DEFAULT = "long"

PRESETS: dict[str, dict] = {
    "normal": {"label": "⚡ Обычная", "scan": 1.0, "blind_ai_min": 4,
               "desc": "как раньше: скан ~3,5 мин, ИИ слепой охоты — до 4 мин"},
    "long": {"label": "⏱ Долгая", "scan": 2.0, "blind_ai_min": 20,
             "desc": "скан до ~7 мин, вдвое больше страниц успевает догрузиться, ИИ слепой охоты — до 20 мин"},
    "xlong": {"label": "🕰 Очень долгая", "scan": 3.0, "blind_ai_min": 45,
              "desc": "скан до ~11 мин, ИИ слепой охоты — до 45 мин"},
    "max": {"label": "🌙 Без спешки", "scan": 4.0, "blind_ai_min": 120,
            "desc": "скан до ~14 мин, ИИ слепой охоты — до 2 ч: на ночь или для слабого ПК"},
}
KEYS = tuple(PRESETS)

# Базовые (×1) значения — те же, что были зашиты в scanner/scheduler до v5.10
BASE_SOURCE_BUDGET = 150.0   # площадка перестаёт брать новые страницы и отдаёт собранное
BASE_SOURCE_TIMEOUT = 172.0  # жёсткий таймаут площадки
BASE_SCAN_TIMEOUT = 215.0    # весь скан площадок
BASE_STUCK_AFTER = 270.0     # «зависший» скан — после этого блокировку можно снять
BASE_DEEP_FETCH = 35.0       # догрузка карточек кандидатов
BASE_VISION_LOCAL = 18.0     # локальный осмотр фото (pHash, белый фон)
BASE_BLIND_SEARCH = 150.0    # поиск выдачи для слепой охоты


def normalize(v) -> str:
    v = str(v or "").strip().lower()
    return v if v in PRESETS else DEFAULT


def preset(cfg: dict | None) -> dict:
    return PRESETS[normalize((cfg or {}).get("hunt_duration"))]


def factor(cfg: dict | None) -> float:
    return float(preset(cfg)["scan"])


def source_budget(cfg: dict | None) -> float:
    return BASE_SOURCE_BUDGET * factor(cfg)


def source_timeout(cfg: dict | None) -> float:
    return source_budget(cfg) + (BASE_SOURCE_TIMEOUT - BASE_SOURCE_BUDGET)


def scan_timeout(cfg: dict | None) -> float:
    return source_timeout(cfg) + (BASE_SCAN_TIMEOUT - BASE_SOURCE_TIMEOUT)


def stuck_after(cfg: dict | None) -> float:
    """Скан + догрузка + осмотр фото + сохранение (запас как в 5.x: 55 с сверх таймаута скана)."""
    return scan_timeout(cfg) + deep_fetch_budget(cfg) - BASE_DEEP_FETCH + (BASE_STUCK_AFTER - BASE_SCAN_TIMEOUT)


def deep_fetch_budget(cfg: dict | None) -> float:
    return BASE_DEEP_FETCH * factor(cfg)


def vision_local_budget(cfg: dict | None) -> float:
    return BASE_VISION_LOCAL * factor(cfg)


def blind_search_budget(cfg: dict | None) -> float:
    """Поиск выдачи для слепой охоты: длиннее, но не больше ×2 — основное время нужно ИИ."""
    return BASE_BLIND_SEARCH * min(2.0, factor(cfg))


def blind_ai_budget(cfg: dict | None) -> float:
    """Секунд на проверку кандидатов моделью (между лотами; текущий лот всегда досматривается)."""
    return float(preset(cfg)["blind_ai_min"]) * 60.0


def per_lot_ceiling(cfg: dict | None) -> float:
    """
    Сколько максимум может занять один лот слепой охоты: до 3 запросов к модели (ответ, переспрос, вторая
    проверка) + проверка в интернете. Нужен для жёсткого таймаута «на всякий случай» сверх бюджета.
    """
    per_call = 90.0
    try:
        if (cfg or {}).get("vision_ai_provider") == "builtin":
            from app import local_ai

            per_call = float(local_ai.min_timeout(cfg))
    except Exception:  # noqa: BLE001
        per_call = 300.0
    return per_call * 3 + 120.0


def blind_total(cfg: dict | None) -> float:
    """Жёсткий предел всей слепой охоты: поиск + бюджет ИИ + один «длинный» лот + сохранение."""
    return blind_search_budget(cfg) + 60.0 + blind_ai_budget(cfg) + per_lot_ceiling(cfg) + 60.0


def describe(cfg: dict | None) -> dict:
    key = normalize((cfg or {}).get("hunt_duration"))
    p = PRESETS[key]
    return {"key": key, "label": p["label"], "desc": p["desc"], "scan_timeout_sec": int(scan_timeout(cfg)),
            "blind_ai_sec": int(blind_ai_budget(cfg))}
