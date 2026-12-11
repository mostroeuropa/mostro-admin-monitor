"""Accounting tests with synthetic invoices, hashes and mocked transport."""

import json
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import accounting as a
import accounting_export
from accounting_events import ingest_accounting_events, initialize_accounting_events, render_accounting_event
from accounting_view import render_accounting

NOW = 1_800_000_000


def order(index, developer=12):
    return dict(ref=f"{index:024X}", escrow=f"{index * 4:064x}",
                payout=f"{index * 4 + 1:064x}",
                developer=f"{index * 4 + 2:064x}" if developer else None,
                amount=1000, fee=25, dev_fee=developer, dev_paid=int(bool(developer)))


class MockNode:
    def __init__(self, orders, budget=40):
        self.remaining = budget
        self.replies = {}
        self.calls = []
        for o in orders:
            self.replies[o["escrow"]] = dict(
                state="SETTLED", r_hash=o["escrow"], amt_paid_msat="1025000", settle_date=str(NOW - 60)
            )
            self.replies[o["payout"]] = dict(
                status="SUCCEEDED", payment_hash=o["payout"], value_msat="975000", fee_msat="3"
            )
            self.replies[o["developer"]] = dict(
                status="SUCCEEDED", payment_hash=o["developer"],
                value_msat=str(o["dev_fee"] * 1000), fee_msat="4"
            )

    def __call__(self, op, *args):
        self.remaining -= 1
        self.calls.append((op, args[-1]))
        return self.replies[args[-1]]


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.db"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(lambda: self.db.close())

    def test_integer_totals_and_zero_developer_fee(self):
        orders = [order(1), order(2, 0)]
        node = MockNode(orders)
        results, counts = a.collect(self.db, orders, node, NOW)
        self.assertEqual(counts, {})
        self.assertEqual(results[orders[0]["ref"]]["net_msat"], 37993)
        self.assertEqual(results[orders[1]["ref"]]["net_msat"], 49997)
        self.assertEqual(len(node.calls), 5)

    def test_pending_fee_uses_no_rpc(self):
        o = order(1)
        o["dev_paid"] = 0
        node = MockNode([o])
        self.assertEqual(a.collect(self.db, [o], node, NOW), ({}, {"unverifiable_or_pending": 1}))
        self.assertEqual(node.calls, [])

    def test_mismatches_and_future_timestamp_fail_closed(self):
        for index, wrong in enumerate(("r_hash", "amt_paid_msat", "settle_date", "payment_hash", "value_msat"), 1):
            o = order(index)
            node = MockNode([o])
            leg = "escrow" if index < 4 else "payout"
            node.replies[o[leg]][wrong] = str(NOW + 1)
            with self.subTest(field=wrong):
                self.assertEqual(a.collect(self.db, [o], node, NOW), ({}, {"unverified": 1}))

    def test_budget_and_fairness_persist_across_restart(self):
        orders = [order(1), order(2)]
        node = MockNode(orders, 4)
        node.replies[orders[0]["escrow"]]["state"] = "OPEN"
        self.assertEqual(a.collect(self.db, orders, node, NOW)[1], {"unverified": 1})
        self.assertEqual(len(node.calls), 4)
        self.db.close()
        self.db = sqlite3.connect(self.path)
        node = MockNode(orders, 4)
        results, counts = a.collect(self.db, orders, node, NOW + 2)
        self.assertEqual(set(results), {orders[1]["ref"]})
        self.assertEqual(counts, {"deferred": 1})
        self.assertEqual(node.calls, [])

    def test_failed_recent_order_does_not_block_historical_work(self):
        orders = [order(i) for i in range(1, 7)]
        for tick in range(len(orders)):
            node = MockNode(orders, 4)
            for o in orders[:-1]:
                node.replies[o["payout"]]["status"] = "FAILED"
            results, _ = a.collect(self.db, orders, node, NOW + tick * 60)
            self.assertLessEqual(len(node.calls), 4)
        self.assertIn(orders[-1]["ref"], results)

    def test_duplicate_hash_across_orders_and_cache(self):
        o, later = order(1), order(2)
        a.collect(self.db, [o], MockNode([o]), NOW)
        later["payout"] = o["payout"].upper()
        self.assertEqual(a.collect(self.db, [later, o], MockNode([o]), NOW), ({}, {"duplicate": 2}))
        self.assertEqual(a.collect(self.db, [later], MockNode([o]), NOW), ({}, {"duplicate": 1}))

    def test_decoded_invoice_uses_budget_and_validates_amount(self):
        o = order(1)
        node = MockNode([o], 4)
        payout = o.pop("payout")
        o["invoice"] = "lnbc" + "z" * 20
        node.replies[o["invoice"]] = dict(payment_hash=payout, num_msat="975000")
        results, _ = a.collect(self.db, [o], node, NOW)
        self.assertIn(o["ref"], results)
        self.assertEqual(node.remaining, 0)

    def test_late_decoded_collision_invalidates_cached_or_current_result(self):
        explicit, historical = order(1, 0), order(2, 0)
        historical["payout"] = None
        historical["invoice"] = "lnbc" + "z" * 20
        for reverse in (False, True):
            with self.subTest(reverse=reverse), sqlite3.connect(":memory:") as db:
                node = MockNode([explicit, historical])
                node.replies[historical["invoice"]] = {
                    "payment_hash": explicit["payout"], "num_msat": "975000",
                }
                orders = [historical, explicit] if reverse else [explicit, historical]
                self.assertEqual(a.collect(db, orders, node, NOW), ({}, {"duplicate": 2}))
                self.assertEqual(
                    a.collect(db, orders, MockNode([]), NOW + 1),
                    ({}, {"duplicate": 2}),
                )

    def test_invalid_cached_totals_fail_closed(self):
        o = order(1, 0)
        a.collect(self.db, [o], MockNode([o]), NOW)
        self.db.execute("UPDATE verified_v2 SET payload = ?", ('{"gross_msat":0}',))
        with self.assertRaisesRegex(a.Unverified, "Corrupt verification cache"):
            a.collect(self.db, [o], MockNode([]), NOW)

    def test_developer_obligation_cannot_exceed_gross_fee(self):
        o = order(1, 51)
        node = MockNode([o])
        self.assertEqual(a.collect(self.db, [o], node, NOW), ({}, {"unverifiable_or_pending": 1}))
        self.assertEqual(node.calls, [])

    def test_corrupt_database_does_not_publish(self):
        invalid = Path(self.temp.name) / "invalid.db"
        invalid.write_bytes(b"synthetic corrupt SQLite")
        with sqlite3.connect(invalid) as db:
            self.addCleanup(db.close)
            with self.assertRaises(sqlite3.DatabaseError):
                a.collect(db, [], MockNode([]), NOW)


class TransportAndReportingTests(unittest.TestCase):
    @patch("accounting.subprocess.run")
    def test_each_timeout_consumes_budget(self, command):
        rpc = a.Lightning(1, 3)
        command.side_effect = subprocess.TimeoutExpired("mock", 3)
        with self.assertRaises(a.Unverified):
            rpc("lookupinvoice", "synthetic")
        with self.assertRaises(a.Unverified):
            rpc("lookupinvoice", "synthetic")
        self.assertEqual(command.call_count, 1)

    @patch("accounting.subprocess.run")
    @patch("accounting.time.monotonic")
    def test_rpc_batch_deadline_bounds_the_last_call(self, monotonic, command):
        monotonic.side_effect = [0, 199, 200]
        command.return_value.stdout = "{}"
        rpc = a.Lightning(4, 5)
        self.assertEqual(rpc("lookupinvoice", "synthetic"), {})
        self.assertEqual(command.call_args.kwargs["timeout"], 1)
        with self.assertRaises(a.Unverified):
            rpc("lookupinvoice", "synthetic")
        self.assertEqual(command.call_count, 1)

    @patch("accounting.subprocess.run")
    def test_trackpayment_uses_final_stream_record(self, command):
        command.return_value.stdout = '{"status":"IN_FLIGHT"}\n{"status":"SUCCEEDED"}'
        self.assertEqual(a.Lightning(4, 5)("trackpayment", "--json", "synthetic"),
                         {"status": "SUCCEEDED"})

    def test_completion_during_startup_survives_reopening_queue(self):
        live, historical = order(1)["ref"], order(2)["ref"]
        tracked = {"tracked_orders": {ref: {"status": "success"} for ref in (live, historical)}}
        now = datetime.now(timezone.utc)
        trade = dict(gross_msat=5, developer_msat=1, routing_msat=1, net_msat=3,
                     settled_at=int(now.timestamp()))
        with tempfile.TemporaryDirectory() as directory:
            path, queue = Path(directory) / "summary.json", Path(directory) / "queue.db"
            db = sqlite3.connect(queue)
            initialize_accounting_events(db)
            self.assertEqual(ingest_accounting_events(db, tracked, path, new_completions=[live]), [])
            db.commit()
            db.close()
            a.atomic_json(path, dict(schema=2, generated_at=now.isoformat(), reconciled=2,
                                    trades={live: trade, historical: trade}))
            db = sqlite3.connect(queue)
            events = ingest_accounting_events(db, tracked, path)
            self.assertEqual([event["ref"] for event in events], [live])
            db.commit()
            db.close()
            db = sqlite3.connect(queue)
            self.assertEqual(ingest_accounting_events(db, tracked, path), [])
            db.close()

    @patch("accounting.urllib.request.urlopen", side_effect=OSError)
    def test_rate_fallback_rejects_invalid_or_stale_rate(self, _):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rate.json"
            rate = dict(source="Kraken", price="50000.00", timestamp=NOW - 301)
            a.atomic_json(path, rate, 0o600)
            self.assertEqual(a.exchange_rate(path, NOW), rate)
            self.assertIsNone(a.exchange_rate(path, NOW + 600))
            for invalid in ("NaN", "Infinity", "-5", "1e1000"):
                self.assertIsNone(a.rate_price(dict(rate, price=invalid), NOW))
            self.assertEqual(a.eur(100_000_000, a.rate_price(rate, NOW)), "50.00")

    def test_calendar_period_across_dst(self):
        tz = ZoneInfo("Europe/Rome")
        now = datetime(2026, 3, 29, 18, tzinfo=tz)
        midnight = int(datetime(2026, 3, 29, tzinfo=tz).timestamp())
        amounts = dict(gross_msat=8, developer_msat=2, routing_msat=1, net_msat=5)
        trades = {"early": dict(amounts, settled_at=midnight - 1),
                  "today": dict(amounts, settled_at=midnight)}
        self.assertEqual(a.summarize(trades, now, None)["today"]["trades"], 1)
        self.assertEqual(a.summarize(trades, now, None)["last_7_days"]["trades"], 2)

    def test_feed_timestamp_requires_offset(self):
        with self.assertRaises(a.Unverified):
            a.age_seconds("2026-01-01T12:00:00", datetime.now(timezone.utc))

    def test_notification_once_and_quote_timestamp(self):
        ref = order(1)["ref"]
        now = datetime.now(timezone.utc)
        trade = dict(gross_msat=5, developer_msat=1, routing_msat=1,
                     net_msat=3, settled_at=int(now.timestamp()))
        tracked = {"tracked_orders": {ref: {"status": "success"}}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "summary.json"
            with sqlite3.connect(":memory:") as db:
                self.addCleanup(db.close)
                initialize_accounting_events(db)
                empty = dict(schema=2, generated_at=now.isoformat(), trades={}, reconciled=0)
                a.atomic_json(path, empty)
                self.assertEqual(ingest_accounting_events(db, {}, path), [])
                populated = dict(empty, trades={ref: trade}, completed=1, reconciled=1,
                                 timezone="UTC", periods=a.summarize({ref: trade}, now, None),
                                 rate=dict(source="Kraken", price="50000", timestamp=int(now.timestamp())))
                a.atomic_json(path, populated)
                event, = ingest_accounting_events(db, tracked, path)
                self.assertIn("Kraken | " + now.strftime("%Y-%m-%d"), render_accounting_event(event))
                self.assertEqual(ingest_accounting_events(db, tracked, path), [])
                self.assertIn("EUR values at current market rate", render_accounting(path))


class InstallationSmokeTests(unittest.TestCase):
    def test_export_collect_and_publish_from_isolated_directories(self):
        o = order(1, 0)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("input", "output", "state"):
                (root / name).mkdir(mode=0o750)
            key = root / "reference.key"
            key.write_bytes(b"X" * 32)
            source = root / "fixture.db"
            with sqlite3.connect(source) as db:
                db.execute("""CREATE TABLE orders (
                    id, hash, buyer_invoice, payout_payment_hash, dev_fee_payment_hash,
                    amount, fee, dev_fee, dev_fee_paid, status
                )""")
                db.execute("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (b"synthetic", o["escrow"], None, o["payout"], None,
                            o["amount"], o["fee"], 0, 0, "success"))
            db.close()
            feed = root / "input" / "orders.json"
            output = root / "output" / "summary.json"
            original_umask = a.os.umask(0o077)
            self.addCleanup(a.os.umask, original_umask)
            with patch.dict(a.os.environ, MOSTRO_DB=str(source), MOSTRO_REFERENCE_KEY=str(key)):
                with patch.object(accounting_export, "TARGET", feed):
                    accounting_export.main()
            self.assertEqual(feed.stat().st_mode & 0o777, 0o640)
            node = MockNode([o])
            node.replies[o["escrow"]]["settle_date"] = str(int(datetime.now(timezone.utc).timestamp()) - 60)
            with patch.multiple(a, INPUT=feed, OUTPUT=output, STATE=root / "state"):
                with patch.object(a, "Lightning", return_value=node):
                    with patch.object(a, "exchange_rate", return_value=None):
                        a.main()
            data = json.loads(output.read_text())
            self.assertEqual(data["reconciled"], 1)
            self.assertEqual(output.stat().st_mode & 0o777, 0o640)
            self.assertNotIn(o["escrow"], output.read_text())
            self.assertNotIn(o["payout"], output.read_text())
            self.assertIn("49.997", "\n".join(render_accounting(output)))
