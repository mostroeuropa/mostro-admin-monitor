import json
import unittest

from mostro_log_parser import parse_line, order_ref

KEY = b"x" * 32
ORDER = "11111111-2222-4333-8444-555555555555"
HASH = "a" * 64


class LogParserTests(unittest.TestCase):

    def parse(self, module, message, level="INFO"):
        return parse_line(
            f"2026-12-09T15:06:16.959850Z "
            f"{level} mostrod::{module}: {message}",
            KEY,
        )

    def test_release(self):
        result = self.parse(
            "util",
            f"Released: Order Id {ORDER}: hold invoice settled"
        )
        self.assertEqual(result["event"], "escrow_settled")
        self.assertEqual(result["ref"], order_ref(ORDER, KEY))

    def test_failure(self):
        result = self.parse(
            "util",
            f"Sending message action=PaymentFailed "
            f"order_id={ORDER} request_id=-"
        )
        self.assertEqual(
            result["event"], "payment_failure_reported"
        )

    def test_relay_warning_ignored(self):
        result = self.parse(
            "util",
            f"message not accepted by every relay "
            f"action=PaymentFailed order_id={ORDER}",
            "WARN"
        )
        self.assertIsNone(result)

    def test_in_flight(self):
        result = self.parse(
            "app::release",
            f"Order Id {ORDER}: keeping payout claim "
            f"for hash {HASH}: no terminal state after 75s;",
            "WARN"
        )
        self.assertEqual(result["event"], "payout_in_flight")
        self.assertEqual(result["timeout_seconds"], 75)
        self.assertNotIn(HASH, json.dumps(result))
        self.assertNotIn(ORDER, json.dumps(result))

    def test_invoice_rejected(self):
        result = self.parse(
            "app::add_invoice",
            f"Ignoring buyer invoice update for order {ORDER}: "
            "not in settled-hold-invoice or a payout is already in flight",
            "WARN"
        )
        self.assertEqual(
            result["event"], "buyer_invoice_rejected"
        )

    def test_dev_fee(self):
        result = self.parse(
            "app::dev_fee",
            f"Dev fee payment succeeded for order {ORDER}"
            f" - amount: 13 sats, hash: {HASH}"
        )
        self.assertEqual(result["amount_sats"], 13)
        self.assertNotIn(HASH, json.dumps(result))

    def test_dev_fee_verified(self):
        result = self.parse(
            "app::dev_fee",
            f"VERIFICATION: order_id={ORDER}, "
            f'dev_fee_paid=true, hash=Some("{HASH}")'
        )
        self.assertEqual(result["event"], "dev_fee_verified")

    def test_escrow_timeout(self):
        result = self.parse(
            "scheduler",
            f"Order Id {ORDER}: Hold invoice canceled"
            " - seller did not pay it in time"
        )
        self.assertEqual(
            result["event"], "escrow_payment_timeout"
        )

    def test_lnd_unavailable(self):
        result = self.parse(
            "scheduler",
            "Skipping bond payout cycle: "
            "LND is not synced to chain or not reachable",
            "WARN"
        )
        self.assertEqual(result["event"], "lnd_unavailable")

    def test_periodic_noise(self):
        self.assertIsNone(self.parse(
            "app::dev_fee",
            "Checking for unpaid development fees"
        ))

    def test_order_dump_ignored(self):
        self.assertIsNone(self.parse(
            "util",
            f"Edited order: Order {{ id: {ORDER} }}"
        ))

    def test_invalid_key(self):
        with self.assertRaises(ValueError):
            parse_line("test", b"invalid")

    def test_invalid_line(self):
        self.assertIsNone(parse_line("invalid", KEY))


if __name__ == "__main__":
    unittest.main()
