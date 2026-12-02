"""
Парсер Avito.

ВНИМАНИЕ: Avito агрессивно защищается от автосбора (капча, блокировки по IP,
часто меняет вёрстку). Этот модуль — рабочий «скелет» поверх «тихого» клиента
(app/fetcher.py), который уже умеет: ротировать прокси, менять User-Agent,
имитировать браузер, делать случайные паузы и уважать 429.

Что умеет:
  * search_avito(f)        — обход страниц поиска по фильтру,
  * fetch_avito_item(url)   — парсинг отдельного объявления по ссылке.

Если Avito блокирует — парсер возвращает пусто и пишет причину в warnings.
Для устойчивости в проде: подключи прокси (вкладка «Настройки») и/или
AVITO_USE_PLAYWRIGHT=1 (headless-браузер). Либо импортируй ссылки вручную.

Не используй парсер для массового сбора в нарушение правил Avito.
"""
import logging
import re
import time
from typing import Optional
from urllib.parse import quote, urljoin

import requests
from bs4 import BeautifulSoup

from app import fetcher, settings
from app.config import AVITO_BASE, AVITO_CATEGORY, USE_PLAYWRIGHT
from app.fetcher import BlockedError

log = logging.getLogger("avito")


def _extract_id_from_url(url: str) -> str:
    m = re.search(r"(\d{6,})(?:[/?]|\s|$)", url or "")
    return m.group(1) if m else ""


def _price_from_text(text: str) -> Optional[int]:
    if not text:
        return None
    digits = re.sub(r"[^\d]", "", text)
    return int(digits) if digits else None


def _clean_text(node) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)) if node else ""


def _parse_search_html(html: str, base_url: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    results: list[dict] = []

    cards = soup.select('div[data-marker="item"]')
    if not cards:
        cards = soup.select("div.iva-item-root")
    if not cards:
        cards = soup.select('div[data-marker^="item-"]')

    for card in cards:
        try:
            # пропускаем проданные/снятые с публикации
            card_text = _clean_text(card).lower()
            if "продано" in card_text or card.get("data-marker") == "item-sold":
                continue

            link = card.select_one('a[itemprop="url"]') or card.select_one("a")
            if not link:
                continue
            href = link.get("href", "")
            if not href:
                continue
            url = urljoin(base_url, href)
            if not re.search(r"/\d{6,}", url):
                continue
            title = link.get("title") or link.get("aria-label") or _clean_text(link)
            if not title:
                continue

            price_node = (
                card.select_one('meta[itemprop="price"]')
                or card.select_one('span[data-marker="item-price"]')
                or card.select_one('[data-marker*="price"]')
            )
            price_text = price_node.get("content") if price_node and price_node.get("content") else _clean_text(price_node)
            price = _price_from_text(price_text or _clean_text(card))

            img = card.select_one("img")
            image_url = ""
            if img:
                image_url = img.get("src") or img.get("data-src") or ""
                if image_url.startswith("//"):
                    image_url = "https:" + image_url

            loc_node = (
                card.select_one('[data-marker="item-address"]')
                or card.select_one('div[data-marker*="address"]')
            )
            location = _clean_text(loc_node)

            date_node = (
                card.select_one('[data-marker="item-date"]')
                or card.select_one('[data-marker*="date"]')
            )
            posted_at = _clean_text(date_node)

            desc = _clean_text(card.select_one('[data-marker="item-description"]'))

            results.append({
                "source": "avito",
                "external_id": _extract_id_from_url(url),
                "title": title.strip(),
                "description": desc,
                "price": price,
                "url": url,
                "image_url": image_url,
                "location": location,
                "seller": "",
                "posted_at": posted_at,
                "image_hash": "",  # считаем лениво при поиске по фото
            })
        except Exception as e:  # noqa: BLE001
            log.warning("Ошибка разбора карточки: %s", e)
            continue

    return results


def check_avito(timeout: int = 8) -> bool:
    """Быстрая проверка доступности Avito (для индикатора в UI)."""
    try:
        resp = fetcher.fetch(AVITO_BASE, timeout=timeout, warmup=False)
        return resp is not None and resp.status_code == 200
    except Exception:  # noqa: BLE001
        return False


def search_avito(f: dict, pages: int | None = None) -> tuple[list[dict], list[str]]:
    warnings: list[str] = []
    s = settings.load_settings()
    region = (f.get("region") or s.get("region") or "rossiya").strip() or "rossiya"
    pages = pages or s.get("max_pages", 2)

    parts = []
    if f.get("brands"):
        parts.append(f["brands"].strip())
    if f.get("include_keywords"):
        parts.append(f["include_keywords"].strip())
    query = " ".join(parts).strip() or (f.get("name") or "")
    q = quote(query)

    url = f"{AVITO_BASE}/{region}/{AVITO_CATEGORY}"
    if q:
        url += f"?q={q}"

    collected: list[dict] = []
    seen = set()

    if USE_PLAYWRIGHT or s.get("use_playwright"):
        try:
            return _search_with_playwright(url, pages, warnings)
        except Exception as e:  # noqa: BLE001
            warnings.append(f"Playwright недоступен ({e}); пробуем обычный запрос.")

    sess = requests.Session()
    # один «подогрев» сессии заходом на главную за куками (минимум активности)
    try:
        sess.get(AVITO_BASE, headers=fetcher.random_headers(), timeout=15)
    except Exception:
        pass
    try:
        for page in range(1, pages + 1):
            page_url = f"{url}&p={page}" if "?" in url else f"{url}?p={page}"
            try:
                resp = fetcher.fetch(page_url, session=sess)
            except BlockedError as e:
                warnings.append(str(e) + " Попробуйте прокси или ручной импорт ссылок.")
                break
            except Exception as e:  # noqa: BLE001
                warnings.append(f"Ошибка сети на странице {page}: {e}")
                break

            if resp.status_code != 200:
                warnings.append(f"Avito вернул HTTP {resp.status_code} на странице {page}.")
                break

            items = _parse_search_html(resp.text, resp.url)
            if not items and page == 1:
                warnings.append(
                    "Не удалось извлечь карточки (вёрстка изменилась или контент "
                    "грузится через JS). Попробуйте use_playwright или импорт ссылок."
                )
            for it in items:
                if it["url"] in seen:
                    continue
                seen.add(it["url"])
                collected.append(it)

            if page < pages:
                fetcher.human_delay()
    finally:
        sess.close()

    return collected, warnings


def fetch_avito_item(url: str) -> Optional[dict]:
    try:
        resp = fetcher.fetch(url)
    except BlockedError as e:
        log.warning("Блок при загрузке %s: %s", url, e)
        return None
    except Exception as e:  # noqa: BLE001
        log.warning("Не удалось загрузить %s: %s", url, e)
        return None
    if resp is None or resp.status_code != 200:
        return None

    soup = BeautifulSoup(resp.text, "html.parser")

    title_node = (
        soup.select_one("h1")
        or soup.select_one('span[itemprop="name"]')
        or soup.select_one('[data-marker="item-view/title"]')
    )
    title = _clean_text(title_node)

    price_node = (
        soup.select_one('span[data-marker="item-view/price"]')
        or soup.select_one('meta[itemprop="price"]')
        or soup.select_one('[data-marker*="price"]')
    )
    price = _price_from_text(
        price_node.get("content") if price_node and price_node.get("content") else _clean_text(price_node)
    )

    desc_node = (
        soup.select_one('div[itemprop="description"]')
        or soup.select_one('[data-marker="item-view/description"]')
        or soup.select_one("p")
    )
    description = _clean_text(desc_node)

    img = soup.select_one('img[data-marker*="picture"]') or soup.select_one("img")
    image_url = ""
    if img:
        image_url = img.get("src") or img.get("data-src") or ""
        if image_url.startswith("//"):
            image_url = "https:" + image_url

    loc_node = soup.select_one('[data-marker="item-view/item-address"]') or soup.select_one('[itemprop="address"]')
    location = _clean_text(loc_node)
    seller = _clean_text(soup.select_one('[data-marker="seller-info/name"]'))

    return {
        "source": "avito",
        "external_id": _extract_id_from_url(url),
        "title": title.strip(),
        "description": description,
        "price": price,
        "url": url,
        "image_url": image_url,
        "location": location,
        "seller": seller,
        "posted_at": "",
        "image_hash": "",
    }


def _search_with_playwright(url: str, pages: int, warnings: list[str]) -> tuple[list[dict], list[str]]:
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        warnings.append("Playwright не установлен (pip install playwright && playwright install chromium).")
        return [], warnings

    from playwright.sync_api import TimeoutError as PWTimeout  # type: ignore

    collected: list[dict] = []
    seen = set()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        for pg in range(1, pages + 1):
            target = f"{url}&p={pg}" if "?" in url else f"{url}?p={pg}"
            try:
                page.goto(target, timeout=20000)
                page.wait_for_timeout(1500)
            except PWTimeout:
                warnings.append(f"Playwright: таймаут на странице {pg}.")
                break
            items = _parse_search_html(page.content(), target)
            if not items and pg == 1:
                warnings.append("Playwright: карточки не найдены (возможно капча).")
            for it in items:
                if it["url"] not in seen:
                    seen.add(it["url"])
                    collected.append(it)
        browser.close()
    return collected, warnings


def is_avito_url(url: str) -> bool:
    from urllib.parse import urlparse
    try:
        return "avito.ru" in urlparse(url).netloc.lower()
    except Exception:  # noqa: BLE001
        return False
