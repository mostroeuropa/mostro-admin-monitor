import unittest

from trade_details import (
    financial_summary,
    payment_state,
    build_trade_details,
    elapsed,
    format_duration,
    format_timestamp,
)


class TradeDetailsTests(unittest.TestCase):

    def setUp(self):
        self.order = {
            "kind": "sell",
            "status": "success",
            "fiat_code": "EUR",
            "fiat_amount": 11,
            "amount": 21814,
            "premium": 10,
            "fee": 65,
            "routing_fee": 0,
            "dev_fee": 13,
            "dev_fee_paid": 1,
            "payment_attempts": 0,
            "failed_payment": 1,
            "created_at": 1796816805,
            "taken_at": 1796825975,
            "invoice_held_at": 1796826034,
            "hold_settled_at": 1796828754,
            "success_at": None,
        }

    def test_gross_fee(self):
        result = financial_summary(self.order)
        self.assertEqual(result["gross_fee_sats"], 130)

    def test_escrow(self):
        result = financial_summary(self.order)
        self.assertEqual(result["expected_escrow_sats"], 21879)

    def test_payout(self):
        result = financial_summary(self.order)
        self.assertEqual(result["expected_payout_sats"], 21749)

    def test_revenue_before_routing(self):
        result = financial_summary(self.order)
        self.assertEqual(
            result["revenue_before_routing_sats"], 117
        )

    def test_unknown_net_revenue(self):
        result = financial_summary(self.order)
        self.assertIsNone(result["net_revenue_msat"])

    def test_unknown_routing_fee(self):
        result = financial_summary(self.order)
        self.assertIsNone(result["buyer_routing_fee_msat"])

    def test_historical_failure(self):
        self.assertEqual(
            payment_state(self.order),
            "completed_with_failure_flag",
        )

    def test_success_without_failure(self):
        self.order["failed_payment"] = 0
        self.assertEqual(payment_state(self.order), "completed")

    def test_active_payout_failure(self):
        self.order["status"] = "settled-hold-invoice"
        self.assertEqual(
            payment_state(self.order),
            "payout_failure_flag",
        )

    def test_payout_claimed(self):
        self.order["status"] = "settled-hold-invoice"
        self.order["payout_claimed_at"] = 1796828800
        self.assertEqual(
            payment_state(self.order),
            "payout_claimed",
        )

    def test_canceled(self):
        self.order["status"] = "canceled"
        self.assertEqual(payment_state(self.order), "closed")

    def test_range_order(self):
        self.order["amount"] = 0
        result = financial_summary(self.order)
        self.assertIsNone(result["expected_escrow_sats"])
        self.assertIsNone(result["expected_payout_sats"])

    def test_missing_fee(self):
        self.order["fee"] = None
        result = financial_summary(self.order)
        self.assertIsNone(result["gross_fee_sats"])

    def test_missing_timestamp(self):
        self.assertEqual(format_timestamp(None), "N/A")

    def test_zero_timestamp(self):
        self.assertEqual(format_timestamp(0), "N/A")

    def test_invalid_duration(self):
        self.assertIsNone(elapsed(200, 100))

    def test_duration_format(self):
        self.assertEqual(format_duration(3661), "1h 1m 1s")

    def test_trade_durations(self):
        result = build_trade_details(self.order)
        durations = result["durations"]
        self.assertEqual(durations["take_to_escrow"], 59)
        self.assertEqual(durations["escrow_to_release"], 2720)
        self.assertIsNone(durations["total_trade"])

    def test_bond_details(self):
        bond = {
            "role": "taker",
            "state": "released",
            "amount_sats": 1000,
        }
        result = build_trade_details(self.order, [bond])
        self.assertEqual(
            result["bonds"][0]["amount_sats"], 1000
        )

    def test_sensitive_fields_excluded(self):
        self.order["preimage"] = "secret"
        self.order["buyer_invoice"] = "secret"
        self.order["master_buyer_pubkey"] = "secret"

        result = build_trade_details(self.order)

        self.assertNotIn("preimage", result)
        self.assertNotIn("buyer_invoice", result)
        self.assertNotIn("master_buyer_pubkey", result)


if __name__ == "__main__":
    unittest.main()
