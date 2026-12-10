import json
import sqlite3
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

import exporter
from trade_details import ORDER_FIELDS, BOND_FIELDS


class ExporterTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        directory = Path(self.temp.name)
        self.db = directory / "test.db"
        self.key = directory / "reference.key"
        self.key.write_bytes(b"T" * 32)

        self.order_id = b"O" * 16
        self.dispute_id = b"D" * 16

        with sqlite3.connect(self.db) as db:
            db.execute(
                "CREATE TABLE orders (id BLOB, "
                + ", ".join(ORDER_FIELDS) + ")"
            )

            db.execute(
                "CREATE TABLE bonds "
                "(order_id BLOB, child_order_id BLOB, "
                + ", ".join(BOND_FIELDS) + ")"
            )

            db.execute("""
                CREATE TABLE disputes (
                    id BLOB,
                    order_id BLOB,
                    status TEXT,
                    order_previous_status TEXT,
                    created_at INTEGER,
                    taken_at INTEGER
                )
            """)

            db.execute("""
                INSERT INTO orders (
                    id, kind, status, fiat_code,
                    fiat_amount, amount, fee,
                    dev_fee, dev_fee_paid,
                    failed_payment, premium,
                    payment_method, taken_at,
                    invoice_held_at, hold_settled_at
                ) VALUES (
                    ?, 'sell', 'success', 'EUR',
                    11, 21814, 65,
                    13, 1, 1, 10,
                    'SEPA', 1000, 1059, 3779
                )
            """, (self.order_id,))

            db.execute("""
                INSERT INTO bonds (
                    order_id, role, state, amount_sats
                ) VALUES (?, 'taker', 'released', 1000)
            """, (self.order_id,))

            db.execute("""
                INSERT INTO disputes VALUES (
                    ?, ?, 'released', 'dispute',
                    2000, 2100
                )
            """, (self.dispute_id, self.order_id))

        with patch.object(
            exporter, "DB",
            self.db.as_uri() + "?mode=ro"
        ), patch.object(
            exporter, "Path",
            return_value=self.key
        ):
            self.snapshot = exporter.collect()

        self.ref = exporter.reference(
            b"T" * 32, b"order", self.order_id
        )

        self.details = self.snapshot[
            "trade_details"
        ][self.ref]

    def test_schema_compatibility(self):
        self.assertEqual(
            self.snapshot["schema_version"], 3
        )

    def test_reference_compatibility(self):
        self.assertIn(
            self.ref, self.snapshot["tracked_orders"]
        )

    def test_completed_count(self):
        self.assertEqual(
            self.snapshot["completed_total"], 1
        )

    def test_financial_details(self):
        self.assertEqual(
            self.details["financial"]["gross_fee_sats"],
            130
        )

    def test_bond_association(self):
        self.assertEqual(len(self.details["bonds"]), 1)
        self.assertEqual(
            self.details["bonds"][0]["amount_sats"],
            1000
        )

    def test_dispute_association(self):
        self.assertEqual(
            len(self.details["disputes"]), 1
        )
        self.assertEqual(
            self.details["disputes"][0]["status"],
            "released"
        )

    def test_payment_method(self):
        self.assertEqual(
            self.details["payment_method"], "SEPA"
        )

    def test_historical_failure(self):
        self.assertEqual(
            self.details["payment_state"],
            "completed_with_failure_flag"
        )

    def test_unknown_net_revenue(self):
        self.assertIsNone(
            self.details["financial"]["net_revenue_msat"]
        )

    def test_json_serialization(self):
        json.dumps(self.snapshot)

    def test_no_sensitive_fields(self):
        serialized = json.dumps(self.snapshot)

        for field in (
            "preimage",
            "buyer_invoice",
            "master_buyer_pubkey",
            "master_seller_pubkey",
            "payout_payment_hash",
            "dev_fee_payment_hash",
        ):
            self.assertNotIn(
                '"' + field + '"', serialized
            )


if __name__ == "__main__":
    unittest.main()
