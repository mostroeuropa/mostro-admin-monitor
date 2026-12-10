import json
import tempfile
import unittest

from pathlib import Path
from journal_store import connect, checkpoint, ingest

KEY = b"x" * 32

MESSAGE = (
    "2026-12-10T15:06:19.341829Z "
    "INFO mostrod::util: Released: Order Id "
    "11111111-2222-4333-8444-555555555555"
    ": hold invoice settled"
)


def record(n, message=MESSAGE):
    return json.dumps({
        "_SYSTEMD_UNIT": "mostro.service",
        "__CURSOR": f"cursor-{n}",
        "__REALTIME_TIMESTAMP": str(
            1796915599485465 + n
        ),
        "MESSAGE": message,
    })


class JournalStoreTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "journal.db"
        self.db = connect(self.path)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def count(self):
        return self.db.execute(
            "SELECT COUNT(*) FROM journal_events"
        ).fetchone()[0]

    def test_initial_checkpoint(self):
        self.assertIsNone(checkpoint(self.db))

    def test_insert(self):
        result = ingest(self.db, [record(1)], KEY)
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(self.count(), 1)

    def test_checkpoint(self):
        ingest(self.db, [record(1), record(2)], KEY)
        self.assertEqual(
            checkpoint(self.db)["cursor"], "cursor-2"
        )

    def test_duplicate(self):
        ingest(self.db, [record(1)], KEY)
        result = ingest(self.db, [record(1)], KEY)

        self.assertEqual(result["duplicates"], 1)
        self.assertEqual(self.count(), 1)

    def test_noise(self):
        ingest(self.db, [record(1, "noise")], KEY)

        self.assertEqual(self.count(), 0)
        self.assertEqual(
            checkpoint(self.db)["cursor"], "cursor-1"
        )

    def test_restart(self):
        ingest(self.db, [record(1)], KEY)

        self.db.close()
        self.db = connect(self.path)

        self.assertEqual(self.count(), 1)
        self.assertEqual(
            checkpoint(self.db)["cursor"], "cursor-1"
        )

    def test_empty_batch(self):
        ingest(self.db, [record(1)], KEY)
        ingest(self.db, [], KEY)

        self.assertEqual(
            checkpoint(self.db)["cursor"], "cursor-1"
        )

    def test_rollback(self):
        ingest(self.db, [record(1)], KEY)

        with self.assertRaises(ValueError):
            ingest(self.db, [
                record(2), "invalid-json"
            ], KEY)

        self.assertEqual(self.count(), 1)
        self.assertEqual(
            checkpoint(self.db)["cursor"], "cursor-1"
        )

    def test_distinct_events(self):
        ingest(self.db, [
            record(1), record(2), record(3)
        ], KEY)

        self.assertEqual(self.count(), 3)

    def test_privacy(self):
        ingest(self.db, [record(1)], KEY)

        payload = self.db.execute(
            "SELECT payload FROM journal_events"
        ).fetchone()[0]

        self.assertNotIn(
            "11111111-2222-4333-8444-555555555555",
            payload
        )
        self.assertNotIn("MESSAGE", payload)


if __name__ == "__main__":
    unittest.main()
