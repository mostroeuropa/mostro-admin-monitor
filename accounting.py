import collections
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

APP = Path("/opt/mostro-accounting")
STATE = Path("/var/lib/mostro-accounting")
INPUT = Path("/var/lib/mostro-accounting-input/orders.json")
OUTPUT = Path("/var/lib/mostro-accounting-output/summary.json")
TZ = ZoneInfo("UTC")

CLI = [
    str(APP / "lncli"),
    "--rpcserver=" + os.environ.get("LND_RPC_SERVER", "127.0.0.1:10009"),
    "--tlscertpath=" + str(APP / "lnd-tls.cert"),
    "--macaroonpath=" + str(APP / "accounting.macaroon"),
]

def valid_hash(value):
    return isinstance(value, str) and bool(
        re.fullmatch(r"[0-9a-fA-F]{64}", value)
    )

def rpc(*args):
    try:
        p = subprocess.run(
            CLI + list(args),
            capture_output=True,
            text=True,
            timeout=15
        )
        if p.returncode == 0:
            return json.loads(p.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None

def payment(value):
    if not valid_hash(value):
        return None
    result = rpc("trackpayment", "--json", value)
    if result and result.get("status") == "SUCCEEDED":
        return result
    return None

def atomic_json(path, data, mode=0o640):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
            os.fchmod(f.fileno(), mode)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)

def exchange_rate():
    path = STATE / "rate.json"
    cached = None

    try:
        cached = json.loads(path.read_text())
        if time.time() - cached["timestamp"] < 300:
            return cached
    except (OSError, ValueError, KeyError, TypeError):
        pass

    try:
        url = (
            "https://api.kraken.com/0/public/"
            "Ticker?pair=XBTEUR"
        )
        with urllib.request.urlopen(url, timeout=10) as r:
            result = json.load(r)

        if result["error"]:
            raise ValueError("Kraken error")

        price = Decimal(
            next(iter(result["result"].values()))["c"][0]
        )

        if not price.is_finite() or price <= 0:
            raise ValueError("Invalid price")

        rate = {
            "price": str(price),
            "timestamp": time.time(),
            "source": "Kraken"
        }

        atomic_json(path, rate, 0o600)
        return rate

    except Exception:
        return cached

def eur(msat, rate):
    if not rate:
        return None

    if time.time() - rate["timestamp"] > 900:
        return None

    return str(
        (Decimal(msat) * Decimal(rate["price"])
         / Decimal(100_000_000_000))
        .quantize(Decimal("0.01"))
    )

def fingerprint(order):
    return hashlib.sha256(
        json.dumps(order, sort_keys=True).encode()
    ).hexdigest()

def reconcile(order, payout_hash):
    escrow = rpc("lookupinvoice", order["escrow"])
    if not escrow or escrow.get("state") != "SETTLED":
        return None

    payout = payment(payout_hash)
    if not payout:
        return None

    developer = payment(order["developer"])
    if not developer:
        return None

    try:
        incoming = int(escrow["amt_paid_msat"])
        outgoing = int(payout["value_msat"])
        dev = int(developer["value_msat"])
        routing = (
            int(payout["fee_msat"])
            + int(developer["fee_msat"])
        )

        if min(incoming, outgoing, dev, routing) < 0:
            return None

        if incoming == 0 or outgoing == 0:
            return None

        if int(payout["fee_msat"]) < 0:
            return None

        if int(developer["fee_msat"]) < 0:
            return None

        settled = int(escrow.get("settle_date") or 0)

        return {
            "gross_msat": incoming - outgoing,
            "developer_msat": dev,
            "routing_msat": routing,
            "net_msat": incoming - outgoing - dev - routing,
            "settled_at": settled,
            "reconciled_at": int(time.time())
        }

    except (KeyError, ValueError, TypeError):
        return None

def main():
    os.umask(0o077)

    feed = json.loads(INPUT.read_text())
    age = (
        datetime.now(timezone.utc)
        - datetime.fromisoformat(feed["generated_at"])
    ).total_seconds()

    if feed["schema"] != 1 or not -30 <= age <= 300:
        raise RuntimeError("Invalid accounting feed")

    db = sqlite3.connect(STATE / "accounting.db")

    db.execute("""
        CREATE TABLE IF NOT EXISTS reconciled (
            ref TEXT PRIMARY KEY,
            fingerprint TEXT NOT NULL,
            payout_hash TEXT NOT NULL,
            payload TEXT NOT NULL
        )
    """)

    cached = {
        row[0]: row[1:]
        for row in db.execute("""
            SELECT ref, fingerprint, payout_hash, payload
            FROM reconciled
        """)
    }

    prepared = []
    hashes = collections.Counter()
    refs = collections.Counter()
    counts = collections.Counter()
    budget = 40

    for order in feed["orders"]:
        ref = order["ref"]
        refs[ref] += 1
        fp = fingerprint(order)
        old = cached.get(ref)

        payout = order.get("payout")

        if not valid_hash(payout):
            payout = None

            if old and old[0] == fp:
                payout = old[1]
            elif order.get("invoice") and budget > 0:
                budget -= 1
                decoded = rpc(
                    "decodepayreq", order["invoice"]
                )
                if decoded:
                    payout = decoded.get("payment_hash")

        values = [
            order.get("escrow"),
            payout,
            order.get("developer")
        ]

        for value in values:
            if valid_hash(value):
                hashes[value.lower()] += 1

        prepared.append((order, fp, payout, values))

    rate = exchange_rate()
    results = {}

    for order, fp, payout, values in prepared:
        ref = order["ref"]

        if not all(valid_hash(v) for v in values):
            counts["unresolved"] += 1
            continue

        if refs[ref] != 1 or any(
            hashes[v.lower()] != 1 for v in values
        ):
            counts["duplicate"] += 1
            continue

        old = cached.get(ref)

        if old and old[0] == fp and old[1] == payout:
            result = json.loads(old[2])
        else:
            if budget <= 0:
                counts["deferred"] += 1
                continue

            budget -= 1
            result = reconcile(order, payout)

            if result is None:
                counts["unverified"] += 1
                continue

            result["eur_at_reconciliation"] = eur(
                result["net_msat"], rate
            )

            with db:
                db.execute("""
                    INSERT INTO reconciled
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(ref) DO UPDATE SET
                        fingerprint=excluded.fingerprint,
                        payout_hash=excluded.payout_hash,
                        payload=excluded.payload
                """, (ref, fp, payout, json.dumps(result)))

        results[ref] = result

    db.close()

    now = datetime.now(TZ)
    today = now.replace(
        hour=0, minute=0, second=0, microsecond=0
    )

    periods = {
        "today": today.timestamp(),
        "last_7_days": (now - timedelta(days=7)).timestamp(),
        "month": today.replace(day=1).timestamp(),
        "lifetime": 0
    }

    summary = {}

    for name, start in periods.items():
        selected = [
            r for r in results.values()
            if name == "lifetime"
            or r["settled_at"] >= start
        ]

        total = {
            key: sum(r[key] for r in selected)
            for key in (
                "gross_msat", "developer_msat",
                "routing_msat", "net_msat"
            )
        }

        total["trades"] = len(selected)
        total["eur_current"] = eur(
            total["net_msat"], rate
        )

        summary[name] = total

    atomic_json(OUTPUT, {
        "schema": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "completed": len(feed["orders"]),
        "reconciled": len(results),
        "unresolved": dict(counts),
        "rate": rate,
        "period_basis": "escrow_settlement",
        "periods": summary,
        "trades": results
    })

    print(
        "Accounting:",
        len(results), "/", len(feed["orders"]),
        "reconciled"
    )

    print(
        "Net:",
        Decimal(summary["lifetime"]["net_msat"]) / 1000,
        "sats;",
        summary["lifetime"]["eur_current"],
        "EUR"
    )

if __name__ == "__main__":
    main()
