"""Synthetic end-to-end LND incident notification tests."""

import hashlib
import sqlite3
import unittest
from datetime import datetime, timezone

from mostro_log_parser import parse_line
from journal_notifications import (
    initialize_journal_notifications,
    ingest_journal_notifications,
)
from notifications import render_notification


class LndIntegrationTests(unittest.TestCase):

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        initialize_journal_notifications(self.db)
        self.base = 1735732800

    def tearDown(self):
        self.db.close()

    def stamp(self, offset):
        return datetime.fromtimestamp(
            self.base + offset, timezone.utc
        ).isoformat()

    def record(self, offset, message):
        event = parse_line(
            self.stamp(offset) + " " + message,
            b"x" * 32,
        )
        self.assertIsNotNone(event)
        event["event_id"] = hashlib.sha256(
            f"{offset}:{message}".encode()
        ).hexdigest()
        return event

    def snapshot(self, offset, records):
        return {
            "generated_at": self.stamp(offset),
            "journal_events": records,
            "trade_details": {},
        }

    def test_complete_incident(self):
        records = [
            self.record(
                0,
                "WARN mostrod::app::health::lnd_sync: "
                "LND did not answer GetInfo; "
                "outgoing payments wait after 60s",
            ),
            self.record(
                60,
                "WARN mostrod::scheduler: "
                "Skipping bond payout cycle: "
                "LND is not synced to chain or not reachable",
            ),
            self.record(
                61,
                "WARN mostrod::scheduler: "
                "Skipping dev fee cycle: "
                "LND is not synced to chain or not reachable",
            ),
            self.record(
                63,
                "WARN mostrod::scheduler: "
                "Skipping failed payment retries: "
                "LND is not synced to chain or not reachable",
            ),
            self.record(
                68,
                "INFO mostrod::app::health::lnd_sync: "
                "LND answers GetInfo again",
            ),
            self.record(
                83,
                "INFO mostrod::app::health::lnd_sync: "
                "LND is synced to chain again "
                "(block height Some(123456))",
            ),
        ]

        snapshot = self.snapshot(90, records)

        events = ingest_journal_notifications(
            self.db, snapshot, {}
        )

        self.assertEqual(len(events), 2)
        self.assertEqual(
            events[0]["event"], "lnd_incident_warning"
        )
        self.assertEqual(
            events[1]["event"], "lnd_incident_recovered"
        )
        self.assertEqual(events[1]["occurrences"], 3)
        self.assertEqual(events[1]["incident_duration"], 83)

        rendered = render_notification(
            events[1], self.stamp(90)
        )

        self.assertIn("LND RECOVERED", rendered)
        self.assertIn("Skipped cycles: 3", rendered)
        self.assertIn("83 seconds", rendered)

        self.db.commit()

        self.assertEqual(
            ingest_journal_notifications(
                self.db, snapshot, snapshot
            ),
            [],
        )

    def test_initial_snapshot_suppresses_history(self):
        event = self.record(
            0,
            "WARN mostrod::scheduler: "
            "Skipping dev fee cycle: "
            "LND is not synced to chain or not reachable",
        )

        snapshot = self.snapshot(30, [event])

        self.assertEqual(
            ingest_journal_notifications(
                self.db, snapshot, None
            ),
            [],
        )

        self.assertEqual(
            ingest_journal_notifications(
                self.db, snapshot, snapshot
            ),
            [],
        )

    def test_stale_event_suppression(self):
        event = self.record(
            0,
            "WARN mostrod::scheduler: "
            "Skipping dev fee cycle: "
            "LND is not synced to chain or not reachable",
        )

        self.assertEqual(
            ingest_journal_notifications(
                self.db, self.snapshot(600, [event]), {}
            ),
            [],
        )


if __name__ == "__main__":
    unittest.main()
