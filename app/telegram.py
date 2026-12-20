"""
v4.0: уведомления в Telegram через Bot API (обычный requests, без сторонних библиотек).

Шлём только «зелёные» находки (ИИ: похоже на оригинал / легитность green) с прибылью не ниже tg_min_profit:
фото, цена, прибыль, ROI, траст продавца и кнопка «Открыть объявление».
Токен бота — у @BotFather, chat_id — у @userinfobot (или id группы/канала, куда добавлен бот).
"""
from __future__ import annotations

import html
import logging
import re
import threading
import time

import requests

log = logging.getLogger("telegram")

API = "https://api.telegram.org/bot{token}/{method}"
_LOCK = threading.Lock()
_LAST_SENT = [0.0]
MIN_GAP_SEC = 1.1  # лимит Telegram — ~1 сообщение/с в один чат


def _fmt_rub(v) -> str:
    try:
        return f"{int(round(float(v))):,}".replace(",", " ") + " ₽"
    except (TypeError, ValueError):
        return "—"


def qualifies(item: dict, cfg: dict) -> bool:
    """Подходит ли лот под уведомление (порог прибыли + «зелёный» вердикт)."""
    if not cfg.get("tg_enabled") or not cfg.get("tg_token") or not cfg.get("tg_chat_id"):
        return False
    profit = item.get("est_profit")
    if profit is None or profit < int(cfg.get("tg_min_profit") or 0):
        return False
    if item.get("ai_verdict") == "replica" or item.get("legit") == "red" or item.get("dup_of"):
        return False
    if item.get("cred_reject"):  # v5.2 🧾 1 фото / приманка ценой / ИИ-зрение видит другой бренд
        return False
    if cfg.get("tg_only_green", True):
        if item.get("ai_verdict") not in ("original", "") and item.get("legit") != "green":
            return False
        if item.get("legit") == "yellow" and item.get("ai_verdict") != "original":
            return False
    return item.get("status") not in ("fake", "skipped", "sold")


def build_message(item: dict) -> tuple[str, dict]:
    title = html.escape((item.get("title") or "Лот")[:120])
    lines = [f"🟢 <b>{title}</b>"]
    price = _fmt_rub(item.get("price"))
    market = item.get("market_est") or item.get("est_resale")
    lines.append(f"💰 Цена: <b>{price}</b>" + (f"  ·  рынок ≈ {_fmt_rub(market)}" if market else ""))
    if item.get("est_profit") is not None:
        roi = item.get("est_roi")
        lines.append(f"📈 Прибыль: <b>+{_fmt_rub(item['est_profit'])}</b>" + (f"  ·  ROI {roi}%" if roi is not None else ""))
    meta = []
    if item.get("brand"):
        meta.append(html.escape(item["brand"]))
    sn = item.get("size_norm") or {}
    if sn.get("label") or item.get("size"):
        meta.append("размер " + html.escape(sn.get("label") or str(item.get("size"))))
    if item.get("condition_score"):
        meta.append(f"состояние {item['condition_score']}/10")
    if meta:
        lines.append("🏷 " + " · ".join(meta))
    tr = item.get("trust") or {}
    if tr.get("known"):
        lines.append(f"👤 Траст продавца: {tr.get('score')}/100 — {html.escape(tr.get('label') or '')}")
    src = item.get("source_label") or item.get("source") or ""
    loc = item.get("location") or ""
    if src or loc:
        lines.append("📍 " + html.escape(" · ".join(x for x in (src, loc) if x)))
    if item.get("has_delivery"):
        lines.append("🚚 Есть доставка")
    text = "\n".join(lines)
    markup = {"inline_keyboard": [[{"text": "Открыть объявление", "url": item.get("url") or "https://www.avito.ru"}]]}
    return text, markup


def _caption(text: str, limit: int = 1024) -> str:
    """
    v5.4.1: подпись к фото ≤ 1024 символов — режем по целым строкам, а не посреди тега <b>/сущности &amp;
    (раньше обрезанный тег ломал parse_mode=HTML, и фото не уходило).
    """
    if len(text) <= limit:
        return text
    out = ""
    for line in text.split("\n"):
        cand = f"{out}\n{line}" if out else line
        if len(cand) > limit:
            break
        out = cand
    if out:
        return out
    # Первая строка одна длиннее лимита: снимаем теги и режем уже экранированный текст по границе сущности
    # (экранирование «&» → «&amp;» удлиняет строку, поэтому резать до экранирования нельзя).
    plain = html.unescape(re.sub(r"<[^>]+>", "", text.split("\n", maxsplit=1)[0]))
    esc = html.escape(plain, quote=False)
    if len(esc) <= limit:
        return esc
    cut = esc[: limit - 1]
    amp = cut.rfind("&")
    if amp != -1 and ";" not in cut[amp:]:
        cut = cut[:amp]
    return cut.rstrip() + "…"


def _call(token: str, method: str, payload: dict, timeout: int = 12) -> dict:
    data: object = {}
    for attempt in range(2):
        with _LOCK:
            gap = time.time() - _LAST_SENT[0]
            if gap < MIN_GAP_SEC:
                time.sleep(MIN_GAP_SEC - gap)
            try:
                r = requests.post(API.format(token=token.strip(), method=method), json=payload, timeout=timeout)
                data = r.json() if r.content else {}
            except Exception as e:  # noqa: BLE001
                # v5.10 🛡️ текст ошибки requests содержит адрес …/bot<ТОКЕН>/… — токен вырезаем
                from app.privacy import redact

                return {"ok": False, "description": f"сеть: {redact(str(e))[:160]}"}
            finally:
                _LAST_SENT[0] = time.time()
        if not isinstance(data, dict):
            return {"ok": False, "description": "неожиданный ответ Telegram"}
        # v5.4.1: 429 Too Many Requests (пачка находок за скан) — ждём, сколько просит Telegram, и повторяем раз
        retry = (data.get("parameters") or {}).get("retry_after") if data.get("error_code") == 429 else None
        if attempt == 0 and retry is not None:
            try:
                time.sleep(min(15.0, max(1.0, float(retry))))
            except (TypeError, ValueError):
                time.sleep(3.0)
            continue
        break
    return data if isinstance(data, dict) else {"ok": False, "description": "неожиданный ответ Telegram"}


def send_item(item: dict, cfg: dict) -> dict:
    token, chat = cfg.get("tg_token") or "", cfg.get("tg_chat_id") or ""
    if not token or not chat:
        return {"ok": False, "description": "Не заданы токен бота и chat_id"}
    text, markup = build_message(item)
    photo = item.get("image_url") or ((item.get("images") or [None])[0])
    if photo and str(photo).startswith("http"):
        res = _call(token, "sendPhoto", {"chat_id": chat, "photo": photo, "caption": _caption(text), "parse_mode": "HTML",
                                         "reply_markup": markup})
        if res.get("ok"):
            return res
        log.info("sendPhoto не прошёл (%s) — шлём текстом", res.get("description"))
    return _call(token, "sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML", "reply_markup": markup,
                                        "disable_web_page_preview": False})


def send_test(cfg: dict) -> dict:
    token, chat = cfg.get("tg_token") or "", cfg.get("tg_chat_id") or ""
    if not token or not chat:
        return {"ok": False, "description": "Укажите токен бота и chat_id"}
    return _call(token, "sendMessage", {
        "chat_id": chat,
        "text": "✅ Auto-Avito подключён. Сюда будут приходить 🟢 лоты с прибылью от "
                f"{_fmt_rub(cfg.get('tg_min_profit') or 0)}.",
    })


def notify_new(listing_ids: list[int], cfg: dict | None = None, limit: int = 10) -> int:
    """Проверяет свежие лоты и шлёт подходящие. Возвращает число отправленных."""
    from app import db, settings

    cfg = cfg or settings.load_settings()
    if not cfg.get("tg_enabled") or not listing_ids:
        return 0
    comm = float(cfg.get("commission_pct", 7.0) or 7.0)
    sent_ids: list[int] = []
    for lid in listing_ids:
        if len(sent_ids) >= limit:
            break
        it = db.get_listing(lid, comm)
        if not it or it.get("notified_at") or not qualifies(it, cfg):
            continue
        res = send_item(it, cfg)
        if res.get("ok"):
            sent_ids.append(lid)
        else:
            log.info("Telegram: %s", res.get("description"))
            if "401" in str(res.get("error_code")) or "Unauthorized" in str(res.get("description")):
                break
    db.mark_notified(sent_ids)
    return len(sent_ids)


# ---------------------------------------------------------------------------
# v5.0 🎯 Smart Hunter, этап 5: ⚡ Мгновенный выкуп — сразу в Telegram с расчётом и шаблоном первого сообщения
# ---------------------------------------------------------------------------
def instant_qualifies(item: dict, cfg: dict) -> bool:
    from app import hunter

    hc = hunter.hcfg(cfg)
    if not (hc.get("hunter_enabled", True) and hc.get("hunter_instant_tg", True)):
        return False
    if not cfg.get("tg_enabled") or not cfg.get("tg_token") or not cfg.get("tg_chat_id"):
        return False
    h = item.get("hunter") or {}
    if not h.get("instant") or item.get("notified_at") or item.get("dup_of") or item.get("cred_reject"):
        return False
    if item.get("ai_verdict") == "replica" or item.get("legit") == "red" or h.get("reseller_profile"):
        return False
    trust = item.get("trust_score")
    if trust is None or int(trust) < int(hc.get("hunter_instant_trust", 65)):
        return False
    return item.get("status") not in ("fake", "skipped", "sold")


def build_instant_message(item: dict, cfg: dict | None = None) -> tuple[str, dict]:
    from app import hunter

    h = item.get("hunter") or {}
    title = html.escape((item.get("title") or "Лот")[:110])
    price, ship = int(item.get("price") or 0), int(h.get("ship") or 0)
    total = int(h.get("total") or (price + ship))
    lines = [f"⚡ <b>Мгновенный выкуп</b> · {title}",
             f"💰 Цена {_fmt_rub(price)} + Доставка {_fmt_rub(ship)} = <b>Итого {_fmt_rub(total)}</b>"]
    if h.get("floor"):
        kind = f" ({html.escape(h['floor_kind'])})" if h.get("floor_kind") else ""
        lines.append(f"📉 Нижняя граница рынка{kind}: {_fmt_rub(h['floor'])} — средняя {h.get('floor_n') or 5} самых дешёвых · "
                     f"ниже на <b>{int(round((h.get('discount') or 0) * 100))}%</b>")
    if item.get("est_profit") is not None:
        lines.append(f"📈 Прибыль: <b>+{_fmt_rub(item['est_profit'])}</b>" + (f" · ROI {item['est_roi']}%" if item.get("est_roi") is not None else ""))
    tr = item.get("trust") or {}
    if item.get("trust_score") is not None:
        lines.append(f"👤 Доверие продавцу: {item['trust_score']}/100" + (f" — {html.escape(tr.get('label') or '')}" if tr.get("label") else ""))
    tags = []
    for k, lbl in (("gem", "💎 Hidden Gem"), ("household", "🏠 Бытовой профиль"), ("geo", "📍 Регион"), ("sliv", "🧾 Слив")):
        if h.get(k):
            tags.append(lbl)
    if tags:
        lines.append(" · ".join(tags))
    if item.get("location"):
        lines.append("📍 " + html.escape(item["location"]))
    lines.append("\n✉️ Первое сообщение продавцу (нажмите, чтобы скопировать):")
    lines.append(f"<code>{html.escape(hunter.message_template(cfg))}</code>")
    markup = {"inline_keyboard": [[{"text": "⚡ Открыть и забронировать", "url": item.get("url") or "https://www.avito.ru"}]]}
    return "\n".join(lines), markup


def notify_instant(listing_ids: list[int], cfg: dict | None = None, limit: int = 5) -> int:
    """⚡ с доверием ≥ порога — шлём сразу (до обычных уведомлений). Возвращает число отправленных."""
    from app import db, settings

    cfg = cfg or settings.load_settings()
    if not cfg.get("tg_enabled") or not listing_ids:
        return 0
    comm = float(cfg.get("commission_pct", 7.0) or 7.0)
    token, chat = cfg.get("tg_token") or "", cfg.get("tg_chat_id") or ""
    sent: list[int] = []
    for lid in listing_ids:
        if len(sent) >= limit:
            break
        it = db.get_listing(lid, comm)
        if not it or not instant_qualifies(it, cfg):
            continue
        text, markup = build_instant_message(it, cfg)
        photo = it.get("image_url") or ((it.get("images") or [None])[0])
        res = {}
        if photo and str(photo).startswith("http"):
            res = _call(token, "sendPhoto", {"chat_id": chat, "photo": photo, "caption": _caption(text), "parse_mode": "HTML",
                                             "reply_markup": markup})
        if not res.get("ok"):
            res = _call(token, "sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML", "reply_markup": markup})
        if res.get("ok"):
            sent.append(lid)
        else:
            log.info("Telegram ⚡: %s", res.get("description"))
            if "Unauthorized" in str(res.get("description")):
                break
    db.mark_notified(sent)
    return len(sent)


# ---------------------------------------------------------------------------
# v5.3 📉 Трекер снижения цены: лот подешевел на ≥ порог (10 %) — алерт сразу, даже если раньше он был выше
# коридора цены / порога прибыли tg_min_profit (поэтому порог прибыли здесь не проверяется). Реплики, 🔴, дубли
# фото, недостоверные (1 фото, предоплата на карту …) и проданные/отклонённые не шлём никогда.
# ---------------------------------------------------------------------------
def drop_qualifies(item: dict, cfg: dict) -> bool:
    if not cfg.get("tg_enabled") or not cfg.get("tg_token") or not cfg.get("tg_chat_id"):
        return False
    if not cfg.get("price_drop_tg", True):
        return False
    if not item or not item.get("price_drop") or not item.get("price_dropped_at"):
        return False
    if item.get("ai_verdict") == "replica" or item.get("legit") == "red" or item.get("dup_of") or item.get("cred_reject"):
        return False
    if (item.get("hunter") or {}).get("reseller_profile"):
        return False
    return item.get("status") not in ("fake", "skipped", "sold")


def build_drop_message(item: dict) -> tuple[str, dict]:
    title = html.escape((item.get("title") or "Лот")[:110])
    prev, price = item.get("prev_price"), item.get("price")
    pct = int(item.get("price_drop_pct") or 0)
    lines = [f"📉 <b>Цена упала −{pct}%</b> · {title}",
             f"💰 Было {_fmt_rub(prev)} → <b>стало {_fmt_rub(price)}</b>"]
    init = item.get("initial_price")
    if init and prev and init > prev and price:
        lines.append(f"🕰 Первая цена {_fmt_rub(init)} — всего −{int(round((init - price) / init * 100))}%")
    market = item.get("market_est") or item.get("est_resale")
    if market:
        lines.append(f"🏷 Рынок ≈ {_fmt_rub(market)}")
    if item.get("est_profit") is not None:
        roi = item.get("est_roi")
        sign = "+" if (item.get("est_profit") or 0) >= 0 else ""
        lines.append(f"📈 Прибыль по новой цене: <b>{sign}{_fmt_rub(item['est_profit'])}</b>" + (f" · ROI {roi}%" if roi is not None else ""))
    meta = []
    if item.get("brand"):
        meta.append(html.escape(item["brand"]))
    sn = item.get("size_norm") or {}
    if sn.get("label") or item.get("size"):
        meta.append("размер " + html.escape(sn.get("label") or str(item.get("size"))))
    if item.get("legit_label"):
        meta.append(html.escape(item["legit_label"]))
    if meta:
        lines.append(" · ".join(meta))
    src = item.get("source_label") or item.get("source") or ""
    loc = item.get("location") or ""
    if src or loc:
        lines.append("📍 " + html.escape(" · ".join(x for x in (src, loc) if x)))
    markup = {"inline_keyboard": [[{"text": "📉 Открыть объявление", "url": item.get("url") or "https://www.avito.ru"}]]}
    return "\n".join(lines), markup


def notify_price_drop(listing_ids: list[int], cfg: dict | None = None, limit: int = 5) -> int:
    """Шлёт алерты о снижении цены (каждое снижение — одно сообщение). Возвращает число отправленных."""
    from app import db, settings

    cfg = cfg or settings.load_settings()
    if not cfg.get("tg_enabled") or not listing_ids:
        return 0
    comm = float(cfg.get("commission_pct", 7.0) or 7.0)
    token, chat = cfg.get("tg_token") or "", cfg.get("tg_chat_id") or ""
    sent = 0
    for lid in listing_ids:
        if sent >= limit:
            break
        it = db.get_listing(lid, comm)
        if not it or not drop_qualifies(it, cfg):
            continue
        text, markup = build_drop_message(it)
        photo = it.get("image_url") or ((it.get("images") or [None])[0])
        res: dict = {}
        if photo and str(photo).startswith("http"):
            res = _call(token, "sendPhoto", {"chat_id": chat, "photo": photo, "caption": _caption(text), "parse_mode": "HTML",
                                             "reply_markup": markup})
        if not res.get("ok"):
            res = _call(token, "sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML", "reply_markup": markup})
        if res.get("ok"):
            sent += 1
        else:
            log.info("Telegram 📉: %s", res.get("description"))
            if "Unauthorized" in str(res.get("description")):
                break
    return sent
