import json
import os
import re
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from accounting import age_seconds, eur, rate_price

SOURCE = Path(
    os.getenv("ACCOUNTING_OUTPUT", "/var/lib/mostro-accounting-output/summary.json")
)

def initialize_accounting_events(db):
    db.execute("CREATE TABLE IF NOT EXISTS accounting_live (ref TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS accounting_suppressed(ref TEXT PRIMARY KEY,reason TEXT NOT NULL,created_at TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS accounting_deliveries(
        notification_id INTEGER PRIMARY KEY,ref TEXT NOT NULL UNIQUE,
        state TEXT NOT NULL,telegram_message_id INTEGER,claimed_at TEXT NOT NULL)""")
    db.execute("""
        CREATE TABLE IF NOT EXISTS accounting_seen (
            ref TEXT PRIMARY KEY
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS accounting_initialized (
            id INTEGER PRIMARY KEY CHECK(id=1)
        )
    """)

def ingest_accounting_events(db, current, path=SOURCE, *, new_completions=()):
    db.executemany("""
        INSERT OR IGNORE INTO accounting_live(ref)
        SELECT ? WHERE NOT EXISTS (SELECT 1 FROM accounting_initialized)
    """, [(ref,) for ref in new_completions])
    try:
        data = json.loads(path.read_text())

        if data["schema"] != 2:
            return []

        age = age_seconds(data["generated_at"], datetime.now(timezone.utc))
        if not -30 <= age <= 180:
            return []

        trades = data["trades"]

        if not isinstance(trades, dict):
            return []

        if len(trades) != data["reconciled"]:
            return []

        tracked = current.get("tracked_orders", {})

        validated = {}

        for ref, result in trades.items():
            if not re.fullmatch(r"[A-F0-9]{24}", ref):
                return []

            keys = (
                "gross_msat", "developer_msat",
                "routing_msat", "net_msat"
            )

            if any(type(result[k]) is not int for k in keys):
                return []

            if min(result["developer_msat"],
                   result["routing_msat"]) < 0:
                return []

            if result["net_msat"] != (
                result["gross_msat"]
                - result["developer_msat"]
                - result["routing_msat"]
            ):
                return []

            validated[ref] = {
                k: result[k] for k in keys
            }

    except (OSError, ValueError, KeyError, TypeError):
        return []

    initialized = db.execute("""
        SELECT 1 FROM accounting_initialized WHERE id=1
    """).fetchone()

    if not initialized:
        historical = set(validated)

        historical.update(
            ref for ref, order in tracked.items()
            if order.get("status") in {
                "success", "completed-by-admin"
            }
        )

        historical.difference_update(ref for (ref,) in db.execute("SELECT ref FROM accounting_live"))

        db.executemany("""
            INSERT OR IGNORE INTO accounting_seen(ref)
            VALUES (?)
        """, [(ref,) for ref in historical])

        db.execute("""
            INSERT INTO accounting_initialized VALUES (1)
        """)
        db.execute("DELETE FROM accounting_live")


    events = []
    rate = data.get("rate")
    price = rate_price(rate, time.time())

    for ref, result in validated.items():
        order = tracked.get(ref)

        if not order or order.get("status") not in {
            "success", "completed-by-admin"
        }:
            continue

        if db.execute("SELECT 1 FROM accounting_suppressed WHERE ref=?",(ref,)).fetchone():
            db.execute("INSERT OR IGNORE INTO accounting_seen VALUES(?)",(ref,))
            continue
        inserted = db.execute("""
            INSERT OR IGNORE INTO accounting_seen(ref)
            VALUES (?)
        """, (ref,)).rowcount

        if not inserted:
            continue

        event = {
            "event": "accounting_reconciled",
            "ref": ref,
            "kind": order.get("kind"),
            "fiat_amount": order.get("fiat_amount"),
            "fiat_code": order.get("fiat_code"),
            "amount": order.get("amount"),
            "accounting": result,
        }

        if price is not None:
            event["eur_current"] = eur(result["net_msat"], price)
            event["btc_eur"] = str(price)
            event["quoted_at"] = rate["timestamp"]

        events.append(event)

    return events

def render_accounting_event(event):
    result = event["accounting"]

    def sats(key):
        return f"{Decimal(result[key]) / 1000:,.3f} sats"

    lines = [
        "💰 VERIFIED TRADE ACCOUNTING",
        "",
        f"Gross fees: {sats('gross_msat')}",
        f"Developer fees: {sats('developer_msat')}",
        f"Routing costs: {sats('routing_msat')}",
        "",
        f"Net revenue: {sats('net_msat')}",
    ]

    rate = {"source": "Kraken", "timestamp": event.get("quoted_at"), "price": event.get("btc_eur")}
    if rate_price(rate, time.time()) is not None and event.get("eur_current") is not None:
        quoted = datetime.fromtimestamp(rate["timestamp"], timezone.utc).isoformat()
        lines.extend([
            f"Current value: EUR {event['eur_current']}",
            f"BTC/EUR: {event['btc_eur']}",
            f"Rate: Kraken | {quoted}",
        ])
    else:
        lines.append("EUR conversion unavailable")

    lines.extend([
        "",
        "Verified against Lightning payments",
        "Before infrastructure costs and taxes",
    ])

    return "\n".join(lines)
