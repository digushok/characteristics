"""Полный круг на демо-Озоне: загрузка, автоподбор, применение, повторов нет, откат."""
import os
import sys
import tempfile
import unittest
from collections import Counter

os.environ["OZON_CHARS_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import engine as E  # noqa: E402
import storage as ST  # noqa: E402

KEY, ATTR = "17028741:93229", 4383


class Demo(unittest.TestCase):
    def test_cycle(self):
        p = ST.new_profile("Демо", demo=True)
        cat = E.load_catalog(p["id"])
        self.assertEqual(len(cat["products"]), 45)
        attrs = E.attributes(p["id"], KEY)
        self.assertEqual(E.guess_attribute(attrs), ATTR)
        v = E.category_view(p["id"], KEY, ATTR)
        self.assertEqual(len(v["batches"]), 7)
        # внутри партии: сверху самый большой объём, внизу самый маленький
        import volumes as VO
        for b in v["batches"]:
            sz = [VO.size(VO.parse(r["actual"]["t"])) for r in v["rows"] if r["batch"] == b["id"] and r["actual"]]
            self.assertEqual(sz, sorted(sz, reverse=True))
        o = v["options"]
        ch = []
        for r in v["rows"]:
            i = v["plan"].get(str(r["pid"]))
            if i is not None and o[i]["k"] != r["cur"]["k"]:
                ch.append({"pid": r["pid"], "values": [{"dictionary_value_id": o[i]["id"], "value": o[i]["t"]}]})
        attr = next(a for a in attrs if a["id"] == ATTR)
        res = E.apply_changes(p["id"], KEY, attr, ch, lambda m: None)
        self.assertEqual(res["ok"], len(ch))
        v2 = E.category_view(p["id"], KEY, ATTR)
        dups = [k for k, n in Counter(r["cur"]["k"] for r in v2["rows"]).items() if n > 1]
        self.assertEqual(dups, [])
        newest = [r for r in v2["rows"] if r["batch"] == v2["batches"][0]["id"]]
        self.assertTrue(all(r["cur"]["k"] == r["actual"]["k"] for r in newest))
        E.rollback(p["id"], res["entry"], lambda m: None)
        v3 = E.category_view(p["id"], KEY, ATTR)
        self.assertEqual([r["cur"]["t"] for r in v3["rows"]], [r["cur"]["t"] for r in v["rows"]])

    def test_never(self):
        p = ST.new_profile("Демо2", demo=True)
        E.load_catalog(p["id"])
        v = E.category_view(p["id"], KEY, ATTR)
        first = v["rows"][0]
        ST.update_profile(p["id"], lambda q: q["never"].append(first["sku"]))
        v2 = E.category_view(p["id"], KEY, ATTR)
        r = next(x for x in v2["rows"] if x["pid"] == first["pid"])
        self.assertTrue(r["never"])
        self.assertNotIn(str(r["pid"]), [k for k, x in v2["plan"].items() if x is not None])

    def test_hidden_batch(self):
        p = ST.new_profile("Демо3", demo=True)
        E.load_catalog(p["id"])
        v = E.category_view(p["id"], KEY, ATTR)
        bid = v["batches"][0]["id"]
        ST.update_profile(p["id"], lambda q: q["cats"].setdefault(KEY, {}).__setitem__("hidden", [bid]))
        v2 = E.category_view(p["id"], KEY, ATTR)
        self.assertTrue(v2["batches"][0]["hidden"])
        rows = [r for r in v2["rows"] if r["batch"] == bid]
        self.assertTrue(rows and all(r["hidden"] and not r["managed"] for r in rows))
        planned = {k for k, x in v2["plan"].items() if x is not None}
        self.assertFalse(planned & {str(r["pid"]) for r in rows})
        # значения скрытой партии считаются занятыми: план их не выдаёт другим
        taken = {r["cur"]["k"] for r in rows if r["cur"]["k"]}
        self.assertFalse({v2["options"][x]["k"] for x in v2["plan"].values() if x is not None} & taken)


if __name__ == "__main__":
    unittest.main()
