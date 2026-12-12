"""1 ТБ = 1024 ГБ: обе записи объёма дают «то же число» (карта 2048 ГБ ↔ 2 ГБ, 2 ТБ ↔ 2048 МБ)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import volumes as VO  # noqa: E402

# справочник, похожий на настоящий: нужные значения + много соседей вокруг 1 и 2 ТБ (ограничение длины списка)
BASE = ["1 ТБ", "1 ГБ", "1 МБ", "2 ТБ", "2 ГБ", "2 МБ", "1,92 ТБ", "1,9 ТБ", "1,5 ТБ", "3 ТБ", "960 ГБ", "1000 ГБ"]
NEAR = [f"{n} ГБ" for n in range(1900, 2200, 3)] + [f"{n} ГБ" for n in range(900, 1150, 3)]
DICT = BASE + NEAR


def options(texts):
    out, seen = [], set()
    for i, t in enumerate(texts):
        v = VO.parse(t)
        if VO.key_of(v) in seen:
            continue
        seen.add(VO.key_of(v))
        out.append({"k": VO.key_of(v), "t": VO.text_of(v), "id": 970670000 + i, "vol": v})
    return out


def stanet(name, texts=DICT, s=None):
    """Список «Станет» (тексты по порядку), как его строит программа."""
    opts = options(texts)
    return [opts[i]["t"] for i, _ in VO.candidates(VO.parse(name), opts, s or VO.settings_of({}))], opts


class Forms(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(VO.forms(VO.Vol(2048, "ГБ")), [VO.Vol(2048, "ГБ"), VO.Vol(2, "ТБ")])
        self.assertEqual(VO.forms(VO.Vol(2, "ТБ")), [VO.Vol(2, "ТБ"), VO.Vol(2048, "ГБ")])
        self.assertEqual(VO.forms(VO.Vol(960, "ГБ")), [VO.Vol(960, "ГБ")])       # без округления до 1 ТБ
        self.assertEqual(VO.forms(VO.Vol(1000, "ГБ")), [VO.Vol(1000, "ГБ")])

    def test_original_kept(self):
        self.assertEqual(VO.parse("Карта памяти 2048 ГБ"), VO.Vol(2048, "ГБ"))


class Stanet(unittest.TestCase):
    def head(self, name, n=4, **kw):
        return stanet(name, **kw)[0][:n]

    def test_2048_gb(self):
        got = stanet("Карта памяти microSDXC 2048 ГБ")[0]
        self.assertEqual(got[:3], ["2 ТБ", "2 ГБ", "2 МБ"])      # хотя рядом с 2 ТБ больше 100 соседних значений
        small = stanet("Карта памяти microSDXC 2048 ГБ", BASE)[0]
        self.assertLess(small.index("2 ГБ"), small.index("1,92 ТБ"))

    def test_pairs_same(self):
        for a, b in (("Карта 1024 ГБ", "Карта 1 ТБ"), ("Карта 2048 ГБ", "Карта 2 ТБ")):
            ga, gb = stanet(a)[0], stanet(b)[0]
            self.assertEqual(set(ga), set(gb), a)
            self.assertEqual(ga[1:], gb[1:], a)      # кроме порядка точных записей — одинаково

    def test_1tb(self):
        self.assertEqual(stanet("Карта 1024 ГБ")[0][:3], ["1 ТБ", "1 ГБ", "1 МБ"])

    def test_both_in_name_once(self):
        got = stanet("Карта 2048 ГБ 2 ТБ", DICT + ["2048 ГБ", "2048 МБ"])[0]
        self.assertEqual(got[:2], ["2048 ГБ", "2 ТБ"])
        self.assertEqual(len(got), len(set(got)))
        self.assertIn("2048 МБ", got)

    def test_ids_from_dictionary(self):
        got, opts = stanet("Карта 2048 ГБ")
        ids = {o["t"]: o["id"] for o in opts}
        self.assertEqual(ids["2 ГБ"], 970670000 + BASE.index("2 ГБ"))

    def test_unit_off(self):
        got = stanet("Карта 2048 ГБ", s=VO.settings_of({"units_off": ["МБ"]}))[0]
        self.assertNotIn("2 МБ", got)
        self.assertIn("2 ГБ", got)
        got = stanet("Карта 2 ТБ", s=VO.settings_of({"units_off": ["ГБ"]}))[0]
        self.assertIn("2 ТБ", got)
        self.assertIn("2050 ГБ", got)            # ГБ — единица самого объёма (2048 ГБ), соседей не режем

    def test_missing_in_dictionary(self):
        got = stanet("Карта 2048 ГБ", [t for t in DICT if t != "2 ГБ"])[0]
        self.assertEqual(got[:2], ["2 ТБ", "2 МБ"])

    def test_no_960_as_1tb(self):
        got = stanet("Карта 960 ГБ")[0]
        self.assertNotIn("960 МБ", got)       # нет в справочнике
        self.assertNotEqual(got[0], "1 ТБ")
        self.assertNotIn("1 ГБ", got)


class Auto(unittest.TestCase):
    def plan(self, n, reserved=(), texts=("2 ТБ", "2 ГБ", "1,92 ТБ"), s=None):
        opts = options(list(texts))
        s = s or VO.settings_of({})
        cands = {pid: [(i, opts[i]["k"], r[0]) for i, r in VO.candidates(VO.Vol(2048, "ГБ"), opts, s)]
                 for pid in range(n)}
        p = VO.auto_plan(list(range(n)), cands, set(reserved))
        return [opts[p[i]]["t"] if p[i] is not None else None for i in range(n)]

    def test_two_batches(self):
        self.assertEqual(self.plan(2), ["2 ТБ", "2 ГБ"])

    def test_three_batches(self):
        self.assertEqual(self.plan(3), ["2 ТБ", "2 ГБ", "1,92 ТБ"])

    def test_taken(self):
        self.assertEqual(self.plan(2, reserved={"2|ГБ"}), ["2 ТБ", "1,92 ТБ"])

    def test_unit_off(self):
        self.assertEqual(self.plan(2, s=VO.settings_of({"units_off": ["ГБ", "МБ", "КБ"]})), ["2 ТБ", "1,92 ТБ"])

    def test_missing(self):
        self.assertEqual(self.plan(2, texts=("2 ТБ", "1,92 ТБ")), ["2 ТБ", "1,92 ТБ"])

    def test_neighbors_first(self):
        self.assertEqual(self.plan(2, s=VO.settings_of({"same_number_first": False})), ["2 ТБ", "1,92 ТБ"])


if __name__ == "__main__":
    unittest.main()
