"""
v4.0: чёрный список продавцов (кнопка «🚫 В бан» на карточке) — локальный data/blacklist.json.

Запись: {"key", "seller_id", "seller", "source", "reason", "added_at"}. Объявление блокируется, если совпал
seller_id (самое надёжное — ник могут сменить) или имя продавца (без учёта регистра, в т.ч. кириллица).
Старый список settings.blocked_sellers (имена) переносится сюда автоматически при первом чтении.
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone

from pathlib import Path

from app.config import DATA_DIR

BLACKLIST_PATH = DATA_DIR / "blacklist.json"


def path() -> Path:
    """Файл ЧС лежит рядом с settings.json (в тестах — во временной папке вместе с настройками)."""
    try:
        from app import settings

        p = Path(settings.SETTINGS_PATH).parent / "blacklist.json"
        if p != DATA_DIR / "blacklist.json":
            return p
    except Exception:  # noqa: BLE001
        pass
    return BLACKLIST_PATH
_LOCK = threading.RLock()
_CACHE: dict = {"mtime": None, "path": None, "entries": []}


def _norm_name(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower().replace("ё", "е"))


def _key(seller_id: str, seller: str, source: str) -> str:
    if seller_id:
        return f"id:{seller_id.strip().lower()}"
    return f"name:{(source or '').strip().lower()}:{_norm_name(seller)}"


def _read() -> list[dict]:
    fp = path()
    try:
        mtime = fp.stat().st_mtime
    except OSError:
        mtime = None
    if _CACHE["path"] == str(fp) and _CACHE["mtime"] == mtime and mtime is not None:
        return _CACHE["entries"]
    entries: list[dict] = []
    if mtime is not None:
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            entries = [e for e in (data.get("sellers") if isinstance(data, dict) else data) or [] if isinstance(e, dict)]
        except Exception:  # noqa: BLE001
            entries = []
    _CACHE.update({"mtime": mtime, "path": str(fp), "entries": entries})
    return entries


def _write(entries: list[dict]) -> None:
    fp = path()
    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp = fp.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": 1, "sellers": entries}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(fp)
    _CACHE.update({"mtime": None, "path": None, "entries": []})


def _migrate_from_settings(entries: list[dict]) -> list[dict]:
    try:
        from app import settings

        names = settings.load_settings().get("blocked_sellers") or []
    except Exception:  # noqa: BLE001
        return entries
    if not names:
        return entries
    have = {e.get("key") for e in entries}
    changed = False
    for n in names:
        k = _key("", n, "")
        if n.strip() and k not in have:
            entries.append({"key": k, "seller_id": "", "seller": n.strip(), "source": "", "reason": "из старого списка ЧС",
                            "added_at": _now()})
            have.add(k)
            changed = True
    if changed:
        _write(entries)
    try:
        from app import settings

        settings.save_settings({"blocked_sellers": []})
    except Exception:  # noqa: BLE001
        pass
    return entries


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def list_entries() -> list[dict]:
    with _LOCK:
        entries = list(_read())
        entries = _migrate_from_settings(entries)
        return sorted(entries, key=lambda e: e.get("added_at") or "", reverse=True)


def add(seller: str = "", seller_id: str = "", source: str = "", reason: str = "") -> dict:
    seller = (seller or "").strip()
    seller_id = (seller_id or "").strip()
    if not seller and not seller_id:
        raise ValueError("Нужен ник или ID продавца")
    with _LOCK:
        entries = list(_read())
        k = _key(seller_id, seller, source if seller_id else "")
        for e in entries:
            if e.get("key") == k:
                return e
        entry = {"key": k, "seller_id": seller_id, "seller": seller, "source": source or "", "reason": reason or "",
                 "added_at": _now()}
        entries.append(entry)
        _write(entries)
        return entry


def remove(key: str) -> bool:
    with _LOCK:
        entries = list(_read())
        left = [e for e in entries if e.get("key") != key]
        if len(left) == len(entries):
            return False
        _write(left)
        return True


def is_blocked(item: dict) -> bool:
    """Продавец лота в ЧС? Сравниваем seller_id и ник (ник — без учёта регистра; source-специфично, если указан)."""
    entries = _read()
    if not entries:
        return False
    sid = (item.get("seller_id") or "").strip().lower()
    name = _norm_name(item.get("seller") or "")
    src = (item.get("source") or "").strip().lower()
    for e in entries:
        esid = (e.get("seller_id") or "").strip().lower()
        if esid and sid and esid == sid:
            return True
        ename = _norm_name(e.get("seller") or "")
        if ename and name and ename == name:
            esrc = (e.get("source") or "").strip().lower()
            if not esrc or not src or esrc == src or not esid:
                return True
    return False
