"""Synthetic operator console contract tests."""

import csv
import io
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import accounting as a
import dashboard as d
import lnd_incidents as incidents
from tests.test_accounting import order, MockNode, NOW


def fixture(root):
    now = datetime.now(timezone.utc)
    end = int(now.timestamp()) - 1
    trades = {}
    with closing(sqlite3.connect(root / "history.db")) as db, db:
        db.execute("CREATE TABLE trade_history(ref,status,payload,last_seen)")
        incidents.initialize(db)
        for offset, event in [
            (500, "lnd_rpc_failure"),
            (430, "lnd_rpc_restored"),
            (420, "lnd_sync_failure"),
        ]:
            incidents.advance(db, dict(event=event), end - offset)
        for i in range(60):
            ref = f"{i:024X}"
            at = end - i * 86400
            item = dict(
                amount=10000 + i,
                kind="sell" if i % 2 else "buy",
                fiat_code="CHF" if i % 2 else "EUR",
                fiat_amount=15,
                payment_method="SEPA" if i else " =1+2,<script>",
                premium=5,
                created_at=at - 200,
                taken_at=at - 90,
                success_at=at,
                payment_attempts=2,
            )
            if i == 0:
                item.update(
                    disputes=[
                        dict(ref="D" * 24, status="initiated", created_at=at - 80)
                    ]
                )
            db.execute(
                "INSERT INTO trade_history VALUES(?,?,?,?)",
                (ref, "success", json.dumps(item), now.isoformat()),
            )
            gross = 50000 + i * 100
            cost = 55000 if i == 0 else 200 + i
            trades[ref] = dict(
                gross_msat=gross,
                developer_msat=1000,
                routing_msat=cost,
                net_msat=gross - 1000 - cost,
                settled_at=at,
            )
    data = dict(
        schema=2,
        reconciled=60,
        completed=62,
        generated_at=now.isoformat(),
        timezone="UTC",
        trades=trades,
        periods=a.summarize(trades, now, None),
        rate=dict(source="Kraken", price="80000", timestamp=end),
    )
    (root / "summary.json").write_text(json.dumps(data))
    return data


class Console(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = fixture(self.root)
        self.db = self.root / "history.db"
        self.summary = self.root / "summary.json"
        server = d.HTTPServer(("127.0.0.1", 0), d.BaseHTTPRequestHandler)
        self.port = server.server_port
        server.RequestHandlerClass = d.handler(self.summary, self.db, self.port)
        thread = threading.Thread(
            target=server.serve_forever, args=(0.01,), daemon=True
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def get(self, path, status=200, **headers):
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=3)) as conn:
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            self.assertEqual(response.status, status, path)
            if status == 200:
                self.assertIn(
                    "frame-ancestors 'none'",
                    response.getheader("Content-Security-Policy"),
                )
                if ".csv" in path:
                    self.assertIn(
                        path.split("?")[0][1:],
                        response.getheader("Content-Disposition"),
                    )
            return response.read().decode()

    def test_views_and_read_only(self):
        before = self.db.read_bytes()
        for v in d.VIEWS:
            page = self.get("/?period=lifetime&view=" + v)
            self.assertNotIn("<script>", page)
            self.assertIn("Trade summary", page)
            self.assertNotIn("<aside>", page)
            self.assertNotIn("lnd_rpc_restored", page)
            self.assertIn("&lt;script&gt;", page)
            self.assertIn("1m 30s", page)
            self.assertIn("Next", page)
            self.assertIn("Open disputes", page)
            self.assertIn("3,048.430 sat", page)
            self.assertIn("2.44 EUR", page)
        self.assertEqual(before, self.db.read_bytes())
        self.assertEqual(len(list(self.root.iterdir())), 2)

    def test_period_aliases_and_disputes(self):
        ref = "0" * 24
        now = int(datetime.now(timezone.utc).timestamp())
        today = datetime.now(timezone.utc).date().isoformat()
        with closing(sqlite3.connect(self.db)) as db, db:
            status, payload = db.execute("SELECT status,payload FROM trade_history WHERE ref=?", (ref,)).fetchone()
            payload = json.loads(payload)
            payload["created_at"] = now - 7 * 86400
            payload["disputes"].append(dict(status="resolved", ref="F"*24))
            db.execute("UPDATE trade_history SET payload=? WHERE ref=?", (json.dumps(payload), ref))
            db.execute("INSERT INTO trade_history VALUES(?,?,?,?)", ("A"*24, "success", json.dumps(dict(amount=5000,success_at=now-1,created_at=now-86400)), datetime.now(timezone.utc).isoformat()))
        t = self.data["trades"][ref]
        t.update(incoming_msat=1000000, outgoing_msat=900000, lightning=dict(
            **{"in":[dict(channel=101,amount_msat=1000000,fee_msat=0)],
               "out":[dict(channel=102,amount_msat=300000,fee_msat=200),
                      dict(channel=102,amount_msat=600000,fee_msat=300)]}))
        self.summary.write_text(json.dumps(self.data))
        (self.root/"channel_aliases.json").write_text(json.dumps({"101":"Example In", "102":"Example <Out>"}))
        page = self.get("/?period=custom&start="+today+"&end="+today+"&lang=it")
        self.assertIn("Scambi completati</span><strong>2", page)
        self.assertIn("Guadagno netto scambi", page)
        self.assertIn("Example &lt;Out&gt;</td><td>1</td><td>0</td><td>1", page)
        self.assertIn("Example In", page)
        self.assertNotIn("resolved</td>", page)
        self.assertIn("Dispute in corso <span class=\"count\">1", page)
        self.assertIn("Scambi con ricavi verificati nel periodo: 1", page)
        future = self.get("/?period=custom&start=2099-01-01&end=2099-01-01")
        self.assertIn("Completed trades</span><strong>0", future)
        self.assertIn('Open disputes <span class="count">1', future)

    def test_alias_map_invalid_and_duplicates(self):
        path = self.root / "channel_aliases.json"
        path.write_text('{"101":"Same","102":"Same","1":"\\n","not-id":"bad"}')
        aliases = d.load_aliases(path)
        self.assertEqual(aliases, {101:"Same",102:"Same"})
        row = dict(gross_msat=10, developer_msat=0, routing_msat=0, net_msat=10,
                   incoming_msat=1000, outgoing_msat=1000, lightning={
                   "in":[dict(channel=101,amount_msat=1000,fee_msat=0)],
                   "out":[dict(channel=102,amount_msat=1000,fee_msat=0)]})
        page = d.channel_ranking([row],aliases,lambda en,it:en)
        self.assertIn("Same (101)", page)
        self.assertIn("Same (102)", page)
        path.write_text("{")
        self.assertEqual(d.load_aliases(path), {})

    def test_alias_helper(self):
        from tools.update_channel_aliases import merge
        old = {"45":"Historical"}
        result = merge(old, {"channels":[{"chan_id":"18446744073709551615","peer_alias":"Example"}]})
        self.assertEqual(result, {"45":"Historical","18446744073709551615":"Example"})
        with self.assertRaises(ValueError):
            merge(old, {"channels":[{"chan_id":"45"}]})
        self.assertEqual(old, {"45":"Historical"})

    def test_csv(self):
        def read(path):
            return list(csv.DictReader(io.StringIO(self.get(path))))

        trades = read("/trades.csv?period=lifetime&page=2")
        self.assertEqual(len(trades), 60)
        self.assertTrue(trades[0]["Advertised methods"].startswith("'"))
        self.assertEqual(
            len(
                read(
                    "/trades.csv?period=lifetime&fiat=CHF&direction=SELL&method=SEPA&status=completed"
                )
            ),
            30,
        )
        rows = read("/accounting.csv?period=lifetime")
        self.assertEqual(
            sum(int(r["net_msat"]) for r in rows),
            self.data["periods"]["lifetime"]["net_msat"],
        )
        self.assertEqual(int(rows[0]["net_msat"]), -6000)
        day = rows[0]["settled_at"][:10]
        self.assertEqual(
            len(read("/accounting.csv?period=custom&start=" + day + "&end=" + day)), 1
        )
        for p in d.RANGES[:-1]:
            self.get("/?view=reports&period=" + p)

    def test_fail_closed(self):
        self.get("/", 403, Host="other.example")
        self.get("/", 403, **{"Sec-Fetch-Site": "cross-site"})
        self.get("/../summary.json", 404)
        for arg in [
            "page=0",
            "period=custom",
            "currency=ZZ",
            "tz=../etc",
            "theme=red",
            "view=bad",
            "view=trades&view=reports",
        ]:
            self.get("/?" + arg, 400)
        self.assertNotIn("<svg/onload", self.get("/?view=trades&method=%3Csvg/onload"))
        self.data["trades"]["0" * 24]["net_msat"] = 0
        self.summary.write_text(json.dumps(self.data))
        self.get("/accounting.csv", 503)
        self.summary.write_text("{")
        self.get("/", 503)
        self.summary.unlink()
        self.assertIn("Health · degraded", self.get("/?view=health"))
        self.get("/", 503)

    def test_legacy(self):
        self.data.pop("trades")
        self.data["schema"] = 1
        self.summary.write_text(json.dumps(self.data))
        self.assertIn("Aggregate snapshot", self.get("/?view=reports&period=lifetime"))
        self.get("/accounting.csv", 503)
        self.db.write_bytes(b"bad")
        self.get("/", 503)

    def test_rate(self):
        with (
            patch.dict(d._RATE_CACHE, {}, clear=True),
            patch.dict(d._RETRY, {}, clear=True),
            patch("urllib.request.urlopen") as fetch,
        ):
            fetch.return_value.__enter__.return_value.read.return_value = (
                b'{"data":{"base":"BTC","currency":"PEN","amount":"12345.67"}}'
            )
            self.assertEqual(str(d.display_rate({}, "PEN", 100, True)[0]), "12345.67")
            self.assertIn("Coinbase", d.display_rate({}, "PEN", 200, True)[1])
            fetch.assert_called_once_with(
                "https://api.coinbase.com/v2/prices/BTC-PEN/spot", timeout=3
            )
            fetch.side_effect = HTTPError("x", 429, "slow", {}, None)
            self.assertIn("STALE", d.display_rate({}, "PEN", 500, True)[1])
            self.assertIsNone(d.display_rate({}, "USD", 501, True)[0])
            self.assertEqual(fetch.call_count, 2)
            self.assertIsNone(d.display_rate({}, "PEN", 4000, True)[0])


class Evidence(unittest.TestCase):
    def test_parts_and_retry(self):
        o = order(1, 0)
        node = MockNode([o])
        invoice = node.replies[o["escrow"]]
        invoice["htlcs"] = [dict(state="SETTLED", chan_id="7", amt_msat="1025000")]
        payment = node.replies[o["payout"]]
        payment["htlcs"] = [dict(status="FAILED")] + [
            dict(
                status="SUCCEEDED",
                route=dict(
                    total_amt_msat=v + fee, total_fees_msat=fee, hops=[dict(chan_id=i)]
                ),
            )
            for i, v, fee in [(8, 500000, 1), (9, 475000, 2)]
        ]
        with closing(sqlite3.connect(":memory:")) as db:
            result = a.collect(db, [o], node, NOW)[0][o["ref"]]
        self.assertIn("500.000", d.lightning_panel([result]))
        ev = result["lightning"]
        self.assertEqual((ev["htlcs"], ev["failed_htlcs"]), (3, 1))
        self.assertEqual(sum(p["fee_msat"] for p in ev["out"]), 3)
        self.assertEqual(ev["in"][0]["channel"], 7)
        self.assertNotIn(o["escrow"], json.dumps(result))
        payment["htlcs"].pop()
        self.assertEqual(a.channel_parts(payment), [])
        self.assertEqual(
            a.lightning_evidence(invoice, [dict(status="FAILED")])["failed_payments"], 1
        )

    def test_hold(self):
        o = dict(order(1), disputed=True, completed=False)
        node = MockNode([o])
        item = node.replies[o["escrow"]]
        item.update(state="OPEN", creation_date=NOW - 1, expiry=60)
        self.assertEqual(
            a.dispute_holds([o], node, NOW)[o["ref"]]["expires_at"], NOW + 59
        )
        item.update(state="ACCEPTED")
        self.assertNotIn("expires_at", a.dispute_holds([o], node, NOW)[o["ref"]])
        item.update(r_hash="f" * 64)
        self.assertEqual(a.dispute_holds([o], node, NOW), {})

    def test_legacy_enrichment_is_bounded_and_non_destructive(self):
        orders = [order(1), order(2)]
        with closing(sqlite3.connect(":memory:")) as db:
            results, _ = a.collect(db, orders, MockNode(orders), NOW)
            for ref, t in results.items():
                for k in ("lightning", "incoming_msat", "outgoing_msat"):
                    t.pop(k)
                db.execute(
                    "UPDATE verified_v2 SET payload=? WHERE ref=?", (json.dumps(t), ref)
                )
            node = MockNode(orders)
            a.enrich_cached(db, orders, results, node, NOW, 0)
            self.assertFalse(node.calls)
            node.replies[orders[0]["payout"]]["fee_msat"] = "4"
            a.enrich_cached(db, orders, results, node, NOW, 1)
            self.assertEqual(len(node.calls), 3)
            self.assertNotIn("lightning", results[orders[0]["ref"]])
            a.enrich_cached(db, orders, results, node, NOW + 1, 1)
            self.assertEqual(len(node.calls), 6)
            self.assertIn("lightning", results[orders[1]["ref"]])
            replay, _ = a.collect(db, orders, MockNode(orders, 0), NOW + 2)
            self.assertEqual(replay, results)
