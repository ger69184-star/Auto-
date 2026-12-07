"""
v5.3 · 🔥 Пик-тайм снайпера.

Больше всего вещей частники выкладывают с вечера пятницы до конца воскресенья — в это время снайпер ходит часто
(30–45 с), а в будни днём — редко (180–300 с), чтобы не ловить капчу на пустой выдаче. Ночь (00:00–08:00) при
включённом «ночном режиме» — как раньше, 240–420 с: даже в выходные ночью новых лотов мало, а частые запросы
в это время больше всего похожи на бота.
"""
from __future__ import annotations

import random
from datetime import datetime

PEAK_INTERVAL = (30, 45)       # Пт 16:00 – Вс 23:59
OFFPEAK_INTERVAL = (180, 300)  # будни днём
NIGHT_HOURS = (0, 8)
NIGHT_INTERVAL = (240, 420)
PEAK_START = (4, 16)           # пятница (weekday=4), 16:00


def is_night(now: datetime | None = None) -> bool:
    h = (now or datetime.now()).hour
    return NIGHT_HOURS[0] <= h < NIGHT_HOURS[1]


def is_peak(now: datetime | None = None) -> bool:
    """Пятница с 16:00 до воскресенья 23:59 включительно."""
    now = now or datetime.now()
    wd = now.weekday()
    if wd in (5, 6):
        return True
    return wd == PEAK_START[0] and now.hour >= PEAK_START[1]


def phase(cfg: dict, now: datetime | None = None) -> str:
    """'night' | 'peak' | 'offpeak' | 'manual' (пик-тайм выключен — интервал из настроек)."""
    now = now or datetime.now()
    if is_night(now) and cfg.get("sniper_night_mode", True):
        return "night"
    if not cfg.get("sniper_peak_mode", True):
        return "manual"
    return "peak" if is_peak(now) else "offpeak"


PHASE_LABELS = {
    "night": "🌙 ночь — 240–420 с",
    "peak": "🔥 пик-тайм (Пт 16:00 – Вс 23:59) — 30–45 с",
    "offpeak": "🕐 будни — 180–300 с (бережём от капчи)",
    "manual": "⚙️ интервал из настроек",
}


def sniper_interval(cfg: dict, now: datetime | None = None) -> int:
    """Секунды до следующего прогона снайпера (со случайным разбросом, чтобы ритм не был «машинным»)."""
    ph = phase(cfg, now)
    if ph == "night":
        return int(random.uniform(*NIGHT_INTERVAL))
    if ph == "peak":
        return int(random.uniform(*PEAK_INTERVAL))
    if ph == "offpeak":
        return int(random.uniform(*OFFPEAK_INTERVAL))
    base = max(30, int(cfg.get("sniper_interval_sec", 45) or 45))
    return int(max(30, base * random.uniform(0.85, 1.15)))
