"""Продажи по FBO у товаров — из «Статистики Ozon»."""
import os
import sys
import tempfile
import unittest

os.environ.setdefault("OZON_CHARS_DATA", tempfile.mkdtemp())
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import engine as E  # noqa: E402
import statdb as SD  # noqa: E402
import storage as ST  # noqa: E402
from tests.test_statdb import ATTR, KEY, make_db  # noqa: E402
from tests.test_stocks import add_stock  # noqa: E402


class Sales(unittest.TestCase):
    prof = {"client_id": "111"}

    def test_sales(self):
        path = make_db({5: ("k", "К")})
        add_stock(path, cards=[(2, 12, 0), (4, 5, 0)], orders=[
            (5, "2026-09-01T10:00:00Z", 2, "delivered", "FBO"), (5, "2026-12-20T10:00:00Z", 1, "delivering", "FBO"),
            (12, "2026-12-21T10:00:00Z", 1, "cancelled", "FBO"), (12, "2026-12-21T10:00:00Z", 1, "delivered", "FBS")])
        got, info = SD.product_sales(dict(self.prof, ozon_data_db=path),
                                     [{"id": 1, "sku": "5"}, {"id": 2, "sku": "12"}, {"id": 3, "sku": "13"}, {"id": 4, "sku": ""}])
        sold = {"q": 3, "last": "2026-12-20"}
        self.assertEqual(got, {1: sold, 2: {"q": 0, "last": ""}, 4: sold})       # 3 — «Статистика» его не знает
        self.assertEqual(info, {"state": "ok", "since": "2026-09-01", "note": ""})

    def test_no_orders_in_db(self):
        path = make_db({5: ("k", "К")})
        got, info = SD.product_sales(dict(self.prof, ozon_data_db=path), [{"id": 1, "sku": "5"}])
        self.assertEqual((got, info["state"]), ({}, "error"))

    def test_view(self):
        p = ST.new_profile("Продажи", demo=True)
        E.load_catalog(p["id"])
        v = E.category_view(p["id"], KEY, ATTR)
        self.assertEqual(v["sales"]["state"], "demo")
        self.assertTrue(all(r["sales"] for r in v["rows"]))


if __name__ == "__main__":
    unittest.main()
