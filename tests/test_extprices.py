"""2.1.0: цены из «Поставок» — сверка с Озоном, запись с журналом, отказы по одному товару."""
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("OZON_CHARS_DATA", tempfile.mkdtemp())
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import engine as E  # noqa: E402
import extprices as XP  # noqa: E402
import storage as ST  # noqa: E402
from ozon_api import OzonError  # noqa: E402


class ExtPrices(unittest.TestCase):
    def setUp(self):
        self.pid = ST.new_profile("Демо", demo=True)["id"]
        E.load_catalog(self.pid)
        self.prods = [p for p in E.catalog(self.pid)["products"] if p.get("sku")][:3]
        self.client = E.make_client(ST.get_profile(self.pid))
        self.cur = XP.now_prices(self.client, [p["id"] for p in self.prods])

    def item(self, n, k=.9, was=None):
        p = self.prods[n]
        c = self.cur[p["id"]]["sale"]
        return {"sku": str(p["sku"]), "from": was or c, "to": round(c * k)}

    def run_(self, *items):
        r = XP.apply(self.pid, list(items), lambda *a: None)
        return {x["sku"]: x for x in r["items"]}, r

    def test_apply_journal_rollback(self):
        a, b = self.item(0), self.item(1)
        by, r = self.run_(a, b)
        self.assertEqual([by[x["sku"]]["status"] for x in (a, b)], ["ok", "ok"])
        now = XP.now_prices(self.client, [self.prods[0]["id"]])[self.prods[0]["id"]]
        self.assertEqual(now["price"], a["to"])
        self.assertTrue(r["entries"])
        for e in r["entries"]:
            E.rollback(self.pid, e, lambda *a: None)
        self.assertEqual(XP.now_prices(self.client, [self.prods[0]["id"]])[self.prods[0]["id"]]["price"], a["from"])

    def test_one_bad_does_not_stop_others(self):
        good, moved, high = self.item(0), self.item(1, was=999999), self.item(2, k=100)
        by, _ = self.run_(good, moved, high, {"sku": "123", "from": 10, "to": 9})
        self.assertEqual(by[good["sku"]]["status"], "ok")
        self.assertIn("обновите данные", by[moved["sku"]]["error"])
        self.assertIn("зачёркнутой", by[high["sku"]]["error"])
        self.assertIn("нет в магазине", by["123"]["error"])
        ids = [p["id"] for p in self.prods[1:]]
        self.assertEqual({i: c["price"] for i, c in XP.now_prices(self.client, ids).items()},
                         {i: self.cur[i]["price"] for i in ids})

    def test_action_and_min(self):
        c = {"price": 3000.0, "sale": 2500.0, "old": 5000.0, "min": 2000.0}
        self.assertIn("акции", XP.refuse(c, 2500, 2700))         # цена карточки акционную не поднимет
        self.assertEqual(XP.refuse(c, 2500, 2300), "")
        self.assertIn("минимальной", XP.refuse(c, 2500, 1900))
        self.assertIn("не вернул", XP.refuse(None, 2500, 1900))

    def test_never_list(self):
        a = self.item(0)
        ST.update_profile(self.pid, lambda p: p.update(never=[a["sku"]]))
        by, _ = self.run_(a)
        self.assertNotEqual(by[a["sku"]]["status"], "ok")

    def test_accepted_but_not_visible(self):
        a = self.item(0)
        with mock.patch.object(XP, "now_prices", lambda *_: self.cur):
            by, _ = self.run_(a)
        self.assertEqual(by[a["sku"]]["status"], "pending")

    def test_bad_request_before_job(self):
        a = self.item(0)
        for bad in ([], [a, a], [dict(a, to=0)], [dict(a, **{"from": None})]):
            with self.assertRaises(OzonError):
                A.api_ext_prices({"shop": self.pid, "items": bad})


if __name__ == "__main__":
    unittest.main()
