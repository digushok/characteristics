"""1.7.0: партия целиком (объём и модель одной задачей) и рейтинг модели = среднее рейтингов всех её SKU."""
import os
import sqlite3
import sys
import tempfile
import unittest

os.environ["OZON_CHARS_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import engine as E  # noqa: E402
import storage as ST  # noqa: E402
from tests.test_statdb import make_db  # noqa: E402

KEY, MODEL, VOL = "17028741:93229", 9048, 4383


def add_reviews(path, rows, run_ok=True):
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE hist_review (shop TEXT, review_id TEXT, sku INTEGER, rating INTEGER, published_at TEXT, "
              "date_msk TEXT, status TEXT, order_status TEXT, is_rating_participant INTEGER, collected_at TEXT)")
    for i, (sku, r, part) in enumerate(rows):
        c.execute("INSERT INTO hist_review VALUES ('disc', ?, ?, ?, '', '2026-12-01', '', '', ?, '')",
                  (str(i), int(sku), r, part))
    c.commit()
    c.close()


class BatchEdit(unittest.TestCase):
    def setUp(self):
        self.p = ST.new_profile("Демо", demo=True)
        ST.set_current(self.p["id"])
        E.load_catalog(self.p["id"])
        self.attrs = {a["id"]: a for a in E.attributes(self.p["id"], KEY)}

    def test_attr_ids_and_peek(self):
        r = A.api_category_attrs({"key": KEY})
        self.assertEqual((r["vol_id"], r["model_id"]), (VOL, MODEL))
        A.api_category_view({"key": KEY, "attr_id": VOL})
        A.api_category_view({"key": KEY, "attr_id": MODEL, "peek": True})
        self.assertEqual(ST.get_profile(self.p["id"])["cats"][KEY]["attr_id"], VOL)

    def test_rating_mean_of_skus(self):
        prods = [x for x in E.catalog(self.p["id"])["products"] if E.cat_key(x) == KEY
                 and E._cur_text(x["attrs"].get(str(MODEL)))]
        model = E._cur_text(prods[0]["attrs"][str(MODEL)])
        same = sorted((x for x in prods if E._cur_text(x["attrs"][str(MODEL)]) == model),
                      key=lambda x: (E._ts(x["created_at"]), x["id"]))
        self.assertGreater(len(same), 1)
        old, new = same[0], same[-1]
        path = make_db({})
        # старый SKU: 5, 5 → 5; последний: 4, 3 (+ неучаствующая 1) → 3,5; среднее по SKU = 4,25 (не 4,0 по отзывам)
        add_reviews(path, [(old["sku"], 5, 1), (old["sku"], 5, 1), (new["sku"], 4, 1), (new["sku"], 3, None),
                           (new["sku"], 1, 0)])
        ST.update_profile(self.p["id"], lambda q: q.update(ozon_data_db=path, client_id="111"))
        v = E.category_view(self.p["id"], KEY, MODEL)
        self.assertEqual(v["rating"]["state"], "ok")
        o = next(o for o in v["options"] if o["t"] == model)
        self.assertEqual((o["r"], o["rn"], o["rk"], o["rm"]), (4.25, 4, 2, len(same)))
        # объём — без рейтинга
        self.assertIsNone(E.category_view(self.p["id"], KEY, VOL)["rating"])

    def test_no_reviews(self):
        path = make_db({})
        ST.update_profile(self.p["id"], lambda q: q.update(ozon_data_db=path, client_id="111"))
        v = E.category_view(self.p["id"], KEY, MODEL)
        self.assertEqual(v["rating"]["state"], "none")
        self.assertIn("подписка", v["rating"]["note"])

    def test_demo_rating(self):
        v = E.category_view(self.p["id"], KEY, MODEL)
        self.assertEqual(v["rating"]["state"], "demo")
        self.assertTrue(any(o.get("r") for o in v["options"]))

    def test_apply_many(self):
        v = E.category_view(self.p["id"], KEY, VOL)
        rows = [r for r in v["rows"] if r["edit"]][:3]
        vols = [{"pid": r["pid"], "t": "32 МБ", "id": next(o["id"] for o in v["options"] if o["t"] == "32 МБ")}
                for r in rows]
        mods = [{"pid": r["pid"], "t": "Модель партии"} for r in rows]
        j = A.api_apply_many({"key": KEY, "parts": [{"attr_id": VOL, "changes": vols},
                                                    {"attr_id": MODEL, "changes": mods}]})["job"]
        while E.JOBS[j]["state"] == "run":
            import time
            time.sleep(0.05)
        res = E.JOBS[j]["result"]
        self.assertEqual((res["ok"], res["total"], len(res["entries"])), (6, 6, 2))
        by = {p["id"]: p for p in E.catalog(self.p["id"])["products"]}
        for r in rows:
            self.assertEqual(E._cur_text(by[r["pid"]]["attrs"][str(VOL)]), "32 МБ")
            self.assertEqual(E._cur_text(by[r["pid"]]["attrs"][str(MODEL)]), "Модель партии")


if __name__ == "__main__":
    unittest.main()
