"""
Тесты Auto-Avito v4.6 «Без деталей»: бирки, патчи, нашивки, бегунки, пуговицы, шнурки, стельки, коробки, пакеты,
вешалки и прочие детали, которые продают ОТДЕЛЬНО от вещи, — мусор. Вещи «с патчем», «с бирками», «в коробке» — нет.
"""
import unittest

from app import db, matcher
from tests.test_v45 import TmpBase, _card, _visible
from tests.corpus_v45 import GOOD

JUNK_TITLES = [
    "Бирка Stone Island", "Бирка от куртки Stone Island оригинал", "Патч Stone Island", "Патч компас Stone Island оригинал",
    "Нашивка Stone Island", "Шеврон Stone Island", "Бегунок молнии Moncler", "Бегунки для куртки The North Face",
    "Молния YKK", "Пуговицы Burberry", "Коробка Nike", "Коробка от кроссовок Jordan", "Пакет Supreme",
    "Шнурки Off-White", "Стельки Nike", "Пыльник Louis Vuitton", "Вешалка Moncler", "Stone Island патч",
    "Компас Stone Island", "Badge Stone Island", "Stone Island badge оригинал", "Навесная бирка Moncler",
    "Ярлык Stone Island", "Пряжка Gucci", "Собачка молнии Arcteryx", "Оригинальная бирка Stone Island",
    "Новые шнурки Off-White", "Фирменный пакет Nike", "Stone Island бирка от куртки", "Moncler бегунок для пуховика",
    "Патчи Stone Island 2 шт", "Пуговицы для пальто Max Mara", "Значок Stone Island", "Брелок Supreme",
]
GOOD_TITLES = [
    "Худи Stone Island с патчем", "Кофта Stone Island новая с бирками", "Куртка Moncler без бирок",
    "Кроссовки Nike в коробке", "Stone Island кофта с компасом", "Stone Island на молнии",
    "Футболка Stone Island патч на груди", "Свитшот Stone Island, патч, бирки", "Брюки Adidas на кнопках",
    "Новые кроссовки Jordan 1 с коробкой и бирками", "Слайдеры Nike", "Джинсы Levis 501 с биркой",
    "Олимпийка Adidas молния", "Stone Island соу шелл с бейджем", "Кеды Converse шнурки новые",
    "Stone Island новая бирки", "Stone Island оригинал, бирки на месте", "Adidas Samba коробка чек",
    "Moncler Maya оригинал бирки", "Asics Gel Kayano 14 коробка", "Arcteryx Beta LT бирки",
    "Salomon XT-6 полный комплект коробка", "Nike Air Force 1 коробка",
]


class PartsTitleTest(unittest.TestCase):
    def test_01_parts_are_junk(self):
        for t in JUNK_TITLES:
            junk, reason = matcher.is_junk_listing({"title": t, "price": 1500})
            self.assertTrue(junk, t)

    def test_02_items_with_parts_are_not_junk(self):
        for t in GOOD_TITLES:
            self.assertEqual(matcher.part_title(t), "", t)
            junk, reason = matcher.is_junk_listing({"title": t, "price": 5000, "description": "Носил сезон, размер L"})
            self.assertFalse(junk, (t, reason))

    def test_03_descriptions(self):
        cases = [
            ("Stone Island оригинал", "Продаю патч с кофты, сама кофта продана", True),
            ("Stone Island", "Вещи нет, только бирка", True),
            ("Moncler", "Продам бегунки оригинал", True),
            ("Stone Island", "Бегунки отдельно, 2 шт", True),
            ("Кроссовки Nike", "Продам коробку и кроссовки, носил месяц", False),
            ("Кроссовки Nike", "Продам коробку с кроссовками", False),
            ("Худи Supreme", "Отдам пакет в подарок", False),
            ("Худи Stone Island", "Нашивка отдельно не продается, только с кофтой", False),
            ("Куртка Stone Island", "Патч на месте, бирки, чек", False),
        ]
        for t, d, exp in cases:
            self.assertEqual(matcher.is_junk_listing({"title": t, "description": d, "price": 3000})[0], exp, (t, d))


class CorpusAndDbTest(TmpBase):
    def test_04_corpus_still_shown(self):
        shown = _visible([_card(i, *t) for i, t in enumerate(GOOD)])
        self.assertGreaterEqual(len(shown), len(GOOD) - 2)

    def test_05_purge_stored_parts(self):
        for i, t in enumerate(["Бирка Stone Island", "Худи Stone Island с патчем", "Коробка Nike", "Носки Nike", "Патч Stone Island"]):
            lid, _ = db.upsert_listing({"source": "avito", "external_id": f"z{i}", "title": t, "price": 1000,
                                        "url": f"https://www.avito.ru/x_{i}", "category": "clothing"})
            if t == "Патч Stone Island":
                db.update_listing(lid, {"favorite": 1})
        self.assertEqual(db.purge_part_listings(), 3)
        left = sorted(x["title"] for x in db.list_listings(include_banned=True, limit=50))
        self.assertEqual(left, ["Патч Stone Island", "Худи Stone Island с патчем"])


if __name__ == "__main__":
    unittest.main()
