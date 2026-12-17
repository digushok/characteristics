"""«+ Новая партия» (1.13.0): черновик, проверка, создание на демо-Озоне, группа для «Статистики», архив."""
import json
import os
import sys
import tempfile
import unittest
from collections import Counter

os.environ.setdefault("OZON_CHARS_DATA", tempfile.mkdtemp())
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import engine as E  # noqa: E402
import newbatch as NB  # noqa: E402
import storage as ST  # noqa: E402

KEY, ATTR, MODEL = "17028741:93229", 4383, 9048


def _items(d):
    return [{"src_pid": i["src_pid"], "new_offer": i["new_offer"], "vol_t": i["vol"]["t"], "vol_id": i["vol"]["id"],
             "price": i["price"], "old_price": i["old_price"]} for i in d["items"]]


class Numbers(unittest.TestCase):
    def test_next_text(self):
        self.assertEqual(NB.next_text("7сд-64", 7, set(), "-"), "8сд-64")
        self.assertEqual(NB.next_text("SD07-128", 7, {"sd08-128"}, "-"), "SD09-128")
        self.assertEqual(NB.next_text("EVO Plus 7сд", 7, set()), "EVO Plus 8сд")
        self.assertEqual(NB.next_text("MSD-KIN-32G", None, set(), "-"), "MSD-KIN-32G-2")
        self.assertEqual(NB.next_text("Model 3", None, set()), "Model 4")

    def test_batch_number(self):
        self.assertEqual(NB._batch_number({"name": "7сд"}, [], ["a-1"], set()), 7)
        # автогруппа с датой — не номер, берём общий номер артикулов (не объём)
        self.assertEqual(NB._batch_number({"name": "Карта памяти 03.12.2026"}, [], ["A12-32G", "A12-64G"], {32, 64}), 12)


class Create(unittest.TestCase):
    def setUp(self):
        self.p = ST.new_profile("Демо НП", demo=True)
        E.load_catalog(self.p["id"])

    def test_draft_and_create(self):
        pid = self.p["id"]
        d = NB.draft(pid, KEY)
        self.assertEqual(len(d["items"]), 7)
        v = E.category_view(pid, KEY, ATTR)
        used = {r["cur"]["k"] for r in v["rows"]}
        vols = [i["vol"]["k"] for i in d["items"]]
        self.assertEqual(len(set(vols)), 7)
        self.assertFalse(set(vols) & used)                       # только свободные значения
        offers = {p["offer_id"].lower() for p in E.catalog(pid)["products"]}
        self.assertFalse({i["new_offer"].lower() for i in d["items"]} & offers)
        self.assertEqual(NB.check(pid, KEY, [dict(x, vol_attr=ATTR, model_attr=MODEL) for x in _items(d)], "Kingmax 8"), [])
        r = NB.create(pid, KEY, _items(d), "Kingmax 8", "8сд", True, lambda *a: None)
        self.assertEqual((r["ok"], r["total"]), (7, 7))
        v2 = E.category_view(pid, KEY, ATTR)
        b = v2["batches"][0]
        self.assertEqual((b["name"], b["count"]), ("8сд", 7))
        new = [x for x in v2["rows"] if x["batch"] == b["id"]]
        self.assertEqual(Counter(x["cur"]["k"] for x in new).most_common(1)[0][1], 1)
        self.assertTrue(all(x["actual"]["k"] in {i["actual"].replace(" ", "|") for i in d["items"]} for x in new))
        # модель — у всех новых; штрихкод не скопирован, а создан Озоном
        demo = json.load(open(ST.shop_dir(pid, "demo_ozon.json"), encoding="utf-8"))
        made = [p for p in demo["products"] if p["offer_id"] in {i["new_offer"] for i in d["items"]}]
        self.assertEqual(len(made), 7)
        for p in made:
            m = [a for a in p["attributes"] if a["id"] == MODEL]
            self.assertEqual(m[0]["values"][0]["value"], "Kingmax 8")
            self.assertTrue(p["barcode"].startswith("OZN"))
        self.assertTrue(all("barcode" not in it for imp in demo["imports"] for it in imp))
        # файл для «Статистики»
        g = NB.load_groups()["items"]
        self.assertEqual({x["group"] for x in g if x["profile"] == pid}, {"8сд"})
        self.assertEqual({x["offer_id"] for x in g if x["profile"] == pid}, {i["new_offer"] for i in d["items"]})
        # повторная проверка того же черновика — артикулы и объёмы уже заняты
        errs = NB.check(pid, KEY, [dict(x, vol_attr=ATTR, model_attr=MODEL) for x in _items(d)], "Kingmax 8")
        self.assertTrue(any("уже есть" in e for e in errs) and any("занят" in e for e in errs))
        # следующая партия — от новой
        d2 = NB.draft(pid, KEY)
        self.assertEqual(d2["source"]["name"], "8сд")
        self.assertEqual(d2["group"], "9сд")
        self.assertEqual(d2["model"], "Kingmax 9")
        # откат — в архив
        a = E.rollback(pid, r["entry"], lambda *x: None)
        self.assertEqual(a["ok"], 7)
        v3 = E.category_view(pid, KEY, ATTR)
        self.assertTrue(all(x["archived"] for x in v3["rows"] if x["pid"] in {y["pid"] for y in new}))
        s = E.verify(pid, r["entry"], lambda *x: None)
        self.assertEqual(s["same"], 7)

    def test_check_errors(self):
        pid = self.p["id"]
        d = NB.draft(pid, KEY)
        its = [dict(x, vol_attr=ATTR, model_attr=MODEL) for x in _items(d)]
        its[1]["new_offer"] = its[0]["new_offer"]
        its[2]["vol_t"] = its[3]["vol_t"]
        its[4]["price"] = "abc"
        its[5]["old_price"] = "1"
        e = " | ".join(NB.check(pid, KEY, its, ""))
        for part in ("повторяется в новой партии", "объём", "не число", "ниже зачёркнутой", "Название модели"):
            self.assertIn(part, e)


if __name__ == "__main__":
    unittest.main()


class FromPostavka(unittest.TestCase):
    """1.14.0: артикул = прошлый + «0»; команда «Поставок» создаёт выбранные объёмы с их ценами."""
    def test_ext_create(self):
        p = ST.new_profile("Демо Поставки", demo=True)
        E.load_catalog(p["id"])
        d = NB.draft(p["id"], KEY)
        self.assertTrue(all(i["new_offer"] == i["offer_id"] + "0" for i in d["items"]))
        sku = d["items"][0]["src_sku"]
        self.assertEqual(NB.find_profile("", p["id"])["id"], p["id"])
        with self.assertRaises(Exception):
            NB.find_profile("нет-такого", None)
        r = NB.ext_create(p["id"], [sku], ["64 ГБ", "128 ГБ"], {"64 ГБ": 1999}, lambda *a: None)
        self.assertEqual((r["ok"], r["total"]), (2, 2))
        by = {i["actual"]: i for i in r["items"]}
        self.assertEqual(set(by), {"64 ГБ", "128 ГБ"})
        self.assertTrue(all(i["product_id"] and i["offer_id"].endswith("0") for i in r["items"]))
        demo = json.load(open(ST.shop_dir(p["id"], "demo_ozon.json"), encoding="utf-8"))
        sent = {x["offer_id"]: x for imp in demo["imports"] for x in imp}
        self.assertEqual(sent[by["64 ГБ"]["offer_id"]]["price"], "1999")
        # артикул уже занят — ещё «0»
        d2 = NB.draft(p["id"], KEY)
        self.assertTrue(any(i["new_offer"].endswith("00") for i in d2["items"]))
        with self.assertRaises(Exception):
            NB.ext_create(p["id"], [sku], ["3 ГБ"], {}, lambda *a: None, reload=False)


class AscendingCreate(unittest.TestCase):
    """1.16.0: карточки новой партии создаются от меньшего объёма к большему (и в журнале, и в /v3/product/import)."""
    def test_ascending(self):
        p = ST.new_profile("Демо порядок", demo=True)
        E.load_catalog(p["id"])
        r = NB.ext_create(p["id"], [NB.draft(p["id"], KEY)["items"][0]["src_sku"]], [], {}, lambda *a: None, reload=False)
        sizes = [NB._vol_size(i["actual"]) for i in r["items"]]
        self.assertGreater(len(sizes), 2)
        self.assertEqual(sizes, sorted(sizes))
        demo = json.load(open(ST.shop_dir(p["id"], "demo_ozon.json"), encoding="utf-8"))
        n = len(r["items"])            # 1.16.2: по одной карточке на запрос, в том же порядке
        self.assertTrue(all(len(imp) == 1 for imp in demo["imports"][-n:]))
        self.assertEqual([imp[0]["offer_id"] for imp in demo["imports"][-n:]], [i["offer_id"] for i in r["items"]])


class TbAsGb(unittest.TestCase):
    """1.14.1: «Поставки» просят «1 ТБ», а в названии прошлой партии «1024 ГБ» — это один объём."""
    def test_tb_matches_gb(self):
        p = ST.new_profile("Демо ТБ", demo=True)
        E.load_catalog(p["id"])
        path = ST.shop_dir(p["id"], "demo_ozon.json")
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        for q in d["products"]:
            if q["offer_id"] == "MSD-KIN-1T":
                q["name"] = q["name"].replace("1 ТБ", "1024 ГБ")
            if q["offer_id"] == "MSD-KIN-2T":
                q["name"] = q["name"].replace("2 ТБ", "2048 ГБ")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        E._demo.pop(p["id"], None)
        r = NB.ext_create(p["id"], ["1700000007"], ["1 ТБ", "2 ТБ", "32 ГБ"], {"1 ТБ": 5000}, lambda *a: None)
        self.assertEqual(r["ok"], 3)
        self.assertEqual({i["actual"] for i in r["items"]}, {"1024 ГБ", "2048 ГБ", "32 ГБ"})
