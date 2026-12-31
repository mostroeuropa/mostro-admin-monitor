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
        self.deadline = time.monotonic() + 200
        self.command = [
            os.getenv("LND_CLI", "/usr/local/bin/lncli"),
            "--rpcserver=" + os.getenv("LND_RPC_SERVER", "127.0.0.1:10009"),
            "--tlscertpath=" + os.getenv("LND_TLS_CERT", "/etc/mostro-accounting/credentials/tls.cert"),
            "--macaroonpath=" + os.getenv("LND_MACAROON", "/etc/mostro-accounting/credentials/accounting.macaroon"),
        ]

    def __call__(self, operation, *args):
        if operation not in {"lookupinvoice", "decodepayreq", "trackpayment"}:
            raise Unverified("Unsupported accounting RPC")
        remaining_time = self.deadline - time.monotonic()
        if remaining_time <= 0:
            self.remaining = 0
        if self.remaining <= 0:
            raise Unverified("RPC budget exhausted")
        self.remaining -= 1
        try:
            process = subprocess.run(
                [*self.command, operation, *args], capture_output=True,
                text=True, timeout=min(self.timeout, remaining_time), check=True,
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


def expected_trade(order, *, durable=False):
    amount = integer(order.get("amount"), minimum=1)
    fee = integer(order.get("fee"), maximum=amount - 1)
    developer = integer(order.get("dev_fee"), maximum=2 * fee)
    if (amount + fee) * 1000 > AMOUNT_MAX:
        raise Unverified("Escrow exceeds supported range")
    escrow = payment_hash(order.get("escrow"))
    payout = payment_hash(order.get("payout"))
    dev_hash = payment_hash(order.get("developer"))
    invoice = order.get("invoice")
    if order.get("payout") and not payout:
        raise Unverified("Invalid recorded payout hash")
    if not escrow or (not payout and not invoice and not durable):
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


def decode_payout(rpc, order):
    invoice = order.get("invoice")
    if not isinstance(invoice, str) or not re.fullmatch(r"lnbc[0-9a-z]{10,4096}", invoice.lower()):
        raise Unverified("Invalid historical invoice")
    decoded = rpc("decodepayreq", invoice)
    payout = payment_hash(decoded.get("payment_hash"))
    if not payout:
        raise Unverified("Invalid decoded payment hash")
    return payout, decoded.get("num_msat")


def channel_parts(record, incoming=False):
    """Publish only balanced, terminal shards. Never export routes or peer IDs."""
    parts = []
    try:
        for item in record["htlcs"]:
            if incoming:
                if item["state"] != "SETTLED":
                    continue
                channel = item["chan_id"]
                amount = integer(item["amt_msat"], 1)
                fee = 0
            else:
                if item["status"] != "SUCCEEDED":
                    continue
                route = item["route"]
                channel = route["hops"][0]["chan_id"]
                fee = integer(route["total_fees_msat"])
                amount = integer(route["total_amt_msat"], fee + 1) - fee
            parts.append(dict(channel=integer(channel, 1, 2**64-1),
                              amount_msat=amount, fee_msat=fee))
        if sum(p["amount_msat"] for p in parts) != integer(
                record["amt_paid_msat" if incoming else "value_msat"], 1):
            return []
        if not incoming and sum(p["fee_msat"] for p in parts) != integer(record["fee_msat"]):
            return []
    except (KeyError, IndexError, TypeError, ValueError):
        return []
    return parts


def lightning_evidence(invoice, payments):
    evidence = {"in": channel_parts(invoice, True), "out": [],
                "failed_payments": 0, "observed_payments": len(payments)}
    attempts = []
    for payment in payments:
        if payment["status"] == "FAILED":
            evidence["failed_payments"] += 1
        else:
            evidence["out"].extend(channel_parts(payment))
        items = payment.get("htlcs")
        if not isinstance(items, list) or not items or any(
                not isinstance(h, dict) or h.get("status") not in ("FAILED", "SUCCEEDED")
                for h in items):
            attempts = None
        elif attempts is not None:
            attempts.extend(items)
    if attempts is not None:
        evidence.update(htlcs=len(attempts),
                        failed_htlcs=sum(h["status"] == "FAILED" for h in attempts))
    return evidence


def reconcile(rpc, order, amounts, payout, now):
    incoming, outgoing, developer = amounts
    escrow = payment_hash(order["escrow"])
    dev_hash = payment_hash(order.get("developer"))
    hashes = [entry for entry in (escrow, payout, dev_hash) if entry]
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
    db.execute("CREATE TABLE IF NOT EXISTS payout_references(ref TEXT,hash TEXT,source TEXT,witness TEXT NOT NULL,PRIMARY KEY(ref,hash,source))")
    db.execute("CREATE TABLE IF NOT EXISTS verified_evidence(ref TEXT PRIMARY KEY,signature TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS work_evidence(ref TEXT PRIMARY KEY,generation TEXT NOT NULL)")
    db.execute("""
        CREATE TABLE IF NOT EXISTS verified_v2 (
            ref TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
            hashes TEXT NOT NULL, payload TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS decoded_claims (
            ref TEXT NOT NULL, fingerprint TEXT NOT NULL, hash TEXT NOT NULL,
            PRIMARY KEY (ref, fingerprint)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS work_v2 (
            ref TEXT PRIMARY KEY, attempted INTEGER NOT NULL,
            retry_at INTEGER NOT NULL, failures INTEGER NOT NULL
        )
    """)


def fingerprint(order):
    value={k:v for k,v in order.items() if k != "completed"}
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def observe(db, ref, value, source, witness=""):
    h=payment_hash(value)
    if not isinstance(ref,str) or not re.fullmatch(r"[A-F0-9]{24}",ref) or not h:
        raise Unverified("Invalid durable payment reference")
    db.execute("""INSERT INTO payout_references VALUES(?,?,?,?)
        ON CONFLICT(ref,hash,source) DO UPDATE SET witness=max(witness,excluded.witness)""",
        (ref,h,source,witness))


def load_reference_sources(directory):
    journal=directory / "journal-refs.json"
    references=[]
    if journal.exists():
        value=json.loads(journal.read_text())
        if value.get("schema")!=1 or not isinstance(value.get("references"),list):
            raise Unverified("Invalid private journal reference feed")
        references=value["references"]
    observations=[]
    path=directory / "payout-observations.db"
    if path.exists():
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as ledger:
            observations=ledger.execute("SELECT ref,payment_hash FROM observed_payouts").fetchall()
    return references,observations


def declared_hashes(order):
    return [h for field in ("escrow", "payout", "developer")
            if (h := payment_hash(order.get(field)))]


def collect(db, orders, rpc, now, *, journal_refs=(), observations=()):
    initialize(db)
    if any(not isinstance(o, dict) or not re.fullmatch(r"[A-F0-9]{24}", str(o.get("ref")))
           or type(o.get("completed",True)) is not bool for o in orders):
        raise Unverified("Invalid accounting order")
    refs = Counter(o["ref"] for o in orders)
    cache = {}
    for ref, fp, raw_hashes, raw_payload in db.execute("SELECT * FROM verified_v2"):
        hashes, payload = json.loads(raw_hashes), json.loads(raw_payload)
        if (not isinstance(hashes, list) or len(hashes) not in (2, 3)
                or any(payment_hash(h) != h or h is None for h in hashes)
                or len(set(hashes)) != len(hashes)
                or not isinstance(payload, dict)
                or any(type(payload.get(k)) is not int for k in (*TOTALS, "settled_at"))
                or payload["net_msat"] != payload["gross_msat"] - payload["developer_msat"] - payload["routing_msat"]
                or min(payload[k] for k in TOTALS[:-1]) < 0
                or not 0 < payload["settled_at"] <= now):
            raise Unverified("Corrupt verification cache")
        cache[ref] = fp, hashes, payload
    for ref, old in cache.items():
        if not db.execute("SELECT 1 FROM payout_references WHERE ref=? AND hash=?",(ref,old[1][1])).fetchone():
            observe(db,ref,old[1][1],"verified")
    for order in orders:
        if order.get("payout"):
            observe(db,order["ref"],order["payout"],"marker")
    for ref,h in observations:
        observe(db,ref,h,"observation")
    for value in journal_refs:
        if value.get("claimed_status") not in ("FAILED","SUCCEEDED"):
            raise Unverified("Invalid journal claim")
        stamp=integer(value.get("timestamp_us"),minimum=1,maximum=now*1000000+30000000)
        observe(db,value.get("ref"),value.get("payment_hash"),"journal",f"{stamp:020}:{value['claimed_status']}")
    durable={}
    evidence={}
    for ref,h,source,witness in db.execute("SELECT * FROM payout_references ORDER BY ref,hash,source"):
        durable.setdefault(ref,set()).add(h)
        evidence.setdefault(ref,[]).append((h,source,witness))
    db.commit()  # References survive a crash before subsequent LND verification.
    verified_evidence=dict(db.execute("SELECT * FROM verified_evidence"))
    work_evidence=dict(db.execute("SELECT * FROM work_evidence"))
    work = {ref: (attempted, retry_at, failures)
            for ref, attempted, retry_at, failures in db.execute("SELECT * FROM work_v2")}
    decoded = {(ref, fp): h for ref, fp, h in db.execute("SELECT * FROM decoded_claims")}
    claims = Counter()
    owned = {}
    for order in orders:
        ref = order["ref"]
        fp = fingerprint(order)
        old = cache.get(ref)
        hashes = set(declared_hashes(order))
        if old:
            hashes.update(old[1])
        hashes.update(durable.get(ref,()))
        if (ref, fp) in decoded:
            h = decoded[ref, fp]
            if not h or payment_hash(h) != h:
                raise Unverified("Corrupt decoded claim")
            hashes.add(h)
        owned.setdefault(ref, set()).update(hashes)
        claims.update(hashes)
    for ref, (_, hashes, _) in cache.items():
        if ref not in refs:
            claims.update(hashes)
    for ref, hashes in durable.items():
        if ref not in refs:
            for h in hashes:
                if ref not in cache or h not in cache[ref][1]:
                    claims[h] += 1
    for ref, h in {(ref, h) for (ref, _), h in decoded.items() if ref not in refs}:
        # A verified cache row already reserves its own hash.
        if (ref not in cache or h not in cache[ref][1]) and h not in durable.get(ref,()):
            claims[h] += 1

    counts = Counter()
    results = {}
    sequence = max((row[0] for row in work.values()), default=0)
    for order in sorted(orders, key=lambda o: work.get(o["ref"], (0, 0, 0))[0]):
        ref = order["ref"]
        if not order.get("completed",True):
            continue
        old = cache.get(ref)
        fp = fingerprint(order)
        signature=json.dumps(evidence.get(ref,[]),sort_keys=True)
        generation=hashlib.sha256((fp+signature).encode()).hexdigest()
        candidates=sorted(durable.get(ref,()))
        hashes = owned[ref]
        payout = payment_hash(order.get("payout"))
        cached = old and old[0] == fp and (
            verified_evidence.get(ref)==signature
            or (ref not in verified_evidence and candidates==[old[1][1]]))
        if refs[ref] != 1 or (
            (payout or cached or candidates or (ref, fp) in decoded)
            and any(claims[h] != 1 for h in hashes)
        ):
            counts["duplicate"] += 1
            continue
        try:
            amounts = expected_trade(order,durable=bool(candidates))
        except Unverified:
            counts["unverifiable_or_pending"] += 1
            continue
        if cached:
            incoming, outgoing, developer = amounts
            if (old[2]["gross_msat"] != incoming - outgoing
                    or old[2]["developer_msat"] != developer
                    or len(old[1]) != 2 + bool(developer)
                    or old[1][0] != payment_hash(order["escrow"])
                    or (payout and old[1][1] != payout)
                    or (developer and old[1][2] != payment_hash(order["developer"]))):
                raise Unverified("Verification cache disagrees with source")
            results[ref] = old[2]
            continue
        _, retry_at, failures = work.get(ref, (0, 0, 0))
        if work_evidence.get(ref) not in (None,generation):
            retry_at=failures=0
        needed=2 + bool(amounts[2]) + (max(0,len(candidates)-1) if candidates else int(not payout))
        if retry_at > now or rpc.remaining < needed:
            counts["deferred"] += 1
            continue
        sequence += 1
        try:
            if not candidates and not payout:
                payout, decoded_amount = decode_payout(rpc, order)
                if payout not in hashes:
                    claims[payout] += 1
                    hashes.add(payout)
                db.execute("INSERT OR REPLACE INTO decoded_claims VALUES (?, ?, ?)",
                           (ref, fp, payout))
                observe(db,ref,payout,"bolt11")
                signature=json.dumps(db.execute("SELECT hash,source,witness FROM payout_references WHERE ref=? ORDER BY hash,source",(ref,)).fetchall(),sort_keys=True)
                generation=hashlib.sha256((fp+signature).encode()).hexdigest()
                db.commit()
                if integer(decoded_amount) not in (0, amounts[1]):
                    raise Unverified("Invoice mismatch")
            memo={}
            if candidates:
                if len(candidates)==1:
                    payout=candidates[0]
                else:
                    successes=[]
                    for h in candidates:
                        result=rpc("trackpayment","--json",h)
                        if payment_hash(result.get("payment_hash"))!=h:
                            raise Unverified("Candidate identity mismatch")
                        memo[h]=result
                        if result.get("status")=="SUCCEEDED":
                            if integer(result.get("value_msat"))!=amounts[1]:
                                raise Unverified("Candidate amount mismatch")
                            successes.append(h)
                        elif result.get("status")!="FAILED":
                            raise Unverified("Candidate is not terminal")
                    if len(successes)!=1:
                        raise Unverified("Ambiguous or unsuccessful candidates")
                    payout=successes[0]
            legs = [payment_hash(order["escrow"]), payout]
            if amounts[2]:
                legs.append(payment_hash(order["developer"]))
            if len(set(legs)) != len(legs) or any(claims[h] != 1 for h in legs):
                counts["duplicate"] += 1
                db.commit()
                continue
            verified_hashes, result = reconcile_with_evidence(
                rpc, order, amounts, payout, now, memo)
        except Unverified:
            failures = min(failures + 1, 10)
            retry_at = now + min(1800, 15 * 2 ** failures)
            counts["unverified"] += 1
        else:
            retry_at = failures = 0
            db.execute("INSERT OR REPLACE INTO verified_v2 VALUES (?, ?, ?, ?)",
                       (ref, fp, json.dumps(verified_hashes), json.dumps(result)))
            db.execute("INSERT OR REPLACE INTO verified_evidence VALUES(?,?)",(ref,signature))
            results[ref] = result
        db.execute("INSERT OR REPLACE INTO work_evidence VALUES(?,?)",(ref,generation))
        db.execute("INSERT OR REPLACE INTO work_v2 VALUES (?, ?, ?, ?)",
                   (ref, sequence, retry_at, failures))
        db.commit()
    for ref in list(results):
        if any(claims[h] > 1 for h in owned[ref]):
            del results[ref]
            counts["duplicate"] += 1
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


def reconcile_with_evidence(rpc, order, amounts, payout, now, memo):
    captured = {}

    def verified_rpc(operation, *args):
        if operation == "trackpayment" and args[-1] in memo:
            return memo[args[-1]]
        response = rpc(operation, *args)
        if operation == "trackpayment":
            memo[args[-1]] = response
        elif operation == "lookupinvoice":
            captured["invoice"] = response
        return response

    hashes, result = reconcile(verified_rpc, order, amounts, payout, now)
    result["lightning"] = lightning_evidence(captured["invoice"], list(memo.values()))
    result.update(incoming_msat=amounts[0], outgoing_msat=amounts[1]+amounts[2])
    return hashes, result


def enrich_cached(db, orders, results, rpc, now, limit):
    """Recheck only verified successful legs. Never invalidate or rewrite a balance."""
    if not limit:
        return
    db.execute("CREATE TABLE IF NOT EXISTS channel_rechecks(ref TEXT PRIMARY KEY, tried INTEGER)")
    tried = dict(db.execute("SELECT ref,tried FROM channel_rechecks"))
    for order in sorted(orders, key=lambda o: tried.get(o["ref"], 0)):
        ref = order["ref"]
        old = results.get(ref)
        if (old is None or "lightning" in old or
                (ref in tried and now-tried[ref] < 86400)):
            continue
        cached = db.execute("SELECT fingerprint, hashes, payload FROM verified_v2 WHERE ref=?",
                            (ref,)).fetchone()
        if not cached or cached[0] != fingerprint(order) or json.loads(cached[2]) != old:
            continue
        hashes = json.loads(cached[1])
        if len(hashes) > rpc.remaining or not limit:
            break
        limit -= 1
        db.execute("INSERT OR REPLACE INTO channel_rechecks VALUES(?,?)", (ref, now))
        try:
            amounts = expected_trade(order, durable=True)
            legs, new = reconcile_with_evidence(rpc, order, amounts, hashes[1], now, {})
        except Unverified:
            continue
        if legs != hashes or any(new[k] != old[k] for k in (*TOTALS, "settled_at")):
            continue
        enriched = {**old, **new}
        updated = db.execute(
            "UPDATE verified_v2 SET payload=? WHERE ref=? AND fingerprint=? AND hashes=? AND payload=?",
            (json.dumps(enriched), ref, *cached))
        if updated.rowcount == 1:
            results[ref] = enriched
    db.commit()


def dispute_holds(orders, rpc, now):
    """Use only spare budget. An accepted HTLC has no verified wall-clock deadline."""
    holds = {}
    refs = Counter(o["ref"] for o in orders)
    hashes = Counter(payment_hash(o.get("escrow")) for o in orders)
    for order in orders:
        if not rpc.remaining:
            break
        ref = order["ref"]
        escrow = payment_hash(order.get("escrow"))
        if (not order.get("disputed") or order.get("completed", True) or
                not escrow or hashes[escrow] != 1 or refs[ref] != 1):
            continue
        try:
            invoice = rpc("lookupinvoice", escrow)
            state = invoice["state"]
            if (invoice_hash(invoice["r_hash"]) != escrow or
                    state not in ("OPEN", "ACCEPTED", "SETTLED", "CANCELED")):
                continue
            item = {"state": state}
            if state == "OPEN":
                created = integer(invoice["creation_date"], 1, now)
                item["expires_at"] = created + integer(invoice["expiry"], 1, 2**32)
            holds[ref] = item
        except (Unverified, KeyError, TypeError):
            continue
    return holds



def channel_aliases(rpc):
    """Refresh local aliases without affecting financial reconciliation."""
    path = STATE / "channel_aliases.json"
    aliases = {}

    def valid(key, alias):
        return (
            re.fullmatch(r"[1-9][0-9]{0,19}", str(key))
            and int(key) < 2**64
            and isinstance(alias, str)
            and 0 < len(alias.strip()) <= 128
            and all(c.isprintable() for c in alias)
        )

    try:
        cached = json.loads(path.read_text())
        if isinstance(cached, dict):
            aliases.update({
                k: v for k, v in cached.items() if valid(k, v)
            })
    except (OSError, ValueError, TypeError):
        pass

    try:
        result = subprocess.run(
            [*rpc.command, "listchannels"],
            capture_output=True, text=True,
            timeout=3, check=True,
        )
        for channel in json.loads(result.stdout)["channels"]:
            alias = channel.get("peer_alias")
            for key in ("scid", "chan_id",
                        "zero_conf_confirmed_scid"):
                value = channel.get(key)
                if valid(value, alias):
                    aliases[str(value)] = alias.strip()

        atomic_json(path, aliases, 0o600)
    except (OSError, ValueError, TypeError, KeyError,
            AttributeError, subprocess.SubprocessError):
        pass

    return aliases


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
            references,observations=load_reference_sources(INPUT.parent)
            rpc = Lightning(budget, timeout)
            results, counts = collect(db, feed["orders"], rpc, int(now.timestamp()),journal_refs=references,observations=observations)
            holds = dispute_holds(feed["orders"], rpc, int(time.time()))
            enrich_cached(db, feed["orders"], results, rpc, int(time.time()),
                          integer(os.getenv("ACCOUNTING_CHANNEL_RECHECK", "0"), 0, 10))
        rate = exchange_rate(STATE / "rate.json", time.time()) if os.getenv("ACCOUNTING_EUR_ENABLED", "1") == "1" else None
        atomic_json(OUTPUT, {
            "schema": 2, "generated_at": datetime.now(timezone.utc).isoformat(),
            "completed": sum(1 for o in feed["orders"] if o.get("completed",True)), "reconciled": len(results),
            "unresolved": counts, "rate": rate, "period_basis": "escrow_settlement",
            "timezone": tz.key,
            "periods": summarize(results, now.astimezone(tz), rate_price(rate, time.time())),
            "trades": results, "holds": holds,
            "channel_aliases": channel_aliases(rpc),
        })


if __name__ == "__main__":
    try:
        main()
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        raise SystemExit("Accounting collection failed; check feed, state and configuration") from None
