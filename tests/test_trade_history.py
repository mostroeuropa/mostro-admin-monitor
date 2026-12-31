import json
import tempfile
import unittest

from datetime import datetime, timezone
from pathlib import Path

from queue_store import connect, ingest
from tests.test_notifications import snapshot, REF


class HistoryTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.db"
        self.db = connect(self.path)
        self.addCleanup(lambda: self.db.close())

    def data(self, age=0, status="settled-hold-invoice"):
        released = 1796910500

        data = snapshot(
            status, released - 300, released
        )

        data["generated_at"] = datetime.fromtimestamp(
            released + age, timezone.utc
        ).isoformat()

        return data

    def alerts(self):
        rows = self.db.execute(
            "SELECT payload FROM notifications ORDER BY id"
        ).fetchall()

        return [
            json.loads(row[0])["event"]
            for row in rows
            if json.loads(row[0])["event"]
            in {"payout_delayed", "payout_prolonged"}
        ]

    def test_history_created(self):
        ingest(self.db, self.data())

        row = self.db.execute(
            "SELECT status FROM trade_history WHERE ref=?",
            (REF,)
        ).fetchone()

        self.assertEqual(row[0], "settled-hold-invoice")

    def test_initial_snapshot_silent(self):
        ingest(self.db, self.data(2000))
        self.assertEqual(self.alerts(), [])

    def test_fifteen_minutes(self):
        ingest(self.db, self.data())
        ingest(self.db, self.data(900))

        self.assertEqual(
            self.alerts(), ["payout_delayed"]
        )

    def test_thirty_minutes(self):
        ingest(self.db, self.data())
        ingest(self.db, self.data(900))
        ingest(self.db, self.data(1800))

        self.assertEqual(
            self.alerts(),
            ["payout_delayed", "payout_prolonged"]
        )

    def test_restart_no_duplicates(self):
        ingest(self.db, self.data())
        ingest(self.db, self.data(900))

        self.db.close()
        self.db = connect(self.path)

        ingest(self.db, self.data(1000))

        self.assertEqual(
            self.alerts(), ["payout_delayed"]
        )

    def test_highest_threshold(self):
        ingest(self.db, self.data())
        ingest(self.db, self.data(2000))
        ingest(self.db, self.data(2100))

        self.assertEqual(
            self.alerts(), ["payout_prolonged"]
        )

    def test_completed_no_alert(self):
        ingest(self.db, self.data())
        ingest(self.db, self.data(2000, "success"))

        self.assertEqual(self.alerts(), [])

    def test_history_retained(self):
        ingest(self.db, self.data())

        data = self.data(100)
        data["tracked_orders"] = {}
        data["trade_details"] = {}

        ingest(self.db, data)

        count = self.db.execute(
            "SELECT COUNT(*) FROM trade_history"
        ).fetchone()[0]

        self.assertEqual(count, 1)

    def test_legacy_snapshot(self):
        data = self.data()
        data.pop("trade_details")

        ingest(self.db, data)
        self.assertEqual(self.alerts(), [])

    def test_transaction_rollback(self):
        ingest(self.db, self.data())

        self.db.execute("""
            CREATE TRIGGER reject_notification
            BEFORE INSERT ON notifications
            BEGIN
                SELECT RAISE(ABORT, 'simulated failure');
            END
        """)
        self.db.commit()

        with self.assertRaises(Exception):
            ingest(self.db, self.data(900))

        count = self.db.execute(
            "SELECT COUNT(*) FROM payout_alert_history"
        ).fetchone()[0]

        self.assertEqual(count, 0)
        self.assertEqual(self.alerts(), [])

        self.db.execute(
            "DROP TRIGGER reject_notification"
        )
        self.db.commit()

        ingest(self.db, self.data(900))

        self.assertEqual(
            self.alerts(), ["payout_delayed"]
        )


if __name__ == "__main__":
    unittest.main()
