"""Read-only Lightning reconciliation and sanitized accounting publication."""

import base64
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import time
import urllib.request
from zoneinfo import ZoneInfo

STATE = Path(os.getenv("ACCOUNTING_STATE", "/var/lib/mostro-accounting"))
INPUT = Path(os.getenv("ACCOUNTING_INPUT", "/var/lib/mostro-accounting-input/orders.json"))
OUTPUT = Path(os.getenv("ACCOUNTING_OUTPUT", "/var/lib/mostro-accounting-output/summary.json"))
PERIODS = ("today", "last_7_days", "month", "lifetime")
TOTALS = ("gross_msat", "developer_msat", "routing_msat", "net_msat")
AMOUNT_MAX = 2_100_000_000_000_000_000


class Unverified(ValueError):
    """The available records cannot establish the trade totals."""


def integer(value, minimum=0, maximum=AMOUNT_MAX):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value):
        value = int(value)
    if type(value) is not int or not minimum <= value <= maximum:
        raise Unverified("Invalid integer")
    return value


def age_seconds(value, now):
    if not isinstance(value, str):
        raise Unverified("Missing timestamp")
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise Unverified("Timestamp needs a UTC offset")
    return (now - stamp).total_seconds()


def payment_hash(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value):
        return value.lower()
    return None


def invoice_hash(value):
    if payment_hash(value):
        return payment_hash(value)
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9+/]{43}=", value):
        return base64.b64decode(value).hex()
    return None


class Lightning:
    def __init__(self, budget, timeout):
        self.remaining = budget
        self.timeout = timeout
        self.command = [
            os.getenv("LND_CLI", "/usr/local/bin/lncli"),
            "--rpcserver=" + os.getenv("LND_RPC_SERVER", "127.0.0.1:10009"),
            "--tlscertpath=" + os.getenv("LND_TLS_CERT", "/etc/mostro-accounting/credentials/tls.cert"),
            "--macaroonpath=" + os.getenv("LND_MACAROON", "/etc/mostro-accounting/credentials/accounting.macaroon"),
        ]

    def __call__(self, operation, *args):
        if operation not in {"lookupinvoice", "decodepayreq", "trackpayment"}:
            raise Unverified("Unsupported accounting RPC")
        if self.remaining <= 0:
            raise Unverified("RPC budget exhausted")
        self.remaining -= 1
        try:
            process = subprocess.run(
                [*self.command, operation, *args], capture_output=True,
                text=True, timeout=self.timeout, check=True,
            )
            if operation == "trackpayment":
                decoder = json.JSONDecoder()
                stream = process.stdout.lstrip()
                result = None
                while stream:
                    result, end = decoder.raw_decode(stream)
                    stream = stream[end:].lstrip()
            else:
                result = json.loads(process.stdout)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise Unverified("LND request failed") from exc
        if not isinstance(result, dict):
            raise Unverified("Unexpected LND response")
        return result


def atomic_json(path, data, mode=0o640):
    fd, name = tempfile.mkstemp(prefix=".accounting-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, allow_nan=False)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


def rate_price(rate, now, ttl=900):
    try:
        stamp = rate["timestamp"]
        if rate["source"] != "Kraken" or type(stamp) is not int:
            return None
        if not 0 <= now - stamp <= ttl:
            return None
        raw_price = rate["price"]
        if not isinstance(raw_price, str) or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,12})?", raw_price):
            return None
        price = Decimal(raw_price)
        if price.is_finite() and Decimal("0.01") <= price <= Decimal("1000000000"):
            return price
    except (AttributeError, InvalidOperation, KeyError, TypeError, ValueError):
        pass
    return None


def exchange_rate(path, now):
    cached = None
    try:
        cached = json.loads(path.read_text())
    except (OSError, ValueError):
        pass
    if rate_price(cached, now, ttl=300) is not None:
        return cached

    try:
        url = "https://api.kraken.com/0/public/Ticker?pair=XBTEUR"
        with urllib.request.urlopen(url, timeout=10) as response:
            data = json.loads(response.read(65536))
        if data["error"] or len(data["result"]) != 1:
            raise Unverified("Unexpected Kraken response")
        result = data["result"]
        ticker = result.get("XXBTZEUR", result.get("XBTEUR"))
        price = ticker["c"][0]
        if not isinstance(price, str):
            raise Unverified("Unexpected Kraken price type")
        rate = {"price": price, "timestamp": int(now), "source": "Kraken"}
        if rate_price(rate, now) is None:
            raise Unverified("Invalid Kraken price")
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return cached if rate_price(cached, now) is not None else None
    try:
        atomic_json(path, rate, 0o600)
    except OSError:
        pass
    return rate


def eur(msat, price):
    if price is None:
        return None
    return str((Decimal(msat) * price / 100_000_000_000).quantize(Decimal("0.01")))


def expected_trade(order):
    amount = integer(order.get("amount"), minimum=1)
    fee = integer(order.get("fee"), maximum=amount - 1)
    developer = integer(order.get("dev_fee"))
    escrow = payment_hash(order.get("escrow"))
    payout = payment_hash(order.get("payout"))
    dev_hash = payment_hash(order.get("developer"))
    invoice = order.get("invoice")
    if order.get("payout") and not payout:
        raise Unverified("Invalid recorded payout hash")
    if not escrow or (not payout and not invoice):
        raise Unverified("Missing payment reference")
    if developer == 0 and order.get("developer"):
        raise Unverified("Conflicting zero developer fee")
    if developer and (not dev_hash or integer(order.get("dev_paid"), maximum=1) != 1):
        raise Unverified("Developer fee pending")
    return (amount + fee) * 1000, (amount - fee) * 1000, developer * 1000


def verify_payment(rpc, expected_hash, expected_amount):
    result = rpc("trackpayment", "--json", expected_hash)
    if (result.get("status") != "SUCCEEDED"
            or payment_hash(result.get("payment_hash")) != expected_hash
            or integer(result.get("value_msat")) != expected_amount):
        raise Unverified("Payment mismatch")
    return integer(result.get("fee_msat"))


def reconcile(rpc, order, amounts, claims, own_hashes, now):
    incoming, outgoing, developer = amounts
    escrow = payment_hash(order["escrow"])
    payout = payment_hash(order.get("payout"))
    dev_hash = payment_hash(order.get("developer"))
    if not payout:
        if not isinstance(order["invoice"], str) or not re.fullmatch(r"lnbc[0-9a-z]{10,4096}", order["invoice"].lower()):
            raise Unverified("Invalid historical invoice")
        decoded = rpc("decodepayreq", order["invoice"])
        payout = payment_hash(decoded.get("payment_hash"))
        if not payout or integer(decoded.get("num_msat")) not in (0, outgoing):
            raise Unverified("Invoice mismatch")
    hashes = [entry for entry in (escrow, payout, dev_hash) if entry]
    if len(set(hashes)) != len(hashes) or any(claims[h] > (h in own_hashes) for h in hashes):
        raise Unverified("Duplicate payment reference")
    invoice = rpc("lookupinvoice", escrow)
    if (invoice.get("state") != "SETTLED" or invoice_hash(invoice.get("r_hash")) != escrow
            or integer(invoice.get("amt_paid_msat")) != incoming):
        raise Unverified("Escrow mismatch")
    settled = integer(invoice.get("settle_date"), minimum=1, maximum=int(now))
    routing = verify_payment(rpc, payout, outgoing)
    if developer:
        routing += verify_payment(rpc, dev_hash, developer)
    gross = incoming - outgoing
    return hashes, dict(gross_msat=gross, developer_msat=developer, routing_msat=routing,
                        net_msat=gross - developer - routing, settled_at=settled)


def initialize(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS verified_v2 (
            ref TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
            hashes TEXT NOT NULL, payload TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS work_v2 (
            ref TEXT PRIMARY KEY, attempted INTEGER NOT NULL,
            retry_at INTEGER NOT NULL, failures INTEGER NOT NULL
        )
    """)


def fingerprint(order):
    return hashlib.sha256(json.dumps(order, sort_keys=True).encode()).hexdigest()


def declared_hashes(order):
    return [h for field in ("escrow", "payout", "developer")
            if (h := payment_hash(order.get(field)))]


def collect(db, orders, rpc, now):
    initialize(db)
    if any(not isinstance(o, dict) or not re.fullmatch(r"[A-F0-9]{24}", str(o.get("ref")))
           for o in orders):
        raise Unverified("Invalid accounting order")
    refs = Counter(o["ref"] for o in orders)
    cache = {ref: (fp, json.loads(hashes), json.loads(payload))
             for ref, fp, hashes, payload in db.execute("SELECT * FROM verified_v2")}
    work = {ref: (attempted, retry_at, failures)
            for ref, attempted, retry_at, failures in db.execute("SELECT * FROM work_v2")}
    claims = Counter()
    for order in orders:
        old = cache.get(order["ref"])
        claims.update(set(declared_hashes(order)) | (set(old[1]) if old else set()))
    for ref, (_, hashes, _) in cache.items():
        if ref not in refs:
            claims.update(hashes)

    counts = Counter()
    results = {}
    sequence = max((row[0] for row in work.values()), default=0)
    for order in sorted(orders, key=lambda o: work.get(o["ref"], (0, 0, 0))[0]):
        ref = order["ref"]
        old = cache.get(ref)
        fp = fingerprint(order)
        hashes = set(declared_hashes(order)) | (set(old[1]) if old else set())
        if refs[ref] != 1 or any(claims[h] != 1 for h in hashes):
            counts["duplicate"] += 1
            continue
        if old and old[0] == fp:
            results[ref] = old[2]
            continue
        try:
            amounts = expected_trade(order)
        except Unverified:
            counts["unverifiable_or_pending"] += 1
            continue
        _, retry_at, failures = work.get(ref, (0, 0, 0))
        if retry_at > now or rpc.remaining < 2 + int(not payment_hash(order.get("payout"))) + bool(amounts[2]):
            counts["deferred"] += 1
            continue
        sequence += 1
        try:
            verified_hashes, result = reconcile(rpc, order, amounts, claims, hashes, now)
        except Unverified:
            failures = min(failures + 1, 10)
            retry_at = now + min(1800, 15 * 2 ** failures)
            counts["unverified"] += 1
        else:
            retry_at = failures = 0
            db.execute("INSERT OR REPLACE INTO verified_v2 VALUES (?, ?, ?, ?)",
                       (ref, fp, json.dumps(verified_hashes), json.dumps(result)))
            claims.update(set(verified_hashes) - hashes)
            results[ref] = result
        db.execute("INSERT OR REPLACE INTO work_v2 VALUES (?, ?, ?, ?)",
                   (ref, sequence, retry_at, failures))
        db.commit()
    return results, dict(counts)


def summarize(trades, now, price):
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    starts = (today, today - timedelta(days=6), today.replace(day=1), None)
    summary = {}
    for name, start in zip(PERIODS, starts):
        selected = [trade for trade in trades.values()
                    if start is None or trade["settled_at"] >= start.timestamp()]
        totals = {key: sum(trade[key] for trade in selected) for key in TOTALS}
        summary[name] = dict(totals, trades=len(selected), eur_current=eur(totals["net_msat"], price))
    return summary


def main():
    os.umask(0o077)
    with (STATE / "collector.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        now = datetime.now(timezone.utc)
        feed = json.loads(INPUT.read_text())
        if (feed["schema"] != 2 or not -30 <= age_seconds(feed["generated_at"], now) <= 300
                or not isinstance(feed["orders"], list)):
            raise Unverified("Invalid accounting feed")
        budget = integer(os.getenv("ACCOUNTING_RPC_BUDGET", "40"), 4, 1000)
        timeout = integer(os.getenv("ACCOUNTING_RPC_TIMEOUT", "5"), 1, 60)
        tz = ZoneInfo(os.getenv("MOSTRO_MONITOR_TIMEZONE", "UTC"))
        with closing(sqlite3.connect(STATE / "accounting.db", timeout=5)) as db:
            results, counts = collect(db, feed["orders"], Lightning(budget, timeout), int(now.timestamp()))
        rate = exchange_rate(STATE / "rate.json", time.time())
        atomic_json(OUTPUT, {
            "schema": 2, "generated_at": datetime.now(timezone.utc).isoformat(),
            "completed": len(feed["orders"]), "reconciled": len(results),
            "unresolved": counts, "rate": rate, "period_basis": "escrow_settlement",
            "timezone": tz.key,
            "periods": summarize(results, now.astimezone(tz), rate_price(rate, time.time())),
            "trades": results,
        })


if __name__ == "__main__":
    try:
        main()
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        raise SystemExit("Accounting collection failed; check feed, state and configuration") from None
