"""
Полное сквозное тестирование Auto-Avito v2.0 (БД, миграции, парсер Avito,
фильтр мусора, детектор нюансов, размерные границы, расчёт маржи, pHash и все API).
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

from app import avito, config, db, importer, main, matcher, scheduler, settings, vision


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
  <meta itemprop="description" content="Оригинал из Европы, не реплика, размер 43 EUR, коробка в комплекте." />
  <div data-marker="item-specific-params">43</div>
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

SAMPLE_AVITO_ITEM_HTML = """
<html><body>
  <h1 data-marker="item-view/title-info">Куртка Stone Island оригинал L</h1>
  <meta itemprop="price" content="7500" />
  <span data-marker="item-view/item-price">7 500 <span>9 000</span></span>
  <div data-marker="item-view/item-description">Полное описание с замерами груди 58 см, оригинал CLG 123456789.</div>
  <div data-marker="item-view/item-params">Размер: 50 (L)</div>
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
        self.p_db.start()
        self.p_set.start()
        self.p_cook.start()

        db.init_db()

    def tearDown(self):
        self.p_db.stop()
        self.p_set.stop()
        self.p_cook.stop()
        self.tmp.cleanup()

    def test_01_legacy_db_migration(self):
        """Проверка безопасной миграции старой БД v0.3 (без колонок category/prev_price/images)."""
        legacy_path = self.base / "legacy.db"
        conn = sqlite3.connect(legacy_path)
        conn.executescript("""
            CREATE TABLE filters (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, enabled INTEGER DEFAULT 1);
            CREATE TABLE listings (id INTEGER PRIMARY KEY AUTOINCREMENT, filter_id INTEGER, source TEXT, external_id TEXT, title TEXT, price INTEGER, status TEXT DEFAULT 'new', url TEXT, created_at TEXT);
            INSERT INTO listings (source, external_id, title, price, status, url) VALUES ('demo_stream', 'demo-1', 'Fake Demo', 1000, 'new', 'https://www.avito.ru/example/1');
            INSERT INTO listings (source, external_id, title, price, status, url) VALUES ('avito', '99988877', 'Real Carhartt Jacket', 5000, 'watch', 'https://www.avito.ru/moskva/item_99988877');
        """)
        conn.commit()
        conn.close()

        with patch.object(db, "DB_PATH", legacy_path):
            db.init_db()
            rows = db.list_listings()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["external_id"], "99988877")
            self.assertEqual(rows[0]["status"], "watch")

    def test_02_url_builder_and_query_planner(self):
        """Проверка формирования URL Avito с pmin/pmax/d=1 и кириллических алиасов."""
        u = avito._build_avito_search_url(
            "Москва", "Stone Island", sort_avito="date", page=1,
            min_price=1500, max_price=12000, only_delivery=True,
        )
        self.assertIn("/moskva/odezhda_obuv_aksessuary?", u)
        self.assertIn("cd=1", u)
        self.assertIn("d=1", u)
        self.assertIn("pmin=1500", u)
        self.assertIn("pmax=12000", u)
        self.assertIn("s=104", u)
        self.assertNotIn("p=1", u)

        # Проверка защиты от 1-рублёвого мусора при пустом min_price
        u2 = avito._build_avito_search_url("all", "Nike", page=2)
        self.assertIn("pmin=300", u2)
        self.assertIn("p=2", u2)
        self.assertNotIn("cd=1", u2)

        # Проверка добора русского написания бренда
        qs = avito._plan_queries("Stone Island", item_type="clothing", expand_cyrillic=True)
        self.assertIn("Stone Island", qs)
        self.assertIn("стоун айленд", qs)

    def test_03_html_parser_junk_nuances_and_size_boundaries(self):
        """Проверка парсера карточек, слайдера фото, скидочных цен, нюансов и точных границ размера."""
        parsed = avito._parse_search_html(SAMPLE_AVITO_SEARCH_HTML)
        self.assertEqual(len(parsed), 4)

        c1 = parsed[0]
        self.assertEqual(c1["external_id"], "4000001")
        self.assertEqual(c1["price"], 8500)  # НЕ 850014000!
        self.assertEqual(len(c1["images"]), 3)
        self.assertTrue(c1["has_delivery"])
        self.assertEqual(c1["seller"], "Алексей")
        self.assertEqual(c1["seller_rating"], "4,9")

        # Детектор нюансов: «без пятен и нюансов» игнорируется, а «зацепка» ловится!
        nuances = matcher.detect_nuances(c1["title"], c1["description"])
        self.assertEqual(nuances, ["зацепка"])

        # «обмен не интересует» НЕ считается мусором
        junk1, _ = matcher.is_junk_listing(c1)
        self.assertFalse(junk1)

        # « не реплика » во 2-й карточке НЕ считается мусором
        c2 = parsed[1]
        junk2, _ = matcher.is_junk_listing(c2)
        self.assertFalse(junk2)
        self.assertEqual(matcher.classify_item_type(c2["title"], c2["description"], c2["params"]), "footwear")
        self.assertEqual(matcher.extract_size(c2["title"], c2["description"], c2["params"]), "43")

        # 3-я и 4-я карточки (реплика 1:1 + пакет ЦУМ) отсекаются как мусор
        self.assertTrue(matcher.is_junk_listing(parsed[2])[0])
        self.assertTrue(matcher.is_junk_listing(parsed[3])[0])

        # Проверка точных границ размера: фильтр size="M" НЕ должен срабатывать на "Stone Island" (размер L)
        c1["brand"] = "Stone Island"
        c1["category"] = "clothing"
        c1["size"] = matcher.extract_size(c1["title"], c1["description"], c1["params"])
        self.assertEqual(c1["size"], "50 (L)")

        _, _, passed_wrong_size = matcher.score_against_filter(c1, {"size": "M"})
        self.assertFalse(passed_wrong_size)

        score_ok, _, passed_right_size = matcher.score_against_filter(c1, {"size": "L", "brands": "стоун айленд"})
        self.assertTrue(passed_right_size)
        self.assertGreaterEqual(score_ok, 75)

    def test_04_price_drop_and_profit_roi_math(self):
        """Проверка отслеживания падения цены при повторном скане и расчёта маржи/ROI."""
        lid, is_new = db.upsert_listing({
            "source": "avito",
            "external_id": "777001",
            "title": "Худи Stone Island оригинал",
            "price": 10000,
            "brand": "Stone Island",
            "category": "clothing",
            "url": "https://www.avito.ru/moskva/item_777001",
            "score": 70,
        })
        self.assertTrue(is_new)
        db.update_listing(lid, {"status": "watch", "note": "Жду скидку", "target_price": 18000})

        # Повторный скан: продавец снизил цену с 10 000 до 7 500 ₽!
        lid2, is_new2 = db.upsert_listing({
            "source": "avito",
            "external_id": "777001",
            "title": "Худи Stone Island оригинал",
            "price": 7500,
            "brand": "Stone Island",
            "category": "clothing",
            "url": "https://www.avito.ru/moskva/item_777001",
            "score": 70,
        })
        self.assertEqual(lid, lid2)
        self.assertFalse(is_new2)

        row = db.get_listing(lid, commission_pct=7.0)
        self.assertEqual(row["status"], "watch")  # статус не затёрся!
        self.assertEqual(row["note"], "Жду скидку")  # заметка не затёрлась!
        self.assertEqual(row["prev_price"], 10000)
        self.assertEqual(row["price"], 7500)
        self.assertEqual(row["price_drop"], 2500)
        self.assertEqual(row["price_drop_pct"], 25)
        self.assertEqual(row["score"], 82)  # +12 бонус за скидку!
        # Расчёт маржи: 18000 * 0.93 = 16740; 16740 - 7500 = +9240 ₽
        self.assertEqual(row["est_profit"], 9240)
        self.assertEqual(row["est_roi"], 123)

        # Перевод в «Продано» учитывает чистую прибыль в статистике
        db.update_listing(lid, {"status": "sold"})
        st = db.get_stats(commission_pct=7.0)
        self.assertEqual(st["realized_profit"], 9240)
        self.assertEqual(st["price_drops"], 1)

    def test_05_vision_phash_and_api_endpoints(self):
        """Проверка 64-битного pHash, импорта JSON/CSV, обогащения карточки, ЧС продавцов и всех реальных HTTP API."""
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
            # Health, главная HTML и справочники брендов
            r = requests.get(f"{base_url}/api/health", timeout=5)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["version"], "2.0.0")

            r_idx = requests.get(f"{base_url}/", timeout=5)
            self.assertEqual(r_idx.status_code, 200)
            self.assertIn("Auto-Avito", r_idx.text)

            r_brands = requests.get(f"{base_url}/api/brands", timeout=5)
            self.assertGreater(len(r_brands.json()["brands"]), 80)

            # Импорт JSON
            imp_payload = [
                {
                    "id": "55501",
                    "title": "Ботинки Dr. Martens 1460 оригинал",
                    "description": "Натуральная кожа, размер 42",
                    "price": 6500,
                    "url": "https://www.avito.ru/moskva/obuv_55501",
                    "seller": "SpamShop",
                    "has_delivery": True,
                },
                {
                    "id": "55502",
                    "title": "Куртка Stone Island L",
                    "description": "Оригинал",
                    "price": 9000,
                    "url": "https://www.avito.ru/moskva/kurtka_55502",
                    "seller": "Алексей",
                    "has_delivery": True,
                },
            ]
            r_imp = requests.post(
                f"{base_url}/api/import",
                json={"text": json.dumps(imp_payload, ensure_ascii=False)},
                timeout=5,
            )
            self.assertEqual(r_imp.status_code, 200)
            self.assertEqual(r_imp.json()["inserted"], 2)

            # Проверка CSV экспорта и повторного CSV импорта с разделителем ';'
            csv_resp = requests.get(f"{base_url}/api/export/listings.csv", timeout=5)
            self.assertEqual(csv_resp.status_code, 200)
            csv_text = csv_resp.content.decode("utf-8")
            self.assertIn("Чистая маржа", csv_text)
            cnt_csv, warns_csv = importer.import_text(csv_text)
            self.assertEqual(warns_csv, [])
            self.assertEqual(cnt_csv, 2)

            # Проверка ЧС продавцов
            r_bl = requests.post(f"{base_url}/api/blacklist-seller", json={"seller": "SpamShop"}, timeout=5)
            self.assertEqual(r_bl.status_code, 200)
            self.assertEqual(r_bl.json()["removed_listings"], 1)

            remaining = requests.get(f"{base_url}/api/listings", timeout=5).json()
            self.assertEqual(len(remaining), 1)
            lid = remaining[0]["id"]

            # Проверка обогащения карточки с Avito (/enrich) с моком сети
            fake_resp = avito.fetcher.SimpleResponse(
                status_code=200,
                text=SAMPLE_AVITO_ITEM_HTML,
                content=SAMPLE_AVITO_ITEM_HTML.encode("utf-8"),
                url=remaining[0]["url"],
                headers={},
            )
            with patch.object(avito.AvitoHttpSession, "get", return_value=fake_resp):
                r_enr = requests.post(f"{base_url}/api/listings/{lid}/enrich", timeout=5)
                self.assertEqual(r_enr.status_code, 200)
                enr_data = r_enr.json()
                self.assertEqual(enr_data["price"], 7500)
                self.assertEqual(enr_data["prev_price"], 9000)
                self.assertEqual(len(enr_data["images"]), 2)
                self.assertIn("CLG 123456789", enr_data["description"])

            # Проверка поиска по фото (реальный multipart upload PNG)
            img = Image.new("RGB", (240, 240), (240, 240, 240))
            draw = ImageDraw.Draw(img)
            draw.rectangle([40, 50, 200, 190], fill=(25, 60, 130))
            draw.ellipse([90, 90, 150, 150], fill=(220, 180, 40))
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            png_bytes = buf.getvalue()

            h = vision.phash_bytes(png_bytes)
            self.assertEqual(len(h), 16)
            db.update_listing(lid, {"image_hash": h})

            r_photo = requests.post(
                f"{base_url}/api/photo-search",
                files={"file": ("jacket.png", png_bytes, "image/png")},
                data={"threshold": "12"},
                timeout=10,
            )
            self.assertEqual(r_photo.status_code, 200)
            pdata = r_photo.json()
            self.assertEqual(pdata["count"], 1)
            self.assertEqual(pdata["matches"][0]["distance"], 0)
            self.assertEqual(pdata["matches"][0]["similarity"], 100.0)

            # Проверка журналов, статусов и фильтров
            self.assertEqual(requests.get(f"{base_url}/api/scan/status", timeout=5).status_code, 200)
            self.assertEqual(requests.get(f"{base_url}/api/scan/logs", timeout=5).status_code, 200)
            self.assertEqual(requests.get(f"{base_url}/api/feed-brands", timeout=5).status_code, 200)
            self.assertEqual(requests.get(f"{base_url}/api/stats", timeout=5).status_code, 200)
        finally:
            server.should_exit = True
            th.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
