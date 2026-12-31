"""Migration tests using local snapshots and a synthetic read-only node."""

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import accounting as a
import legacy_accounting as m


def h(number):
    return f"{number:064x}"


class Node:
    def __init__(self, orders, budget):
        self.remaining = budget
        self.calls = []
        self.replies = {}
        for o in orders:
            ix = int(o["ref"], 16)
            self.replies[o["escrow"]] = {
                "state": "SETTLED", "r_hash": o["escrow"],
                "amt_paid_msat": "1025000", "settle_date": "100",
            }
            self.replies[h(ix * 10 + 1)] = {
                "status": "SUCCEEDED", "payment_hash": h(ix * 10 + 1),
                "value_msat": "975000", "fee_msat": "3",
            }
            self.replies[h(ix * 10 + 3)] = {
                "status": "FAILED", "payment_hash": h(ix * 10 + 3),
            }
            self.replies[o["developer"]] = {
                "status": "SUCCEEDED", "payment_hash": o["developer"],
                "value_msat": "12000", "fee_msat": "4",
            }

    def __call__(self, operation, *args):
        self.remaining -= 1
        assert self.remaining >= 0
        self.calls.append((operation, args[-1]))
        return self.replies[args[-1]]


class LegacyMigrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.source = root / "legacy.db"
        self.feed = root / "orders.json"
        self.stage = root / "stage"
        self.orders = []
        with closing(sqlite3.connect(self.source)) as db, db:
            db.executescript("""
                CREATE TABLE reconciled(ref TEXT PRIMARY KEY,fingerprint TEXT,payout_hash TEXT,payload TEXT);
                CREATE TABLE payout_candidates(ref TEXT,payment_hash TEXT,source TEXT,
                    PRIMARY KEY(ref,payment_hash,source));
                CREATE TABLE verified_candidate_sets(ref TEXT PRIMARY KEY,candidates TEXT);
                CREATE TABLE decoded_invoices(ref TEXT,digest TEXT,payment_hash TEXT,PRIMARY KEY(ref,digest));
            """)
            for i in range(1, 4):
                o = dict(ref=f"{i:024X}", escrow=h(i * 10), payout=None,
                         developer=h(i * 10 + 2), invoice=None,
                         expected_escrow_msat=1025000, expected_payout_msat=975000,
                         dev_fee=12, dev_paid=1, completed=True)
                self.orders.append(o)
                payout = h(i * 10 + 1)
                failed = h(i * 10 + 3)
                payload = dict(gross_msat=50000, developer_msat=12000,
                               routing_msat=7, net_msat=37993, settled_at=100,
                               reconciled_at=150, eur_at_reconciliation="0.01")
                db.execute("INSERT INTO reconciled VALUES(?,?,?,?)",
                           (o["ref"], m.legacy_fingerprint(o), payout, json.dumps(payload)))
                db.executemany("INSERT INTO payout_candidates VALUES(?,?,?)",
                               [(o["ref"], payout, "journal"), (o["ref"], failed, "journal")])
                db.execute("INSERT INTO verified_candidate_sets VALUES(?,?)",
                           (o["ref"], json.dumps(sorted([payout, failed]))))
        self.write_feed()

    def write_feed(self):
        self.feed.write_text(json.dumps({"schema": 1, "generated_at": datetime.now(timezone.utc).isoformat(),
                                         "orders": self.orders}))

    def mutate(self, sql, params=()):
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute(sql, params)

    def prepare(self):
        return m.prepare(self.source, self.feed, self.stage)

    def test_offline_copy_preserves_baseline_and_performs_no_verification(self):
        before = self.source.read_bytes()
        report = self.prepare()
        self.assertEqual(report["legacy_trades"], 3)
        self.assertEqual(report["legacy_totals_msat"]["net_msat"], 3 * 37993)
        self.assertEqual(report["v2_verified"], 0)
        staged_before = (self.stage / "accounting.db").read_bytes()
        check = m.evaluate(self.stage)
        self.assertEqual(check["rpc_calls"], 0)
        self.assertEqual(check["pending"], 3)
        self.assertFalse(check["ready"])
        self.assertEqual(before, self.source.read_bytes())
        self.assertEqual(staged_before, (self.stage / "accounting.db").read_bytes())
        self.assertEqual((self.stage / "orders.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.stage / "accounting.db").stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(self.stage / "accounting.db")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM verified_v2").fetchone(), (0,))
            raw = db.execute("SELECT payload FROM reconciled").fetchone()[0]
            self.assertEqual(json.loads(raw)["eur_at_reconciliation"], "0.01")

    def test_bounded_restart_full_identity_and_repeat_no_rpc(self):
        self.prepare()
        for expected in (1, 2, 3):
            node = Node(self.orders, 4)
            report = m.evaluate(self.stage, node)
            self.assertEqual(report["matched"], expected)
            self.assertEqual(report["rpc_calls"], 4)
            self.assertEqual(report["ready"], expected == 3)
        node = Node(self.orders, 4)
        self.assertTrue(m.evaluate(self.stage, node)["ready"])
        self.assertEqual(node.calls, [])
        report = m.evaluate(self.stage)
        self.assertEqual(report["matched_totals_msat"], report["legacy_totals_msat"])
        self.assertTrue(report["ready"])

    def test_fee_mismatch_and_same_money_different_payout_block_promotion(self):
        self.prepare()
        node = Node(self.orders, 20)
        node.replies[h(11)]["fee_msat"] = "8"
        node.replies[h(21)]["status"] = "FAILED"
        node.replies[h(23)].update(status="SUCCEEDED", value_msat="975000", fee_msat="3")
        report = m.evaluate(self.stage, node)
        self.assertEqual(report["mismatched"], 2)
        self.assertEqual(report["matched"], 1)
        self.assertFalse(report["ready"])

    def test_false_rpc_hash_cannot_promote_legacy_row(self):
        self.prepare()
        node = Node(self.orders, 20)
        node.replies[h(11)]["payment_hash"] = h(99)
        result = m.evaluate(self.stage, node)
        self.assertEqual(result["pending"], 1)
        self.assertFalse(result["ready"])

    def test_changed_candidate_set_fails_before_seed(self):
        self.mutate("INSERT INTO payout_candidates VALUES(?,?,?)",
                    (self.orders[0]["ref"], h(99), "journal"))
        with self.assertRaisesRegex(m.MigrationError, "candidate set"):
            self.prepare()
        self.assertFalse(self.stage.exists())

    def test_disagreeing_fingerprint_rejected(self):
        self.mutate("UPDATE reconciled SET fingerprint=? WHERE ref=?",
                    (h(99), self.orders[0]["ref"]))
        with self.assertRaisesRegex(m.MigrationError, "fingerprint"):
            self.prepare()

    def test_invalid_expected_amount_and_duplicate_ref_rejected(self):
        self.orders[0]["expected_escrow_msat"] += 1
        self.write_feed()
        with self.assertRaisesRegex(m.MigrationError, "expected amounts"):
            self.prepare()
        self.orders[0]["expected_escrow_msat"] -= 1
        self.orders.append(dict(self.orders[0]))
        self.write_feed()
        with self.assertRaisesRegex(m.MigrationError, "duplicate"):
            self.prepare()

    def test_new_journal_candidate_can_block_cross_order_ownership(self):
        (self.feed.parent / "journal-refs.json").write_text(json.dumps({
            "schema": 1, "references": [{"ref": self.orders[1]["ref"], "payment_hash": h(11)}]}))
        self.prepare()
        report = m.evaluate(self.stage, Node(self.orders, 20))
        self.assertEqual(report["pending"], 2)
        self.assertEqual(report["unresolved"]["duplicate"], 2)

    def test_historical_unlisted_candidate_reserves_ownership(self):
        self.mutate("INSERT INTO payout_candidates VALUES(?,?,?)", (f"{999:024X}", h(11), "journal"))
        with self.assertRaisesRegex(m.MigrationError, "ownership"):
            self.prepare()

    def test_unfinished_zero_amount_does_not_block_valid_snapshot(self):
        self.orders.append(dict(ref=f"{9:024X}", escrow=None, payout=None,
                                developer=None, invoice=None, expected_escrow_msat=0,
                                expected_payout_msat=0, dev_fee=0, dev_paid=0, completed=False))
        self.write_feed()
        self.assertEqual(self.prepare()["completed"], 3)

    def test_stage_cannot_be_overwritten_and_tampering_stops_check(self):
        self.prepare()
        with self.assertRaises(FileExistsError):
            self.prepare()
        with closing(sqlite3.connect(self.stage / "accounting.db")) as db, db:
            db.execute("UPDATE reconciled SET payload='{}'")
        with self.assertRaisesRegex(m.MigrationError, "snapshot changed"):
            m.evaluate(self.stage)

    def test_observation_snapshot_and_matching_decoded_invoice(self):
        o = self.orders[0]
        o["invoice"] = "lnbc" + "z" * 20
        self.write_feed()
        self.mutate("UPDATE reconciled SET fingerprint=? WHERE ref=?",
                    (m.legacy_fingerprint(o), o["ref"]))
        self.mutate("INSERT INTO decoded_invoices VALUES(?,?,?)",
                    (o["ref"], hashlib.sha256(o["invoice"].encode()).hexdigest(), h(11)))
        with closing(sqlite3.connect(self.feed.parent / "payout-observations.db")) as db, db:
            db.execute("CREATE TABLE observed_payouts(ref TEXT,payment_hash TEXT)")
            db.execute("INSERT INTO observed_payouts VALUES(?,?)", (o["ref"], h(11)))
        self.prepare()
        with closing(sqlite3.connect(self.stage / "accounting.db")) as db:
            sources = {r[0] for r in db.execute("SELECT source FROM payout_references WHERE ref=? AND hash=?",
                                                (o["ref"], h(11)))}
        self.assertIn("legacy_bolt11", sources)
        self.assertIn("legacy_marker_observation", sources)


if __name__ == "__main__":
    unittest.main()
