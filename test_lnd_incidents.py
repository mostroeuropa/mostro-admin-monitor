import sqlite3
import unittest
import tempfile
from pathlib import Path

import lnd_incidents as incident
from mostro_log_parser import parse_line


class IncidentTests(unittest.TestCase):

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        incident.initialize(self.db)

    def tearDown(self):
        self.db.close()

    def event(self, name, timestamp, cycle=None):
        return incident.advance(
            self.db,
            {"event": name, "cycle": cycle},
            timestamp,
        )

    def test_parser(self):
        messages = [
            (
                "WARN mostrod::scheduler: Skipping failed payment retries: "
                "LND is not synced to chain or not reachable",
                "lnd_unavailable",
            ),
            (
                "WARN mostrod::app::health::lnd_sync: "
                "LND did not answer GetInfo; outgoing payments wait after 60s",
                "lnd_rpc_failure",
            ),
            (
                "INFO mostrod::app::health::lnd_sync: "
                "LND answers GetInfo again",
                "lnd_rpc_restored",
            ),
            (
                "INFO mostrod::app::health::lnd_sync: "
                "LND is synced to chain again (block height Some(123456))",
                "lnd_sync_restored",
            ),
        ]

        for message, expected in messages:
            with self.subTest(expected=expected):
                result = parse_line(
                    "2025-01-01T12:00:00Z " + message,
                    b"x" * 32,
                )
                self.assertEqual(result["event"], expected)

    def test_aggregation(self):
        self.event("lnd_unavailable", 100, "bond payout")
        self.event("lnd_unavailable", 101, "dev fee")
        self.event("lnd_unavailable", 103, "failed payment retries")
        self.assertEqual(incident.flush(self.db, 122), [])
        result = incident.flush(self.db, 123)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["occurrences"], 3)
        self.assertEqual(len(result[0]["affected_cycles"]), 3)
        self.assertEqual(incident.flush(self.db, 200), [])

    def test_recovery(self):
        self.event("lnd_rpc_failure", 100)
        incident.flush(self.db, 160)
        result = self.event("lnd_rpc_restored", 160)
        self.assertTrue(incident.load(self.db)["closed"])
        self.assertEqual(self.event("lnd_sync_restored", 180), [])
        self.assertEqual(result[0]["event"], "lnd_incident_recovered")
        self.assertEqual(result[0]["incident_duration"], 60)

    def test_no_false_recovery(self):
        self.event("lnd_rpc_failure", 100)
        incident.flush(self.db, 160)
        self.assertEqual(incident.flush(self.db, 10000), [])
        self.assertFalse(incident.load(self.db)["closed"])

    def test_escalation(self):
        self.event("lnd_rpc_failure", 100)
        incident.flush(self.db, 160)
        self.assertEqual(self.event("lnd_rpc_failure", 279), [])
        result = self.event("lnd_rpc_failure", 280)
        self.assertEqual(result[0]["event"], "lnd_incident_critical")
        self.assertEqual(self.event("lnd_rpc_failure", 340), [])

    def test_new_incident(self):
        self.event("lnd_unavailable", 100, "dev fee")
        self.event("lnd_sync_restored", 130)
        self.event("lnd_unavailable", 200, "bond payout")
        state = incident.load(self.db)
        self.assertEqual(state["skipped"], 1)
        self.assertEqual(state["first"], 200)

    def test_separate_incidents_without_recovery(self):
        self.event("lnd_unavailable", 100, "dev fee")
        incident.flush(self.db, 160)

        result = self.event(
            "lnd_unavailable", 1000, "bond payout"
        )
        self.assertEqual(result, [])

        state = incident.load(self.db)
        self.assertEqual(state["first"], 1000)
        self.assertEqual(state["skipped"], 1)
        self.assertFalse(state["critical"])
        self.assertFalse(state["closed"])

    def test_recovery_without_open_incident(self):
        self.assertEqual(
            self.event("lnd_sync_restored", 100), []
        )
        self.assertIsNone(incident.load(self.db))

    def test_out_of_order_event(self):
        self.event("lnd_rpc_failure", 200)
        self.assertEqual(
            self.event("lnd_sync_restored", 100), []
        )
        self.assertFalse(incident.load(self.db)["closed"])

    def test_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.db"
            db = sqlite3.connect(path)
            incident.initialize(db)
            incident.advance(
                db, {"event": "lnd_rpc_failure"}, 100
            )
            incident.flush(db, 160)
            db.commit()
            db.close()

            db = sqlite3.connect(path)
            incident.initialize(db)
            self.assertEqual(incident.flush(db, 150), [])
            result = incident.advance(
                db, {"event": "lnd_sync_restored"}, 180
            )
            self.assertEqual(
                result[0]["event"], "lnd_incident_recovered"
            )
            db.close()

    def test_transient_rpc_failure(self):
        self.event("lnd_rpc_failure", 100)
        self.assertEqual(
            self.event("lnd_rpc_restored", 115), []
        )
        self.assertEqual(
            self.event("lnd_health_ok", 116), []
        )
        self.assertTrue(incident.load(self.db)["closed"])
        self.assertEqual(incident.flush(self.db, 300), [])

    def test_independent_rpc_incidents(self):
        for start in (100, 736):
            self.assertEqual(
                self.event("lnd_rpc_failure", start), []
            )
            self.assertEqual(
                self.event("lnd_rpc_restored", start + 15), []
            )
            self.assertEqual(
                self.event("lnd_health_ok", start + 16), []
            )
            self.assertTrue(incident.load(self.db)["closed"])
            self.assertEqual(
                incident.load(self.db)["first"], start
            )

    def test_transient_sync_failure(self):
        self.event("lnd_sync_failure", 100)
        self.assertEqual(
            self.event("lnd_sync_restored", 115), []
        )
        self.assertTrue(incident.load(self.db)["closed"])

    def test_warning_boundary(self):
        self.event("lnd_rpc_failure", 100)
        self.assertEqual(incident.flush(self.db, 159), [])
        result = incident.flush(self.db, 160)
        self.assertEqual(len(result), 1)
        self.assertEqual(
            result[0]["event"], "lnd_incident_warning"
        )

    def test_rpc_recovery_does_not_prove_sync(self):
        self.event("lnd_sync_failure", 100)
        self.event("lnd_rpc_failure", 110)
        self.event("lnd_rpc_restored", 125)
        self.assertFalse(incident.load(self.db)["closed"])
        self.event("lnd_sync_restored", 130)
        self.assertTrue(incident.load(self.db)["closed"])

    def test_health_recovery_after_warning(self):
        self.event("lnd_rpc_failure", 100)
        incident.flush(self.db, 160)
        self.event("lnd_sync_failure", 164)
        self.event("lnd_rpc_restored", 165)
        result = self.event("lnd_health_ok", 170)
        self.assertEqual(len(result), 1)
        self.assertEqual(
            result[0]["event"], "lnd_incident_recovered"
        )
        self.assertEqual(
            result[0]["recovery_reason"], "lnd_health_ok"
        )

    def test_new_parser_messages(self):
        messages = [
            (
                "WARN mostrod::app::health::lnd_sync: "
                "LND reports synced_to_chain = false "
                "(block height Some(123456)); "
                "outgoing payments wait after 60s",
                "lnd_sync_failure",
            ),
            (
                "INFO mostrod::app::health::publisher: "
                "Published health event: status ok, seq 123",
                "lnd_health_ok",
            ),
        ]
        for message, expected in messages:
            result = parse_line(
                "2025-01-01T12:00:00Z " + message,
                b"x" * 32,
            )
            self.assertIsNotNone(result)
            self.assertEqual(result["event"], expected)

    def test_generic_degraded_is_not_lnd_failure(self):
        result = parse_line(
            "2025-01-01T12:00:00Z "
            "INFO mostrod::app::health::publisher: "
            "Published health event: status degraded, seq 123",
            b"x" * 32,
        )
        self.assertIsNone(result)

    def test_rollback(self):
        self.db.commit()
        self.event("lnd_rpc_failure", 100)
        self.db.rollback()
        self.assertIsNone(incident.load(self.db))


if __name__ == "__main__":
    unittest.main()
