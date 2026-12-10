import copy
import unittest

from events import detect_events
from notifications import render_notification
from trade_details import build_trade_details

REF = "ABCDEF0123456789ABCDEF01"
STAMP = "2026-12-10T15:45:00+01:00"


def snapshot(status, held=0, released=0):
    order = {
        "kind": "sell",
        "status": status,
        "fiat_code": "EUR",
        "fiat_amount": 250,
        "amount": 500000,
        "premium": 3,
        "payment_method": "SEPA Instant",
        "fee": 2000,
        "dev_fee": 400,
        "dev_fee_paid": 0,
        "created_at": 1796910000,
        "taken_at": 1796910100,
        "invoice_held_at": held,
        "hold_settled_at": released,
        "success_at": None,
        "payment_attempts": 0,
        "failed_payment": 0,
    }

    return {
        "schema_version": 3,
        "tracked_orders": {REF: order},
        "tracked_disputes": {},
        "trade_details": {
            REF: build_trade_details(order)
        },
    }


class NotificationTests(unittest.TestCase):

    def test_initial_snapshot_silent(self):
        self.assertEqual(
            detect_events(None, snapshot("active")), []
        )

    def test_trade_started(self):
        old = snapshot("pending")
        new = snapshot("in-progress")
        events = detect_events(old, new)

        self.assertIn(
            "trade_started",
            [e["event"] for e in events]
        )

    def test_details_attached(self):
        events = detect_events(
            snapshot("pending"),
            snapshot("in-progress"),
        )
        self.assertEqual(
            events[0]["details"]["premium"], 3
        )

    def test_escrow_locked(self):
        events = detect_events(
            snapshot("waiting-payment"),
            snapshot("active", 1796910200),
        )
        self.assertIn(
            "escrow_locked",
            [e["event"] for e in events]
        )

    def test_fiat_sent(self):
        events = detect_events(
            snapshot("active", 1796910200),
            snapshot("fiat-sent", 1796910200),
        )
        self.assertIn(
            "fiat_sent",
            [e["event"] for e in events]
        )

    def test_escrow_released(self):
        events = detect_events(
            snapshot("fiat-sent", 1796910200),
            snapshot(
                "settled-hold-invoice",
                1796910200, 1796910500
            ),
        )
        self.assertIn(
            "escrow_released",
            [e["event"] for e in events]
        )

    def test_completed(self):
        events = detect_events(
            snapshot("settled-hold-invoice"),
            snapshot("success"),
        )
        self.assertIn(
            "trade_completed",
            [e["event"] for e in events]
        )

    def test_no_duplicate_events(self):
        current = snapshot(
            "success", 1796910200, 1796910500
        )
        self.assertEqual(
            detect_events(current, copy.deepcopy(current)),
            []
        )

    def test_legacy_snapshot(self):
        old = snapshot("active")
        old.pop("trade_details")

        events = detect_events(
            old, snapshot("fiat-sent")
        )
        self.assertEqual(events[0]["event"], "fiat_sent")

    def test_legacy_notification(self):
        event = {
            "event": "trade_completed",
            "ref": REF,
            "kind": "sell",
            "amount": 500000,
            "fiat_amount": 250,
            "fiat_code": "EUR",
        }

        text = render_notification(event, STAMP)
        self.assertIn("TRADE COMPLETED", text)

    def test_financial_notification(self):
        event = detect_events(
            snapshot("settled-hold-invoice"),
            snapshot("success"),
        )[0]

        text = render_notification(event, STAMP)

        self.assertIn("4,000 sats", text)
        self.assertIn("502,000 sats", text)
        self.assertIn("498,000 sats", text)
        self.assertIn("Net revenue: N/A", text)

    def test_release_notification(self):
        events = detect_events(
            snapshot("fiat-sent"),
            snapshot(
                "settled-hold-invoice",
                released=1796910500
            ),
        )

        event = next(
            e for e in events
            if e["event"] == "escrow_released"
        )

        self.assertIn(
            "ESCROW RELEASED",
            render_notification(event, STAMP)
        )

    def test_message_size(self):
        event = detect_events(
            snapshot("active"),
            snapshot("success"),
        )[0]

        event["details"]["status"] = "X" * 10000

        text = render_notification(event, STAMP)

        self.assertLessEqual(
            len(text.encode("utf-16-le")) // 2,
            4000
        )


if __name__ == "__main__":
    unittest.main()
