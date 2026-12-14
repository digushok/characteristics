"""Плашка о росте расхода на рекламу: alerts.json «Статистики Ozon» читается, старые дни отбрасываются."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import adalerts  # noqa: E402


class AdAlertsTest(unittest.TestCase):
    def test_load_filters_old_and_missing(self):
        d = tempfile.mkdtemp()
        p = adalerts.path_near(os.path.join(d, "ozon.db"))
        self.assertEqual(adalerts.load(p), {"alerts": [], "ui_url": None})
        today = datetime.now(adalerts.MSK).date()
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"ui_url": "https://x:10000", "alerts": [
                {"id": "a", "date": today.isoformat(), "text": "Реклама birshop: 231 тыс. ₽"},
                {"id": "b", "date": (today - timedelta(days=3)).isoformat(), "text": "старое"}]}, f)
        r = adalerts.load(p)
        self.assertEqual(r["ui_url"], "https://x:10000")
        self.assertEqual([a["id"] for a in r["alerts"]], ["a"])


if __name__ == "__main__":
    unittest.main()
