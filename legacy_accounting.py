"""Offline legacy accounting migration and bounded, isolated verification.

The old ledger remains evidence of historical accounting, not v2 verification.
No RPC is executed by prepare/check. Only an explicit verify command may use
the existing read-only Lightning transport. Never use a production state path.
"""

import argparse
from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import time

import accounting as a

LEGACY_FIELDS = ("ref", "escrow", "invoice", "payout", "developer", "dev_fee", "dev_paid")
COMPARE_FIELDS = (*a.TOTALS, "settled_at")
OLD_SOURCES = {"journal", "marker_observation", "feed_marker", "previous_verified", "bolt11"}
VERSION = 1


class MigrationError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise MigrationError(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def legacy_fingerprint(order):
    return digest({key: order.get(key) for key in LEGACY_FIELDS})


def valid_ref(ref):
    return isinstance(ref, str) and re.fullmatch(r"[A-F0-9]{24}", ref) is not None


def read_db(path):
    return sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True, timeout=5)


def normalize(feed):
    require(feed["schema"] == 1 and isinstance(feed["orders"], list), "Expected legacy schema 1")
    stamp = datetime.fromisoformat(feed["generated_at"])
    require(stamp.utcoffset() is not None, "Feed timestamp needs an offset")
    require(0 < stamp.timestamp() <= time.time() + 30, "Invalid snapshot timestamp")
    orders = {}
    for old in feed["orders"]:
        ref = old["ref"]
        require(valid_ref(ref) and ref not in orders, "Invalid or duplicate order reference")
        require(type(old["completed"]) is bool, "Invalid completed flag")
        for field in ("escrow", "payout", "developer"):
            require(old[field] is None or a.payment_hash(old[field]), "Invalid recorded hash")
        require(old["invoice"] is None or isinstance(old["invoice"], str), "Invalid invoice field")
        incoming, outgoing = (old[k] for k in ("expected_escrow_msat", "expected_payout_msat"))
        require(type(incoming) is int and type(outgoing) is int
                and 0 <= outgoing <= incoming <= a.AMOUNT_MAX
                and (incoming + outgoing) % 2000 == 0
                and (incoming - outgoing) % 2000 == 0, "Invalid legacy expected amounts")
        amount, fee = (incoming + outgoing) // 2000, (incoming - outgoing) // 2000
        require(type(old["dev_fee"]) is int and 0 <= old["dev_fee"] <= 2 * fee
                and type(old["dev_paid"]) is int and old["dev_paid"] in (0, 1),
                "Invalid developer fee fields")
        invoice = old["invoice"]
        if isinstance(invoice, str):
            invoice = invoice.strip()
            if invoice.lower().startswith("lightning:"):
                invoice = invoice[10:]
            if not invoice.lower().startswith("lnbc"):
                invoice = None
        orders[ref] = {**{field: old[field] for field in LEGACY_FIELDS},
                       "invoice": invoice, "amount": amount, "fee": fee,
                       "completed": old["completed"]}
    return {"schema": 2, "generated_at": feed["generated_at"], "orders": list(orders.values())}


def historical_rows(db):
    return db.execute("SELECT ref,fingerprint,payout_hash,payload FROM reconciled ORDER BY ref").fetchall()


def seeds_and_baseline(db, feed, normalized):
    """Validate old cached evidence before introducing any new observations."""
    original = {o["ref"]: o for o in feed["orders"]}
    orders = {o["ref"]: o for o in normalized["orders"]}
    snapshot = int(datetime.fromisoformat(feed["generated_at"]).timestamp()) + 30
    candidates = defaultdict(set)
    owners = defaultdict(set)
    seeds = set()

    def add(ref, value, source):
        h = a.payment_hash(value)
        require(valid_ref(ref) and h is not None, "Invalid legacy candidate")
        candidates[ref].add(h)
        owners[h].add((ref, "payout"))
        seeds.add((ref, h, "legacy_" + source))

    for ref, value, source in db.execute("SELECT ref,payment_hash,source FROM payout_candidates"):
        require(source in OLD_SOURCES, "Unknown legacy candidate source")
        add(ref, value, source)
    rows = historical_rows(db)
    sets = dict(db.execute("SELECT ref,candidates FROM verified_candidate_sets"))
    for ref, _, payout, _ in rows:
        add(ref, payout, "previous_verified")
    for ref, order in orders.items():
        if order["payout"]:
            add(ref, order["payout"], "feed_marker")
        for role in ("escrow", "developer"):
            h = a.payment_hash(order[role])
            if h:
                owners[h].add((ref, role))

    baseline = {}
    for ref, fp, payout, raw in rows:
        require(ref in orders and orders[ref]["completed"], "Legacy cache order absent or not completed")
        require(fp == legacy_fingerprint(original[ref]), "Legacy fingerprint does not match snapshot")
        payout = a.payment_hash(payout)
        cs = sorted(candidates[ref])
        require(payout in cs, "Legacy payout not associated")
        if ref in sets:
            require(json.loads(sets[ref]) == cs, "Legacy cached candidate set has changed")
        else:
            require(cs == [payout], "Legacy cache lacks an unambiguous candidate set")
        order = orders[ref]
        escrow = a.payment_hash(order["escrow"])
        developer = a.payment_hash(order["developer"])
        require(escrow and developer and all(len(owners[h]) == 1 for h in [*cs, escrow, developer]),
                "Legacy payment ownership is ambiguous")
        incoming, outgoing, dev = a.expected_trade(order, durable=True)
        data = json.loads(raw)
        require(isinstance(data, dict) and all(type(data.get(k)) is int for k in COMPARE_FIELDS),
                "Invalid historical accounting payload")
        require(data["gross_msat"] == incoming - outgoing
                and data["developer_msat"] == dev and data["routing_msat"] >= 0
                and data["net_msat"] == data["gross_msat"] - dev - data["routing_msat"]
                and 0 < data["settled_at"] <= snapshot,
                "Historical accounting identity or timestamp mismatch")
        baseline[ref] = data

    # Only reuse decoded invoice references tied to the exact historical
    # invoice. Never treat an invoice digest from another order as proof.
    for ref, inv_digest, h in db.execute("SELECT ref,digest,payment_hash FROM decoded_invoices"):
        require(valid_ref(ref) and a.payment_hash(inv_digest) and a.payment_hash(h),
                "Invalid legacy decoded invoice record")
        invoice = original.get(ref, {}).get("invoice")
        if (isinstance(invoice, str) and invoice.lower().startswith("lnbc")
                and hashlib.sha256(invoice.encode()).hexdigest() == inv_digest):
            add(ref, h, "bolt11")
    require(bool(baseline), "No historical reconciliations to migrate")
    return seeds, baseline


def extra_seeds(directory):
    """Legacy journal records did not necessarily include v2 claim witnesses."""
    journal = directory / "journal-refs.json"
    if journal.exists():
        data = json.loads(journal.read_text())
        require(data["schema"] == 1 and isinstance(data["references"], list), "Invalid journal snapshot")
        for row in data["references"]:
            yield row["ref"], row["payment_hash"], "legacy_journal"
    observations = directory / "payout-observations.db"
    if observations.exists():
        with closing(read_db(observations)) as db:
            for ref, h in db.execute("SELECT ref,payment_hash FROM observed_payouts"):
                yield ref, h, "legacy_marker_observation"


def totals(rows):
    return {key: sum(row[key] for row in rows.values()) for key in a.TOTALS}


def prepare(source_db, feed_path, target):
    """Create one new private staging directory; leave both sources untouched."""
    feed = json.loads(feed_path.read_text())
    normalized = normalize(feed)
    target.mkdir(mode=0o700)  # Refuse even an existing empty target.
    try:
        with closing(read_db(source_db)) as source, closing(sqlite3.connect(target / "accounting.db")) as db:
            source.backup(db)
            require(db.execute("PRAGMA quick_check").fetchone() == ("ok",), "Invalid source database")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            require(not tables.intersection({"verified_v2", "payout_references", "verified_evidence",
                                             "work_v2", "decoded_claims", "work_evidence"}),
                    "Source already contains v2 accounting state")
            seeds, baseline = seeds_and_baseline(db, feed, normalized)
            a.initialize(db)
            for ref, h, kind in sorted(seeds):
                a.observe(db, ref, h, kind)
            for ref, h, kind in extra_seeds(feed_path.parent):
                a.observe(db, ref, h, kind)
            db.commit()
            manifest = {"schema": VERSION, "feed_digest": digest(normalized),
                        "legacy_digest": digest(historical_rows(db)),
                        "baseline_count": len(baseline), "baseline_totals": totals(baseline)}
            candidates = db.execute("SELECT count(*) FROM payout_references").fetchone()[0]
        os.chmod(target / "accounting.db", 0o600)
        a.atomic_json(target / "orders.json", normalized, 0o600)
        a.atomic_json(target / "migration.json", manifest, 0o600)
        return {"orders": len(normalized["orders"]),
                "completed": sum(o["completed"] for o in normalized["orders"]),
                "legacy_trades": len(baseline), "legacy_totals_msat": totals(baseline),
                "candidate_references": candidates, "v2_verified": 0, "rpc_calls": 0,
                "status": "prepared"}
    except BaseException:
        shutil.rmtree(target)
        raise


class Offline:
    remaining = 0

    def __call__(self, *args):
        raise AssertionError("Offline migration attempted an RPC")


@contextmanager
def stage_lock(target):
    require(target.is_dir() and not target.is_symlink()
            and not (target.stat().st_mode & 0o077), "Expected a private staging directory")
    require((target / "migration.json").is_file(), "Missing migration manifest")
    with (target / "migration.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise MigrationError("Migration verification already running") from None
        yield


def inspect(db, target):
    manifest = json.loads((target / "migration.json").read_text())
    feed = json.loads((target / "orders.json").read_text())
    rows = historical_rows(db)
    require(manifest["schema"] == VERSION and manifest["feed_digest"] == digest(feed)
            and manifest["legacy_digest"] == digest(rows), "Staging snapshot changed")
    baseline = {ref: json.loads(raw) for ref, _, _, raw in rows}
    orders = {order["ref"]: order for order in feed["orders"]}
    expected_hashes = {ref: [a.payment_hash(orders[ref]["escrow"]), a.payment_hash(payout),
                              a.payment_hash(orders[ref]["developer"])]
                       for ref, _, payout, _ in rows}
    require(len(baseline) == manifest["baseline_count"]
            and totals(baseline) == manifest["baseline_totals"], "Legacy baseline changed")
    return feed, baseline, expected_hashes


def comparison(baseline, results, expected_hashes, verified_hashes):
    matched = {}
    mismatch = 0
    pending = 0
    for ref, old in baseline.items():
        new = results.get(ref)
        if new is None:
            pending += 1
        elif (any(new.get(k) != old[k] for k in COMPARE_FIELDS)
                or verified_hashes.get(ref) != expected_hashes[ref]):
            mismatch += 1
        else:
            matched[ref] = new
    return {"legacy_trades": len(baseline), "matched": len(matched), "pending": pending,
            "mismatched": mismatch, "legacy_totals_msat": totals(baseline),
            "matched_totals_msat": totals(matched), "v2_verified": len(results),
            "additional_verified": len(set(results) - set(baseline)),
            "ready": not pending and not mismatch}


def verified_legs(db):
    return {ref: json.loads(raw) for ref, raw in db.execute("SELECT ref,hashes FROM verified_v2")}


def evaluate(target, rpc=None, *, now=None):
    """Use a temporary DB for check; only explicit verification persists v2."""
    now = int(time.time()) if now is None else now
    offline = rpc is None
    rpc = Offline() if offline else rpc
    initial_budget = rpc.remaining
    with stage_lock(target), closing(read_db(target / "accounting.db") if offline
                                    else sqlite3.connect(target / "accounting.db")) as disk:
        feed, baseline, expected_hashes = inspect(disk, target)
        if offline:
            with closing(sqlite3.connect(":memory:")) as db:
                disk.backup(db)
                results, counts = a.collect(db, feed["orders"], rpc, now)
                hashes = verified_legs(db)
        else:
            results, counts = a.collect(disk, feed["orders"], rpc, now)
            hashes = verified_legs(disk)
    report = comparison(baseline, results, expected_hashes, hashes)
    report.update(rpc_calls=initial_budget - rpc.remaining, unresolved=counts)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare", help="Copy and validate legacy data without RPC")
    p.add_argument("--source-db", type=Path, required=True)
    p.add_argument("--feed", type=Path, required=True)
    p.add_argument("--target", type=Path, required=True)
    for command in ("check", "verify"):
        p = sub.add_parser(command, help="Compare staged v2 data against the legacy baseline")
        p.add_argument("--target", type=Path, required=True)
        if command == "verify":
            p.add_argument("--rpc-budget", type=int, default=12, choices=range(4, 41))
            p.add_argument("--rpc-timeout", type=int, default=5, choices=range(1, 61))
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.command == "prepare":
            report = prepare(args.source_db, args.feed, args.target)
        elif args.command == "check":
            report = evaluate(args.target)
        else:
            report = evaluate(args.target, a.Lightning(args.rpc_budget, args.rpc_timeout))
        print(json.dumps(report, indent=2, sort_keys=True))
        # A partially verified migration is not ready for promotion.
        return 0 if args.command == "prepare" or report["ready"] else 2
    except MigrationError as error:
        print(f"Migration stopped: {error}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        print("Migration stopped; verify the snapshot, schema, and staging permissions.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
