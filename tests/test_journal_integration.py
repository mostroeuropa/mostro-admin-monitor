import json
import tempfile
import unittest

from datetime import datetime, timezone
from pathlib import Path

import journal_store
import queue_store

from journal_feed import publish, load
from notifications import render_notification
from tests.test_journal_store import record

KEY = b"x" * 32


class IntegrationTests(unittest.TestCase):

    def test_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = journal_store.connect(
                root / "journal.db"
            )

            now = 1796915600

            raw = json.loads(record(1))
            raw["MESSAGE"] = (
                "2026-12-10T15:13:19Z "
                "INFO mostrod::app::dev_fee: "
                "Dev fee payment succeeded for order "
                "11111111-2222-4333-8444-555555555555"
                " - amount: 13 sats"
            )

            journal_store.ingest(
                source, [json.dumps(raw)], KEY
            )

            feed = root / "feed.json"

            self.assertEqual(
                publish(source, feed, now), 1
            )

            events = load(feed, now)
            self.assertEqual(len(events), 1)

            db = queue_store.connect(root / "queue.db")

            stamp = datetime.fromtimestamp(
                now, timezone.utc
            ).isoformat()

            snapshot = {
                "schema_version": 3,
                "generated_at": stamp,
                "tracked_orders": {},
                "tracked_disputes": {},
                "trade_details": {},
                "journal_events": [],
            }

            queue_store.ingest(db, snapshot)

            snapshot["journal_events"] = events

            self.assertEqual(
                queue_store.ingest(db, snapshot), 1
            )

            self.assertEqual(
                queue_store.ingest(db, snapshot), 0
            )

            rows = queue_store.pending(db)

            self.assertEqual(len(rows), 1)

            event = json.loads(rows[0]["payload"])
            rendered = render_notification(event, stamp)

            self.assertIn("DEVELOPER FEE PAID", rendered)
            self.assertIn("13 sats", rendered)

            self.assertEqual(load(feed, now + 181), [])

            db.close()
            source.close()


if __name__ == "__main__":
    unittest.main()
