import unittest

from payout_alerts import payout_alerts


class PayoutAlertTests(unittest.TestCase):

    def setUp(self):
        self.trade = {
            "status": "settled-hold-invoice",
            "hold_settled_at": 1000,
        }

    def test_before_threshold(self):
        self.assertEqual(
            payout_alerts(self.trade, 1899), []
        )

    def test_fifteen_minutes(self):
        result = payout_alerts(self.trade, 1900)
        self.assertEqual(
            result[0]["event"], "payout_delayed"
        )

    def test_thirty_minutes(self):
        result = payout_alerts(self.trade, 2800, [900])
        self.assertEqual(
            result[0]["event"], "payout_prolonged"
        )

    def test_no_duplicate(self):
        self.assertEqual(
            payout_alerts(self.trade, 2000, [900]), []
        )

    def test_no_duplicate_prolonged(self):
        self.assertEqual(
            payout_alerts(
                self.trade, 4000, [900, 1800]
            ), []
        )

    def test_completed_trade(self):
        self.trade["status"] = "success"
        self.assertEqual(
            payout_alerts(self.trade, 4000), []
        )

    def test_missing_timestamp(self):
        self.trade["hold_settled_at"] = None
        self.assertEqual(
            payout_alerts(self.trade, 4000), []
        )

    def test_future_timestamp(self):
        self.assertEqual(
            payout_alerts(self.trade, 500), []
        )

    def test_admin_settlement(self):
        self.trade["status"] = "settled-by-admin"
        self.assertEqual(
            payout_alerts(self.trade, 1900)[0]["event"],
            "payout_delayed"
        )

    def test_highest_threshold_only(self):
        result = payout_alerts(self.trade, 4000)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["threshold"], 1800)


if __name__ == "__main__":
    unittest.main()
