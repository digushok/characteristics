"""Цена для покупателя — из «Статистики Ozon»: медиана «оплачено покупателем» по последним заказам."""
import os
import sqlite3
import sys
import tempfile
import unittest

os.environ.setdefault("OZON_CHARS_DATA", tempfile.mkdtemp())
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import statdb as SD  # noqa: E402
from tests.test_statdb import make_db  # noqa: E402

MSK = ("Москва", "Москва")


def add_orders(path, orders):
    """orders: (sku, время, цена продавца, оплачено, статус, (кластер отгрузки, кластер доставки))."""
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE hist_posting_item (shop TEXT, posting_number TEXT, scheme TEXT, sku INTEGER, created_at TEXT, "
              "date_msk TEXT, status TEXT, quantity REAL, price REAL, customer_price REAL)")
    c.execute("CREATE TABLE hist_posting (shop TEXT, posting_number TEXT, status TEXT, cluster_from TEXT, cluster_to TEXT)")
    for i, (sku, at, price, paid, status, cl) in enumerate(orders):
        c.execute("INSERT INTO hist_posting_item VALUES ('disc',?,'FBO',?,?,?,?,1,?,?)",
                  (str(i), sku, at, at[:10], status, price, paid))
        c.execute("INSERT INTO hist_posting VALUES ('disc',?,?,?,?)", (str(i), status, *cl))
    c.commit()
    c.close()


class Buyer(unittest.TestCase):
    def _get(self, orders, prods=({"id": 1, "sku": "5"},)):
        path = make_db({5: ("k", "К")})
        add_orders(path, orders)
        return SD.product_buyer_prices({"client_id": "111", "ozon_data_db": path}, list(prods))

    def test_median_of_current_price(self):
        def o(h, price, paid, status="delivering", cl=("Казань", "Уфа")):
            return 5, f"2026-12-24T{h:02d}:00:00Z", price, paid, status, cl
        got, info = self._get([
            o(5, 3000, 9999),                               # прошлая цена продавца
            o(6, 2000, 900), o(7, 2000, 940), o(8, 2000, 1000),
            o(9, 2000, 1, "delivering"),                    # за 1 ₽
            o(9, 2000, 5000, "cancelled"),
            o(10, 2000, 5000, cl=("Казань", "Минск, Беларусь")),
        ])
        self.assertEqual(got[1], {"p": 940, "seller": 2000, "n": 3, "near": 0, "at": "24.12 11:00"})
        self.assertEqual(info["state"], "ok")

    def test_moscow_first(self):
        got, _ = self._get([(5, f"2026-12-24T0{h}:00:00Z", 2000, paid, "delivering", cl)
                            for h, paid, cl in ((1, 900, MSK), (2, 910, MSK), (3, 920, MSK), (4, 700, ("Уфа", "Уфа")))])
        self.assertEqual((got[1]["p"], got[1]["n"], got[1]["near"]), (910, 3, 3))

    def test_no_table(self):
        got, info = SD.product_buyer_prices({"client_id": "111", "ozon_data_db": make_db({5: ("k", "К")})}, [{"id": 1, "sku": "5"}])
        self.assertEqual((got, info["state"]), ({}, "error"))


if __name__ == "__main__":
    unittest.main()
