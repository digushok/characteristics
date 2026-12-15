"""1.11.0: «Предельная цена» и «Себестоимость» — пункты меню; список меню «Характеристика» из «Настроек»."""
import os
import sys
import tempfile
import unittest

os.environ["OZON_CHARS_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import engine as E  # noqa: E402
import storage as ST  # noqa: E402
from ozon_api import OzonError  # noqa: E402

KEY = "17028741:93229"


def vals(t):
    return [{"dictionary_value_id": 0, "value": t}]


class Prices(unittest.TestCase):
    def setUp(self):
        self.p = ST.new_profile("Демо", demo=True)
        ST.set_current(self.p["id"])
        E.load_catalog(self.p["id"])
        self.log = []
        self.pr = lambda *a: self.log.append(a)

    def view(self, aid):
        return A.api_category_view({"key": KEY, "attr_id": aid})

    def test_price_text(self):
        self.assertEqual(E.price_text("1 299,50"), "1299.5")
        self.assertEqual(E.price_text(1299.0), "1299")
        self.assertEqual(E.price_text("0"), "")
        self.assertEqual(E.price_text("abc"), "")

    def test_items_in_menu_and_view(self):
        r = A.api_category_attrs({"key": KEY})
        names = {a["id"]: a["name"] for a in r["attrs"]}
        self.assertEqual((names[-1], names[-2]), ("Предельная цена", "Себестоимость"))
        v = self.view(-1)
        self.assertTrue(v["price"])
        self.assertEqual(v["mode"], "text")
        self.assertTrue(v["prices_loaded"])
        self.assertTrue(all(r["cur"]["t"] for r in v["rows"]))

    def test_change_verify_rollback(self):
        row = self.view(-2)["rows"][0]
        old = row["cur"]["t"]
        r = E.apply_changes(self.p["id"], KEY, {"id": -2, "name": "Себестоимость"},
                            [{"pid": row["pid"], "values": vals("1 234,5")}], self.pr)
        self.assertEqual(r["ok"], 1)
        self.assertEqual(next(x for x in self.view(-2)["rows"] if x["pid"] == row["pid"])["cur"]["t"], "1234.5")
        self.assertEqual(E.verify(self.p["id"], r["entry"], self.pr)["same"], 1)
        E.rollback(self.p["id"], r["entry"], self.pr)
        self.assertEqual(next(x for x in self.view(-2)["rows"] if x["pid"] == row["pid"])["cur"]["t"], old)

    def test_net_price_rollback_to_empty(self):
        row = next(x for x in self.view(-2)["rows"] if not x["cur"]["t"])
        r = E.apply_changes(self.p["id"], KEY, {"id": -2, "name": "Себестоимость"},
                            [{"pid": row["pid"], "values": vals("100")}], self.pr)
        E.rollback(self.p["id"], r["entry"], self.pr)
        self.assertEqual(next(x for x in self.view(-2)["rows"] if x["pid"] == row["pid"])["cur"]["t"], "")

    def test_checks(self):
        row = self.view(-1)["rows"][0]
        for bad in ("abc", "99999999"):        # не число; не ниже зачёркнутой
            with self.assertRaises(OzonError):
                E.apply_changes(self.p["id"], KEY, {"id": -1, "name": "Предельная цена"},
                                [{"pid": row["pid"], "values": vals(bad)}], self.pr)
        with self.assertRaises(OzonError):
            A.api_text_value({"attr_id": -1, "t": "много"})
        self.assertEqual(A.api_text_value({"attr_id": -1, "t": "1 299 ₽"})["t"], "1299")

    def test_menu_settings(self):
        r = A.api_settings_save({"menu_attrs": ["Себестоимость", " объем  памяти ", "себестоимость"]})
        self.assertEqual(r["menu_attrs"], ["Себестоимость", "объем памяти"])
        r = A.api_category_attrs({"key": KEY})
        self.assertEqual(r["menu"][0], -2)
        self.assertEqual(len(r["menu"]), 2)
        self.assertEqual(len(r["attrs"]), len(E.attributes(self.p["id"], KEY)))
        self.assertIn("Предельная цена", A.api_attr_names({})["names"])
        A.api_settings_save({"menu_attrs": ["Название модели"]})      # без пояснения в скобках — тоже находит
        self.assertEqual(A.api_category_attrs({"key": KEY})["menu"], [9048])
        A.api_settings_save({"menu_attrs": []})
        r = A.api_category_attrs({"key": KEY})
        self.assertEqual(len(r["menu"]), len(r["attrs"]))


if __name__ == "__main__":
    unittest.main()
