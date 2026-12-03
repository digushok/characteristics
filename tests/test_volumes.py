import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import volumes as VO  # noqa: E402


class Parse(unittest.TestCase):
    def test_name(self):
        self.assertEqual(VO.parse("Карта памяти microSDXC 64 ГБ UHS-I, 100 МБ/с"), VO.Vol(64, "ГБ"))
        self.assertEqual(VO.parse("Карта 100 МБ/с, 1 ТБ"), VO.Vol(1, "ТБ"))
        self.assertEqual(VO.parse("Флешка 128GB USB 3.0"), VO.Vol(128, "ГБ"))
        self.assertEqual(VO.parse("SSD 2 Тб"), VO.Vol(2, "ТБ"))
        self.assertIsNone(VO.parse("Адаптер microSD"))
        self.assertIsNone(VO.parse("Скорость 10 Гбит/с"))

    def test_key(self):
        self.assertEqual(VO.value_key("32 Гб"), VO.value_key("32 ГБ"))
        self.assertNotEqual(VO.value_key("32 МБ"), VO.value_key("32 ГБ"))
        self.assertTrue(VO.value_key("Не указан").startswith("txt:"))


class Rank(unittest.TestCase):
    s = VO.settings_of({})

    def order(self, actual, texts):
        opts = [{"vol": VO.parse(t)} for t in texts]
        return [texts[i] for i, _ in VO.candidates(actual, opts, self.s)]

    def test_same_digits_before_neighbors(self):
        got = self.order(VO.Vol(32, "ГБ"), ["30 ГБ", "32 КБ", "31 ГБ", "32 ТБ", "32 ГБ", "32 МБ", "300 ГБ"])
        self.assertEqual(got, ["32 ГБ", "32 МБ", "32 ТБ", "32 КБ", "31 ГБ", "30 ГБ"])

    def test_neighbors_first_setting(self):
        s = VO.settings_of({"same_number_first": False})
        opts = [{"vol": VO.parse(t)} for t in ["32 МБ", "31 ГБ"]]
        self.assertEqual([i for i, _ in VO.candidates(VO.Vol(32, "ГБ"), opts, s)], [1, 0])

    def test_unit_off(self):
        s = VO.settings_of({"units_off": ["КБ"]})
        opts = [{"vol": VO.parse(t)} for t in ["32 КБ", "32 МБ"]]
        self.assertEqual([i for i, _ in VO.candidates(VO.Vol(32, "ГБ"), opts, s)], [1])

    def test_1tb_is_1024gb(self):
        self.assertEqual(self.order(VO.Vol(1, "ТБ"), ["1000 ГБ", "1024 ГБ"]), ["1024 ГБ", "1000 ГБ"])


class Batches(unittest.TestCase):
    def test_split_same_day(self):
        s = VO.settings_of({})
        h = 3600
        rows = [{"pid": i, "created": t, "vkey": k} for i, (t, k) in enumerate(
            [(0, "32|ГБ"), (h, "64|ГБ"), (2 * h, "32|ГБ"), (3 * h, "64|ГБ"), (10 * 24 * h, "32|ГБ")], 1)]
        of, groups = VO.make_batches(rows, s)
        self.assertEqual(len(groups), 3)
        self.assertEqual(of[1], of[2])
        self.assertEqual(of[3], of[4])
        self.assertNotEqual(of[1], of[3])
        self.assertEqual(groups[0]["members"][0]["pid"], 5)     # свежая партия первая

    def test_override(self):
        s = VO.settings_of({})
        rows = [{"pid": 1, "created": 0, "vkey": "32|ГБ"}, {"pid": 2, "created": 10, "vkey": "64|ГБ"}]
        of, groups = VO.make_batches(rows, s, {2: "m:x"})
        self.assertEqual(of[2], "m:x")
        self.assertEqual(len(groups), 2)


class Plan(unittest.TestCase):
    def test_shift(self):
        # две партии с 32 ГБ: свежая получает точно, старая — следующую ступень
        c = [(0, "32|ГБ", 0), (1, "32|МБ", 1), (2, "32|ТБ", 1)]
        plan = VO.auto_plan(["new", "old", "older"], {"new": c, "old": c, "older": c}, set())
        self.assertEqual(plan, {"new": 0, "old": 1, "older": 2})

    def test_reserved(self):
        c = [(0, "32|ГБ", 0), (1, "32|МБ", 1)]
        self.assertEqual(VO.auto_plan(["a"], {"a": c}, {"32|ГБ"}), {"a": 1})
        self.assertEqual(VO.auto_plan(["a"], {"a": c}, {"32|ГБ", "32|МБ"}), {"a": None})


if __name__ == "__main__":
    unittest.main()
