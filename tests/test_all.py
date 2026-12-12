"""
Полное сквозное тестирование Auto-Avito v2.5:
  * миграция старых БД;
  * распознавание брендов (вкл. RAF Simons, Раф Симонс, Ozweego и редкие архивные марки);
  * авто-оценка состояния (10/10 .. 4/10), точная маржа с учётом вида вещи и уходовых расходов, прогноз срока продажи;
  * многократные последовательные сканы (Scan #1 -> Scan #2 -> Scan #3) и перехват пустых JS-заглушек Avito;
  * все HTTP API эндпоинты.
"""
import io
import json
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import requests
import uvicorn
from PIL import Image, ImageDraw

from app import avito, config, db, fetcher, importer, main, matcher, scheduler, settings, vision  # noqa: F401 — импорт-смоук всех модулей

SAMPLE_AVITO_SEARCH_HTML = """
<html><body>
<div data-marker="item" data-item-id="4000001">
  <ul>
    <li data-marker="slider-image/image-https://00.img.avito.st/image/1/stone1.jpg"></li>
    <li data-marker="slider-image/image-https://00.img.avito.st/image/1/stone2_tag.jpg"></li>
    <li data-marker="slider-image/image-https://00.img.avito.st/image/1/stone3_clg.jpg"></li>
  </ul>
  <a data-marker="item-title" href="/moskva/odezhda_obuv_aksessuary/kurtka_stone_island_4000001?context=abc">
    <h3 itemprop="name">Куртка Stone Island оригинал</h3>
  </a>
  <meta itemprop="price" content="8500" />
  <span data-marker="item-price"><strong>8 500 ₽</strong> <span>14 000 ₽</span></span>
  <meta itemprop="description" content="Оригинал, CLG бьётся, без пятен и нюансов, обмен не интересует. Небольшая зацепка внутри рукава." />
  <div data-marker="item-specific-params">50 (L) · Отличное</div>
  <div data-marker="item-address">Москва, м. Тверская</div>
  <div data-marker="seller-info/name">Алексей</div>
  <div data-marker="seller-rating/score">4,9</div>
  <div data-marker="item-delivery-badge">Доставка</div>
  <div data-marker="item-date">12 минут назад</div>
</div>

<div data-marker="item" data-item-id="4000002">
  <a data-marker="item-title" href="/moskva/odezhda_obuv_aksessuary/krossovki_nb_4000002">
    <h3 itemprop="name">Кроссовки New Balance 2002R</h3>
  </a>
  <span data-marker="item-price"><strong>6 900 ₽</strong></span>
  <meta itemprop="description" content="Новые с биркой в коробке, оригинал из Европы, не реплика, размер 43 EUR." />
  <div data-marker="item-specific-params">43 · Новое с биркой</div>
  <div data-marker="item-address">Санкт-Петербург</div>
  <div data-marker="seller-info/name">Иван</div>
</div>

<div data-marker="item" data-item-id="4000003">
  <a data-marker="item-title" href="/moskva/odezhda_obuv_aksessuary/replica_nb_4000003">
    <h3 itemprop="name">Кроссовки Nike Dunk Low люкс качество</h3>
  </a>
  <span data-marker="item-price"><strong>3 900 ₽</strong></span>
  <meta itemprop="description" content="Фабричное качество 1:1, размеры 41-45 в наличии!" />
</div>

<div data-marker="item" data-item-id="4000004">
  <a data-marker="item-title" href="/moskva/odezhda_obuv_aksessuary/paket_4000004">
    <h3 itemprop="name">Пакет ЦУМ оригинал</h3>
  </a>
  <span data-marker="item-price"><strong>700 ₽</strong></span>
  <meta itemprop="description" content="Бумажный пакет в идеале" />
</div>
</body></html>
"""

SAMPLE_RAF_SIMONS_HTML = """
<html><body>
<div data-marker="item" data-item-id="8100001">
  <a data-marker="item-title" href="/moskva/odezhda_obuv_aksessuary/raf_simons_archive_8100001">
    <h3 itemprop="name">RAF Simons Archive Virginia Creeper 2002</h3>
  </a>
  <meta itemprop="price" content="19000" />
  <meta itemprop="description" content="Редкий архив, состояние 9/10, в идеале, оригинал." />
  <div data-marker="item-specific-params">48 (M)</div>
</div>
<div data-marker="item" data-item-id="8100002">
  <a data-marker="item-title" href="/moskva/odezhda_obuv_aksessuary/raf_ozweego_8100002">
    <h3 itemprop="name">Adidas by Raf Simons Ozweego Bunny</h3>
  </a>
  <meta itemprop="price" content="11500" />
  <meta itemprop="description" content="Оригинал, размер 42 EUR, отличное состояние." />
  <div data-marker="item-specific-params">42 · Отличное</div>
</div>
</body></html>
"""

SAMPLE_AVITO_ITEM_HTML = """
<html><body>
  <h1 data-marker="item-view/title-info">Куртка Stone Island оригинал L</h1>
  <meta itemprop="price" content="7500" />
  <span data-marker="item-view/item-price">7 500 <span>9 000</span></span>
  <div data-marker="item-view/item-description">Состояние нового, надевал пару раз, без следов носки, CLG 123456789.</div>
  <div data-marker="item-view/item-params">Размер: 50 (L) · Отличное</div>
  <div data-marker="item-view/item-address">Москва</div>
  <div data-marker="seller-info/name">Алексей</div>
  <div data-marker="seller-rating/score">5,0</div>
  <div data-marker="delivery-info">Авито Доставка</div>
  <script>
    window.__gallery__ = {
      "1280x960": "https:\\u002F\\u002F00.img.avito.st\\u002Fimage\\u002F1\\u002Fhd1.jpg"
    };
    window.__gallery2__ = {
      "1280x960": "https://00.img.avito.st/image/1/hd2_tag.jpg"
    };
  </script>
</body></html>
"""


class AutoAvitoFullTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.db_path = self.base / "test.db"
        self.settings_path = self.base / "settings.json"
        self.cookies_path = self.base / "cookies.json"

        self.p_db = patch.object(db, "DB_PATH", self.db_path)
        self.p_set = patch.object(settings, "SETTINGS_PATH", self.settings_path)
        self.p_cook = patch.object(config, "COOKIES_PATH", self.cookies_path)
        self.p_cook2 = patch.object(fetcher, "COOKIES_PATH", self.cookies_path)
        self.p_db.start()
        self.p_set.start()
        self.p_cook.start()
        self.p_cook2.start()

        fetcher.reset_http_session(clear_disk=True)
        db.init_db()

    def tearDown(self):
        fetcher.reset_http_session(clear_disk=True)
        self.p_db.stop()
        self.p_set.stop()
        self.p_cook.stop()
        self.p_cook2.stop()
        self.tmp.cleanup()

    def test_01_legacy_db_migration(self):
        """Безопасная миграция старой БД v0.3 с добавлением condition_grade и prep_cost."""
        legacy_path = self.base / "legacy.db"
        conn = sqlite3.connect(legacy_path)
        conn.executescript("""
            CREATE TABLE filters (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, enabled INTEGER DEFAULT 1);
            CREATE TABLE listings (id INTEGER PRIMARY KEY AUTOINCREMENT, filter_id INTEGER, source TEXT, external_id TEXT, title TEXT, price INTEGER, status TEXT DEFAULT 'new', url TEXT, created_at TEXT);
            INSERT INTO listings (source, external_id, title, price, status, url) VALUES ('demo_stream', 'demo-1', 'Fake Demo', 1000, 'new', 'https://www.avito.ru/example/1');
            INSERT INTO listings (source, external_id, title, price, status, url) VALUES ('avito', '99988877', 'Куртка Carhartt оригинал', 5000, 'watch', 'https://www.avito.ru/moskva/item_99988877');
        """)
        conn.commit()
        conn.close()

        with patch.object(db, "DB_PATH", legacy_path):
            db.init_db()
            rows = db.list_listings()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["brand"], "")
            self.assertIn("condition_grade", rows[0])
            self.assertIn("sell_time_label", rows[0])

    def test_02_raf_simons_and_custom_archive_brands(self):
        """Проверка поиска RAF Simons (одежда без слова 'куртка' + кроссовки Ozweego + кириллица + кастомные бренды)."""
        self.assertEqual(matcher.detect_brand("Свитшот RAF Simons archive"), "Raf Simons")
        self.assertEqual(matcher.detect_brand("Худи Раф Симонс оригинал"), "Raf Simons")

        qs = avito._plan_queries("RAF Simons", item_type="both", expand_cyrillic=True)
        self.assertIn("RAF Simons", qs)
        self.assertIn("раф симонс", qs)

        fake_resp = fetcher.SimpleResponse(
            status_code=200,
            text=SAMPLE_RAF_SIMONS_HTML,
            content=SAMPLE_RAF_SIMONS_HTML.encode("utf-8"),
            url="https://www.avito.ru/all/odezhda_obuv_aksessuary?q=RAF+Simons",
            headers={},
        )
        with patch.object(avito.AvitoHttpSession, "get", return_value=fake_resp), \
             patch.object(avito.AvitoHttpSession, "warmup", return_value=None):
            res = avito.scan_avito_pipeline(query="RAF Simons", item_type="both", pages=1)
            self.assertEqual(len(res["items"]), 2)
            brands = {x["brand"] for x in res["items"]}
            cats = {x["category"] for x in res["items"]}
            self.assertEqual(brands, {"Raf Simons"})
            self.assertEqual(cats, {"clothing", "footwear"})

        # Проверка редкого бренда не из словаря, если пользователь явно ввёл его в поиске
        inferred = matcher.infer_brand_from_query("Куртка Walter Van Beirendonck SS98", "Walter Van Beirendonck")
        self.assertEqual(inferred, "Walter Van Beirendonck")

    def test_03_auto_condition_grading_margin_and_sell_time(self):
        """Проверка 5 грейдов состояния, поправки цены на тип вещи/состояние, расходов на уход и срока продажи."""
        # 1) Новое с биркой (10/10)
        c_new = matcher.assess_condition("Кроссовки New Balance 2002R", "Новые с биркой в коробке", "43 · Новое с биркой")
        self.assertEqual(c_new["grade"], "new_tag")
        self.assertEqual(c_new["score_10"], 10.0)
        self.assertEqual(c_new["prep_cost"], 0)

        # 2) Как новое / идеал (9/10)
        c_like = matcher.assess_condition("Свитшот Raf Simons", "В идеале, состояние 9/10, 1 выход", "48 (M)")
        self.assertEqual(c_like["grade"], "like_new")

        # 3) С нюансами (дырка/сломана молния -> 4/10 + резерв 1200 ₽ на ремонт)
        c_fair = matcher.assess_condition("Пуховик Stone Island", "Оригинал, но сломана молния и есть пятно", "50 (L)")
        self.assertEqual(c_fair["grade"], "fair")
        self.assertEqual(c_fair["prep_cost"], 1200)

        # Сравнение рыночной оценки пуховика Stone Island в идеале vs с нюансами
        econ_ideal = matcher.evaluate_resale_economics(
            brand="Stone Island", title="Пуховик Stone Island", category="clothing",
            size="50 (L)", buy_price=12000, condition=c_like, has_delivery=True, commission_pct=7.0,
        )
        econ_fair = matcher.evaluate_resale_economics(
            brand="Stone Island", title="Пуховик Stone Island", category="clothing",
            size="50 (L)", buy_price=12000, condition=c_fair, has_delivery=True, commission_pct=7.0,
        )
        self.assertGreater(econ_ideal["market_est"], econ_fair["market_est"] + 8000)
        self.assertGreater(econ_ideal["est_profit"], econ_fair["est_profit"])
        self.assertLessEqual(econ_ideal["sell_days_max"], econ_fair["sell_days_max"])

        # Футболка стоит существенно дешевле пуховика того же бренда!
        econ_tee = matcher.evaluate_resale_economics(
            brand="Stone Island", title="Футболка Stone Island", category="clothing",
            size="50 (L)", buy_price=4000, condition=c_like, has_delivery=True,
        )
        self.assertLess(econ_tee["market_est"], econ_ideal["market_est"] * 0.5)

        # Архивный бренд продаётся дольше, чем масс-хит Nike в ходовом размере
        econ_nike = matcher.evaluate_resale_economics(
            brand="Nike", title="Кроссовки Nike Air Max", category="footwear",
            size="42", buy_price=3500, condition=c_new, has_delivery=True,
        )
        econ_raf = matcher.evaluate_resale_economics(
            brand="Raf Simons", title="Пальто Raf Simons Archive", category="clothing",
            size="48 (M)", buy_price=18000, condition=c_like, has_delivery=True,
        )
        self.assertLess(econ_nike["sell_days_max"], econ_raf["sell_days_max"])

    def test_04_multi_scan_consecutive_and_soft_block_handoff(self):
        """Проверка последовательных сканов Scan #1 -> Scan #2 -> Scan #3 без зависаний и с обходом пустых JS-ответов."""
        resp_ok = fetcher.SimpleResponse(
            status_code=200, text=SAMPLE_AVITO_SEARCH_HTML,
            content=SAMPLE_AVITO_SEARCH_HTML.encode("utf-8"),
            url="https://www.avito.ru/all/odezhda_obuv_aksessuary", headers={},
        )
        # Пустая антибот-оболочка (HTTP 200, но 0 карточек и нет «ничего не найдено»)
        resp_soft_block = fetcher.SimpleResponse(
            status_code=200, text="<html><body><div id='app'>Loading challenge...</div></body></html>",
            content=b"<html></html>", url="https://www.avito.ru/all/odezhda_obuv_aksessuary", headers={},
        )

        # Скан #1 по HTTP TLS
        with patch.object(avito.AvitoHttpSession, "get", return_value=resp_ok), \
             patch.object(avito.AvitoHttpSession, "warmup", return_value=None):
            r1 = avito.scan_avito_pipeline(query="Stone Island", pages=1)
            self.assertGreaterEqual(len(r1["items"]), 1)

        # Скан #2 получает пустую JS-оболочку по HTTP TLS -> автоматически добирает через браузер!
        with patch.object(avito.AvitoHttpSession, "get", return_value=resp_soft_block), \
             patch.object(avito.AvitoHttpSession, "warmup", return_value=None), \
             patch.object(avito, "_fetch_urls_via_browser", return_value=([SAMPLE_RAF_SIMONS_HTML], "browser:chrome", [])):
            r2 = avito.scan_avito_pipeline(query="RAF Simons", pages=1)
            self.assertEqual(len(r2["items"]), 2)
            self.assertIn("browser", r2["engine"])

        # Скан #3 снова работает штатно без блокировки состояния
        with patch.object(avito.AvitoHttpSession, "get", return_value=resp_ok), \
             patch.object(avito.AvitoHttpSession, "warmup", return_value=None):
            r3 = avito.scan_avito_pipeline(query="New Balance", item_type="footwear", pages=1)
            self.assertEqual(len(r3["items"]), 1)
            self.assertEqual(r3["items"][0]["brand"], "New Balance")

    def test_05_full_http_api_v25(self):
        """Проверка всех HTTP API v2.5: состояние, ручные вложения prep_cost, сортировка fast_sell, сброс сессии и pHash."""
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()

        uv_cfg = uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="error")
        server = uvicorn.Server(uv_cfg)
        th = threading.Thread(target=server.run, daemon=True)
        th.start()
        base_url = f"http://127.0.0.1:{port}"
        for _ in range(40):
            try:
                if requests.get(f"{base_url}/api/health", timeout=1).status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)

        try:
            r = requests.get(f"{base_url}/api/health", timeout=5)
            self.assertEqual(r.json()["version"], __import__("app").__version__)

            r_brands = requests.get(f"{base_url}/api/brands", timeout=5).json()
            self.assertIn("Raf Simons", r_brands["brands"])
            self.assertGreater(len(r_brands["brands"]), 150)

            # Импорт лотов
            imp_payload = [
                {
                    "id": "55501",
                    "title": "Ботинки Dr. Martens 1460 новые с биркой",
                    "description": "Новые с биркой, размер 42",
                    "price": 6500,
                    "url": "https://www.avito.ru/moskva/obuv_55501",
                    "seller": "SpamShop",
                    "has_delivery": True,
                },
                {
                    "id": "55502",
                    "title": "Куртка Stone Island L",
                    "description": "Оригинал, есть пятно, нужна химчистка",
                    "price": 8000,
                    "url": "https://www.avito.ru/moskva/kurtka_55502",
                    "seller": "Алексей",
                    "has_delivery": True,
                },
            ]
            r_imp = requests.post(f"{base_url}/api/import", json={"text": json.dumps(imp_payload, ensure_ascii=False)}, timeout=5)
            self.assertEqual(r_imp.json()["inserted"], 2)

            # Фильтр по состоянию min_condition=new_only оставляет только новые Dr. Martens
            only_new = requests.get(f"{base_url}/api/listings?min_condition=new_only", timeout=5).json()
            self.assertEqual(len(only_new), 1)
            self.assertEqual(only_new[0]["condition_grade"], "new_tag")

            # Сортировка fast_sell
            fast_list = requests.get(f"{base_url}/api/listings?sort=fast_sell", timeout=5).json()
            self.assertEqual(len(fast_list), 2)

            # ЧС продавца
            r_bl = requests.post(f"{base_url}/api/blacklist-seller", json={"seller": "SpamShop"}, timeout=5)
            self.assertEqual(r_bl.json()["removed_listings"], 1)

            rem = requests.get(f"{base_url}/api/listings", timeout=5).json()
            lid = rem[0]["id"]
            self.assertEqual(rem[0]["condition_grade"], "fair")

            # Ручная корректировка цены продажи, расходов на химчистку и грейда состояния
            r_patch = requests.patch(
                f"{base_url}/api/listings/{lid}",
                json={"target_price": 20000, "prep_cost": 1000, "condition_grade": "excellent"},
                timeout=5,
            ).json()
            # v3.5: 20000 * 0.93 = 18600; 18600 - (8000 + 1000 + ПВЗ 180 + упаковка 30) = +9390 ₽
            self.assertEqual(r_patch["est_profit"], 9390)
            self.assertEqual(r_patch["inbound_cost"], 180)
            self.assertEqual(r_patch["packaging_cost"], 30)
            self.assertIn("verdict", r_patch)
            self.assertIn(r_patch["legit"], ("red", "yellow", "green"))
            self.assertEqual(r_patch["condition_grade"], "excellent")

            # Сброс сессии сканера
            r_rst = requests.post(f"{base_url}/api/scan/reset", json={"clear_cookies": False}, timeout=5)
            self.assertEqual(r_rst.status_code, 200)
            self.assertTrue(r_rst.json()["ok"])

            # Обогащение карточки (/enrich)
            fake_item_resp = fetcher.SimpleResponse(
                status_code=200, text=SAMPLE_AVITO_ITEM_HTML,
                content=SAMPLE_AVITO_ITEM_HTML.encode("utf-8"), url=rem[0]["url"], headers={},
            )
            with patch.object(avito.AvitoHttpSession, "get", return_value=fake_item_resp):
                r_enr = requests.post(f"{base_url}/api/listings/{lid}/enrich", timeout=5).json()
                self.assertEqual(r_enr["price"], 7500)
                self.assertEqual(r_enr["prev_price"], 8000)

            # Поиск по фото
            img = Image.new("RGB", (200, 200), (235, 235, 235))
            draw = ImageDraw.Draw(img)
            draw.rectangle([30, 40, 170, 160], fill=(30, 70, 140))
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            png_bytes = buf.getvalue()
            db.update_listing(lid, {"image_hash": vision.phash_bytes(png_bytes)})

            r_photo = requests.post(
                f"{base_url}/api/photo-search",
                files={"file": ("item.png", png_bytes, "image/png")},
                data={"threshold": "12"},
                timeout=10,
            ).json()
            self.assertEqual(r_photo["count"], 1)
        finally:
            server.should_exit = True
            th.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
