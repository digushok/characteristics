import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import engine as E  # noqa: E402


class ProgressTest(unittest.TestCase):
    def test_parts_and_log(self):
        job = {"log": [], "pct": 0.0}
        pr = E.Progress(job)
        with pr.part(0.0, 0.6):
            pr("страница 1", 1000, 4000)
            self.assertAlmostEqual(job["pct"], 15.0)
        self.assertAlmostEqual(job["pct"], 60.0)
        with pr.part(0.6, 1.0):
            pr(None, 1, 2)
        self.assertAlmostEqual(job["pct"], 99.5)     # до конца задачи не 100
        pr("назад не идёт", 0, 10)
        self.assertAlmostEqual(job["pct"], 99.5)
        self.assertEqual(len(job["log"]), 2)

    def test_plain_function_still_works(self):
        got = []
        E.tick(got.append, "текст", 1, 2)
        with E.part(got.append, 0, 1):
            E.tick(got.append, None, 1, 2)
        self.assertEqual(got, ["текст"])


if __name__ == "__main__":
    unittest.main()
