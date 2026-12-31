import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
import dashboard

class DashboardTests(unittest.TestCase):
    def test_summary_and_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "summary.json"
            p = dict(gross_msat=1000, developer_msat=100, routing_msat=200, net_msat=700)
            data = dict(schema=2, reconciled=1, completed=2, generated_at=datetime.now(timezone.utc).isoformat(), timezone="UTC", periods={k:p.copy() for k in dashboard.PERIODS})
            path.write_text(json.dumps(data))
            loaded, age = dashboard.load_summary(path)
            page = dashboard.render(loaded, age, [("success", {"payment_method":"<script>"})], "month")
            self.assertIn("0.700", page)
            self.assertIn("&lt;script&gt;", page)
            self.assertNotIn("<script>", page)
            data["periods"]["month"]["net_msat"] = 1
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                dashboard.load_summary(path)

    def test_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.db"
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE trade_history(status, payload, last_seen)")
                db.execute("INSERT INTO trade_history VALUES(?,?,?)", ("success", '{"amount":100}', "2026-01-01"))
            before = path.read_bytes()
            self.assertEqual(dashboard.load_trades(path), [("success", {"amount":100})])
            self.assertEqual(path.read_bytes(), before)
            missing = Path(tmp) / "missing.db"
            with self.assertRaises(sqlite3.Error):
                dashboard.load_trades(missing)
            self.assertFalse(missing.exists())

    def test_negative_revenue(self):
        self.assertEqual(dashboard.sats(-1234), "-1.234")
