"""Партии из базы «Статистики Ozon» (группы SKU), магазин по Client-Id, товары без группы не меняются."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest

os.environ["OZON_CHARS_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import engine as E  # noqa: E402
import statdb as SD  # noqa: E402
import storage as ST  # noqa: E402
import volumes as VO  # noqa: E402

KEY, ATTR = "17028741:93229", 4383


def make_db(groups, extra_shop=True):
    """groups: {sku: (group_key, group_name)} магазина disc. Схема — как в ozondata/db.py (нужные колонки)."""
    d = tempfile.mkdtemp()
    path = os.path.join(d, "ozon.db")
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE sku_groups (shop TEXT, sku INTEGER, offer_id TEXT, group_key TEXT, source TEXT, "
              "collected_at TEXT, group_name TEXT, PRIMARY KEY (shop, sku))")
    c.execute("CREATE TABLE dim_product (shop TEXT, product_id INTEGER, sku INTEGER, offer_id TEXT, name TEXT)")
    c.execute("CREATE TABLE dim_shop (shop TEXT PRIMARY KEY, name TEXT, enabled INTEGER, updated_at TEXT)")
    for sku, (k, n) in groups.items():
        c.execute("INSERT INTO sku_groups VALUES ('disc', ?, '', ?, 'auto', '2026-12-01', ?)", (sku, k, n))
    if extra_shop:
        c.execute("INSERT INTO sku_groups VALUES ('bir', 1, '', 'x', 'auto', '2026-12-01', 'x')")
    c.execute("INSERT INTO dim_shop VALUES ('disc', 'Discon', 1, ''), ('bir', 'birshop', 1, '')")
    c.commit()
    c.close()
    with open(os.path.join(d, "shops.json"), "w", encoding="utf-8") as f:
        json.dump({"shops": [{"code": "disc", "name": "Discon", "client_id": "111"},
                             {"code": "bir", "name": "birshop", "client_id": "222"}]}, f)
    return path


class Stat(unittest.TestCase):
    def setUp(self):
        self.p = ST.new_profile("Демо со Статистикой", demo=True)
        self.cat = E.load_catalog(self.p["id"])
        self.prods = [x for x in self.cat["products"] if E.cat_key(x) == KEY]
        self.prods.sort(key=lambda x: x["created_at"])

    def _view(self, groups, **prof):
        path = make_db(groups)

        def fn(q):
            q["ozon_data_db"] = path
            q["client_id"] = "111"
            q.update(prof)
        ST.update_profile(self.p["id"], fn)
        return E.category_view(self.p["id"], KEY, ATTR)

    def test_groups_from_stat(self):
        # две группы: старые карточки — «старая», остальные кроме двух последних — «новая»
        old, new, missing = self.prods[:10], self.prods[10:-2], self.prods[-2:]
        g = {int(x["sku"]): ("old", "Карта памяти 01.11.2026") for x in old}
        g.update({int(x["sku"]): ("new", "Карта памяти 20.11.2026") for x in new})
        v = self._view(g)
        self.assertEqual(v["stat"]["shop"], "disc")
        self.assertEqual(v["stat"]["error"], "")
        ids = [b["id"] for b in v["batches"]]
        self.assertEqual(ids, ["s:new", "s:old", VO.NO_BATCH])
        self.assertEqual(v["batches"][0]["n"], 2)
        self.assertEqual(v["batches"][0]["name"], "Карта памяти 20.11.2026")
        self.assertTrue(v["batches"][2]["none"])
        miss = {x["id"] for x in missing}
        for r in v["rows"]:
            if r["pid"] in miss:
                self.assertEqual(r["batch"], VO.NO_BATCH)
                self.assertFalse(r["managed"])
                self.assertEqual(r["cands"], [])
                self.assertIsNone(v["plan"].get(str(r["pid"])))
        # группа «Статистики» с повтором объёма остаётся одной партией, без деления по 7 штук
        self.assertEqual(sum(1 for r in v["rows"] if r["batch"] == "s:new"), len(new))

    def test_no_db(self):
        ST.update_profile(self.p["id"], lambda q: q.update(ozon_data_db="/nope/ozon.db"))
        v = E.category_view(self.p["id"], KEY, ATTR)
        self.assertIn("Нет базы", v["stat"]["error"])
        self.assertEqual([b["id"] for b in v["batches"]], [VO.NO_BATCH])
        self.assertEqual([k for k, x in v["plan"].items() if x is not None], [])

    def test_pick_shop(self):
        path = make_db({})
        self.assertEqual(SD.pick_shop(path, {"client_id": "222"})[0], "bir")
        self.assertEqual(SD.pick_shop(path, {"client_id": "x", "ozon_data_shop": "disc"})[0], "disc")
        with self.assertRaises(SD.StatError):
            SD.pick_shop(path, {"client_id": "999"})

    def test_by_product_id(self):
        path = make_db({5: ("k", "К")}, extra_shop=False)
        c = sqlite3.connect(path)
        c.execute("INSERT INTO dim_product VALUES ('disc', 77, 5, '', '')")
        c.commit()
        c.close()
        g = SD.groups(path, "disc")
        self.assertEqual(SD.key_of(g, {"id": 77, "sku": "999"}), "k")
        self.assertEqual(SD.key_of(g, {"id": 1, "sku": "5"}), "k")
        self.assertIsNone(SD.key_of(g, {"id": 2, "sku": "6"}))

    def test_read_only(self):
        path = make_db({})
        c = SD.connect(path)
        with self.assertRaises(sqlite3.OperationalError):
            c.execute("DELETE FROM sku_groups")
        c.close()


if __name__ == "__main__":
    unittest.main()
