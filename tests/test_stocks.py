"""Остаток у товаров — из «Статистики Ozon»: последний снимок минус заказы после него."""
import os
import sqlite3
import sys
import tempfile
import unittest

os.environ.setdefault("OZON_CHARS_DATA", tempfile.mkdtemp())
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import engine as E  # noqa: E402
import statdb as SD  # noqa: E402
import storage as ST  # noqa: E402
from tests.test_statdb import ATTR, KEY, make_db  # noqa: E402

AT = "2026-12-24T05:10:00Z"


def add_stock(path, snaps=(), orders=(), cards=()):
    """snaps: (день, время, sku, кластер, склад, доступно, в пути); orders: (sku, время, шт, статус, схема);
    cards: (product_id, sku, stock_fbo). Колонки — как в ozondata/db.py."""
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE snap_stock_cluster (shop TEXT, date_msk TEXT, snapshot_at TEXT, sku INTEGER, cluster_id INTEGER, "
              "warehouse_id INTEGER, cluster_name TEXT, available INTEGER, transit INTEGER, requested INTEGER, replenishment INTEGER)")
    c.execute("CREATE TABLE hist_posting_item (shop TEXT, scheme TEXT, sku INTEGER, created_at TEXT, date_msk TEXT, "
              "status TEXT, quantity REAL)")
    c.execute("ALTER TABLE dim_product ADD COLUMN stock_fbo INTEGER")
    for d, at, sku, cl, wh, a, w in snaps:
        c.execute("INSERT INTO snap_stock_cluster VALUES ('disc',?,?,?,1,?,?,?,?,0,NULL)", (d, at, sku, wh, cl, a, w))
    for sku, at, n, status, scheme in orders:
        c.execute("INSERT INTO hist_posting_item VALUES ('disc',?,?,?,?,?,?)", (scheme, sku, at, at[:10], status, n))
    for pid, sku, n in cards:
        c.execute("INSERT INTO dim_product VALUES ('disc',?,?,'','',?)", (pid, sku, n))
    c.commit()
    c.close()


class Stocks(unittest.TestCase):
    prof = {"client_id": "111"}

    def _get(self, prods, **kw):
        path = make_db({5: ("k", "К")})
        add_stock(path, **kw)
        return SD.product_stocks(dict(self.prof, ozon_data_db=path), prods)

    def test_last_snapshot_minus_orders(self):
        got, info = self._get(
            [{"id": 1, "sku": "5"}],
            snaps=[("2026-12-23", "2026-12-23T05:10:00Z", 5, "Москва", 1, 99, 0),
                   ("2026-12-24", AT, 5, "Москва", 1, 10, 0), ("2026-12-24", AT, 5, "Москва", 2, 5, 4),
                   ("2026-12-24", AT, 5, "Казань", 3, 20, 0), ("2026-12-24", AT, 5, "Уфа", 4, 0, 7)],
            orders=[(5, "2026-12-24T05:09:59Z", 1, "delivering", "FBO"), (5, "2026-12-24T06:00:00.5Z", 2, "delivering", "FBO"),
                    (5, "2026-12-24T07:00:00Z", 1, "cancelled", "FBO"), (5, "2026-12-24T07:00:00Z", 1, "delivering", "FBS")])
        self.assertEqual(got[1], {"q": 33, "way": 11, "sold": 2, "at": "24.12 08:10", "cl": [["Казань", 20], ["Москва", 15]]})
        self.assertEqual(info, {"state": "ok", "at": "24.12 08:10", "note": ""})

    def test_not_below_zero(self):
        got, _ = self._get([{"id": 1, "sku": "5"}], snaps=[("2026-12-24", AT, 5, "Москва", 1, 2, 0)],
                           orders=[(5, "2026-12-24T06:00:00Z", 5, "delivering", "FBO")])
        self.assertEqual((got[1]["q"], got[1]["sold"]), (0, 2))

    def test_absent_in_snapshot(self):
        # по карточке 0 — распродан; по карточке есть или карточки нет — неизвестно; без SKU — по ID товара
        got, _ = self._get([{"id": 1, "sku": "11"}, {"id": 2, "sku": "12"}, {"id": 3, "sku": "13"}, {"id": 4, "sku": ""}],
                           snaps=[("2026-12-24", AT, 5, "Москва", 1, 2, 0)], cards=[(1, 11, 0), (2, 12, 8), (4, 5, 2)])
        self.assertEqual({k: x["q"] for k, x in got.items()}, {1: 0, 4: 2})

    def test_no_stock_in_db(self):
        got, info = SD.product_stocks(dict(self.prof, ozon_data_db=make_db({5: ("k", "К")})), [{"id": 1, "sku": "5"}])
        self.assertEqual((got, info["state"]), ({}, "error"))

    def test_view(self):
        p = ST.new_profile("Остатки", demo=True)
        prods = [x for x in E.load_catalog(p["id"])["products"] if E.cat_key(x) == KEY]
        v = E.category_view(p["id"], KEY, ATTR)
        self.assertEqual(v["stock"]["state"], "demo")
        self.assertTrue(all(r["stock"] for r in v["rows"]))
        sku = int(prods[0]["sku"])
        path = make_db({sku: ("k", "К")})
        add_stock(path, snaps=[("2026-12-24", AT, sku, "Москва", 1, 7, 0)])
        ST.update_profile(p["id"], lambda q: q.update(ozon_data_db=path, client_id="111"))
        for attr in (ATTR, E.PRICE_ATTRS[0]["id"]):        # и у объёма, и у текстовых/цен
            rows = {r["pid"]: r["stock"] for r in E.category_view(p["id"], KEY, attr)["rows"]}
            self.assertEqual(rows[prods[0]["id"]]["q"], 7)
            self.assertIsNone(rows[prods[1]["id"]])


if __name__ == "__main__":
    unittest.main()
