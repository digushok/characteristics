"""Текстовая характеристика («Название модели»): варианты из магазина, свои значения, запись без проверки повторов."""
import os
import sys
import tempfile
import unittest

os.environ["OZON_CHARS_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import engine as E  # noqa: E402
import storage as ST  # noqa: E402

KEY, MODEL, VOL = "17028741:93229", 9048, 4383


class TextAttr(unittest.TestCase):
    def test_model_name(self):
        p = ST.new_profile("Демо", demo=True)
        E.load_catalog(p["id"])
        attrs = {a["id"]: a for a in E.attributes(p["id"], KEY)}
        self.assertTrue(E.is_text(attrs[MODEL]))
        self.assertFalse(E.is_text(attrs[VOL]))
        v = E.category_view(p["id"], KEY, MODEL)
        self.assertEqual(v["mode"], "text")
        ts = [o["t"] for o in v["options"]]
        # значения из этой категории — первыми, из другой («Netac U351» у флешек) — тоже есть
        self.assertIn("Netac U351", ts)
        self.assertGreater(v["options"][0]["n"], 0)
        self.assertEqual(v["options"][-1]["n"], 0)
        self.assertTrue(all(r["edit"] for r in v["rows"] if not r["never"]))
        self.assertEqual(v["plan"], {})

        # своё значение — сразу в списке, общее для категорий; повторное (другой регистр) не дублируется
        ST.set_current(p["id"])
        A.api_text_value({"attr_id": MODEL, "t": "  Новая   модель X "})
        A.api_text_value({"attr_id": MODEL, "t": "новая модель x"})
        for key in (KEY, "17028742:93230"):
            own = [o for o in E.category_view(p["id"], key, MODEL)["options"] if o["own"]]
            self.assertEqual([o["t"] for o in own], ["новая модель x"])

        # записать одно название трём товарам: повторы разрешены
        rows = v["rows"][:3]
        ch = [{"pid": r["pid"], "values": [{"dictionary_value_id": 0, "value": "новая модель x"}]} for r in rows]
        res = E.apply_changes(p["id"], KEY, attrs[MODEL], ch, lambda m: None)
        self.assertEqual(res["ok"], 3)
        v2 = E.category_view(p["id"], KEY, MODEL)
        o = next(o for o in v2["options"] if o["t"].lower() == "новая модель x")
        self.assertEqual(o["n"], 3)
        self.assertFalse(o["own"])

        # убрать своё неиспользуемое
        A.api_text_value({"attr_id": MODEL, "t": "Лишнее"})
        A.api_text_value({"attr_id": MODEL, "t": "лишнее", "on": False})
        self.assertNotIn("лишнее", [o["t"].lower() for o in E.category_view(p["id"], KEY, MODEL)["options"]])


if __name__ == "__main__":
    unittest.main()
