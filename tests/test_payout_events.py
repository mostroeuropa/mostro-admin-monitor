import copy
import unittest

from events import detect_events
from notifications import render_notification
from tests.test_notifications import snapshot, REF, STAMP


def payout_snapshot(failed=0, attempts=0):
    data = snapshot("settled-hold-invoice")
    details = data["trade_details"][REF]
    details["failed_payment"] = failed
    details["payment_attempts"] = attempts
    return data


class PayoutEventTests(unittest.TestCase):

    def names(self, old, new):
        return [
            e["event"] for e in detect_events(old, new)
        ]

    def test_failure(self):
        self.assertIn(
            "payout_failed",
            self.names(
                payout_snapshot(),
                payout_snapshot(1, 1)
            )
        )

    def test_retry(self):
        self.assertIn(
            "payout_retry",
            self.names(
                payout_snapshot(1, 1),
                payout_snapshot(1, 2)
            )
        )

    def test_no_duplicates(self):
        current = payout_snapshot(1, 2)
        self.assertEqual(
            self.names(current, copy.deepcopy(current)),
            []
        )

    def test_counter_reset(self):
        self.assertEqual(
            self.names(
                payout_snapshot(1, 3),
                payout_snapshot(1, 0)
            ),
            []
        )

    def test_legacy_snapshot(self):
        old = payout_snapshot()
        old.pop("trade_details")

        self.assertEqual(
            self.names(old, payout_snapshot(1, 2)),
            []
        )

    def test_completed_not_failed(self):
        old = payout_snapshot()
        new = snapshot("success")
        new["trade_details"][REF]["failed_payment"] = 1

        self.assertNotIn(
            "payout_failed",
            self.names(old, new)
        )

    def test_failure_notification(self):
        events = detect_events(
            payout_snapshot(),
            payout_snapshot(1, 1)
        )

        self.assertIn(
            "PAYOUT FAILURE FLAG",
            render_notification(events[0], STAMP)
        )

    def test_retry_notification(self):
        events = detect_events(
            payout_snapshot(1, 1),
            payout_snapshot(1, 2)
        )

        self.assertIn(
            "PAYOUT RETRY",
            render_notification(events[0], STAMP)
        )


if __name__ == "__main__":
    unittest.main()
