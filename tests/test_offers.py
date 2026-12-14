"""1.8.0: смена артикула — проверка (пусто, длина, повторы), запись в Озон, журнал, откат, сверка."""
import os
import sys
import tempfile
import time
import unittest

os.environ["OZON_CHARS_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import engine as E  # noqa: E402
import storage as ST  # noqa: E402

KEY = "17028741:93229"


def wait(j):
    while E.JOBS[j]["state"] == "run":
        time.sleep(0.05)
    return E.JOBS[j]


class Offers(unittest.TestCase):
    def setUp(self):
        self.p = ST.new_profile("Демо", demo=True)
        ST.set_current(self.p["id"])
        E.load_catalog(self.p["id"])
        self.prods = [x for x in E.catalog(self.p["id"])["products"] if E.cat_key(x) == KEY]

    def offers(self):
        return {p["id"]: p["offer_id"] for p in E.catalog(self.p["id"])["products"]}

    def test_check(self):
        a, b = self.prods[0], self.prods[1]
        errs = E.check_offers(self.p["id"], [{"pid": a["id"], "new": ""}, {"pid": b["id"], "new": "x" * 51}])
        self.assertEqual(len(errs), 2)
        # повтор с другим товаром магазина (регистр не важен) — нельзя; обменяться артикулами — можно
        self.assertTrue(E.check_offers(self.p["id"], [{"pid": a["id"], "new": b["offer_id"].lower()}]))
        self.assertEqual(E.check_offers(self.p["id"], [{"pid": a["id"], "new": b["offer_id"]},
                                                        {"pid": b["id"], "new": a["offer_id"]}]), [])
        self.assertTrue(A.api_offers({"key": KEY, "check": True, "changes": [{"pid": a["id"], "new": ""}]})["errors"])

    def test_change_rollback_verify(self):
        a, b = self.prods[0], self.prods[1]
        old = {a["id"]: a["offer_id"], b["id"]: b["offer_id"]}
        j = wait(A.api_offers({"key": KEY, "changes": [{"pid": a["id"], "new": "NEW-A"}, {"pid": b["id"], "new": " NEW-B "}]})["job"])
        self.assertEqual((j["result"]["ok"], j["result"]["total"]), (2, 2))
        now = self.offers()
        self.assertEqual((now[a["id"]], now[b["id"]]), ("NEW-A", "NEW-B"))
        # в Озоне (демо) тоже поменялся: сверка совпадает, характеристики потом пишутся по новому артикулу
        self.assertEqual(E.verify(self.p["id"], j["result"]["entry"], lambda m: None)["same"], 2)
        e = ST.load_entry(self.p["id"], j["result"]["entry"])
        self.assertEqual((e["attr_id"], e["attr_name"]), (E.OFFER, "Артикул"))
        # откат возвращает старые
        E.rollback(self.p["id"], j["result"]["entry"], lambda m: None)
        now = self.offers()
        self.assertEqual((now[a["id"]], now[b["id"]]), (old[a["id"]], old[b["id"]]))
        # повтор — задача не запускается
        with self.assertRaises(E.OzonError):
            E.change_offers(self.p["id"], KEY, [{"pid": a["id"], "new": b["offer_id"]}], lambda m: None)


if __name__ == "__main__":
    unittest.main()
