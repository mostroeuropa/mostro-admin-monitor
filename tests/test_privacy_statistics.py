import unittest

from payment_methods import sanitize_payment_method
from trade_details import build_trade_details
from trade_statistics import summarize


class PrivacyStatisticsTests(unittest.TestCase):

    def test_known_methods(self):
        self.assertEqual(
            sanitize_payment_method("Revolut,Bank Transfer,Wise"),
            "Revolut, Bank Transfer, Wise"
        )

    def test_private_text_removed(self):
        self.assertEqual(
            sanitize_payment_method(
                "SEPA, private@example.invalid"
            ),
            "SEPA, Other"
        )

    def test_duplicate_methods(self):
        self.assertEqual(
            sanitize_payment_method("Wise,wise,WISE"),
            "Wise"
        )

    def test_unknown(self):
        self.assertEqual(
            sanitize_payment_method(None), "Unknown"
        )

    def test_export_privacy(self):
        result = build_trade_details({
            "payment_method": "private@example.invalid"
        })
        self.assertEqual(result["payment_method"], "Other")

    def test_statistics(self):
        trade = build_trade_details({
            "status": "success",
            "amount": 100000,
            "fee": 400,
            "dev_fee": 80,
            "fiat_amount": 50,
            "fiat_code": "EUR",
            "payment_method": "SEPA",
        })

        result = summarize({"TEST": trade})

        self.assertEqual(result["completed_trades"], 1)
        self.assertEqual(result["volume_sats"], 100000)
        self.assertEqual(result["estimated_gross_fee_sats"], 800)
        self.assertEqual(
            result["estimated_before_routing_sats"], 720
        )
        self.assertIsNone(result["actual_net_revenue_msat"])

    def test_pending_excluded(self):
        result = summarize({
            "TEST": {"status": "pending", "amount": 100000}
        })
        self.assertEqual(result["completed_trades"], 0)
        self.assertEqual(result["volume_sats"], 0)


if __name__ == "__main__":
    unittest.main()
