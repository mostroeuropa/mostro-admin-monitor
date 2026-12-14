#!/usr/bin/python3

import json
import os
import hmac
import hashlib
from pathlib import Path
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo
from trade_statistics import summarize

from trade_details import (
    ORDER_FIELDS,
    BOND_FIELDS,
    build_trade_details,
)

DB = Path(os.getenv("MOSTRO_DB", "/opt/mostro/mostro.db")).resolve().as_uri() + "?mode=ro"
TZ = ZoneInfo(os.getenv("MOSTRO_MONITOR_TIMEZONE", "UTC"))

AVAILABLE = {
    "pending",
    "waiting-taker-bond",
}

BONDS = {
    "waiting-maker-bond",
    "waiting-taker-bond",
}

ACTIVE = {
    "waiting-buyer-invoice",
    "waiting-payment",
    "active",
    "in-progress",
    "fiat-sent",
    "settled-hold-invoice",
    "settled-by-admin",
    "dispute",
}

COMPLETED = {
    "success",
    "completed-by-admin",
}

CLOSED = {
    "canceled",
    "canceled-by-admin",
    "cooperatively-canceled",
    "expired",
}

KNOWN = AVAILABLE | BONDS | ACTIVE | COMPLETED | CLOSED

DISPUTE_ACTIVE = {
    "initiated",
    "in-progress",
}

DISPUTE_CLOSED = {
    "settled",
    "released",
    "seller-refunded",
    "cooperatively-canceled",
}

def reference(key, domain, raw_id):
    return hmac.new(
        key,
        domain + b":" + raw_id,
        hashlib.sha256
    ).hexdigest()[:24].upper()

def collect():
    now = datetime.now(TZ)
    key = Path(
        os.getenv("MOSTRO_REFERENCE_KEY", "/opt/mostro-admin-monitor/reference.key")
    ).read_bytes()

    if len(key) != 32:
        raise RuntimeError("Invalid reference key")

    db = sqlite3.connect(DB, uri=True, timeout=5)

    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")

        statuses = {
            row["status"]: row["total"]
            for row in db.execute("""
                SELECT status, COUNT(*) AS total
                FROM orders
                GROUP BY status
            """)
        }

        def count(group):
            return sum(statuses.get(s, 0) for s in group)

        placeholders = ",".join("?" for _ in ACTIVE)

        active = [
            dict(row)
            for row in db.execute(f"""
                SELECT kind, status, fiat_code,
                       fiat_amount, amount
                FROM orders
                WHERE status IN ({placeholders})
                ORDER BY taken_at, id
            """, tuple(sorted(ACTIVE)))
        ]

        disputes = {
            row["status"]: row["total"]
            for row in db.execute("""
                SELECT status, COUNT(*) AS total
                FROM disputes
                GROUP BY status
            """)
        }

        tracked_orders = {}

        for row in db.execute("""
            SELECT id, kind, status, fiat_code,
                   fiat_amount, amount, taken_at,
                   invoice_held_at, hold_settled_at
            FROM orders
        """):
            item = dict(row)
            raw_id = item.pop("id")
            ref = reference(key, b"order", raw_id)
            tracked_orders[ref] = item

        tracked_disputes = {}

        for row in db.execute("""
            SELECT id, order_id, status
            FROM disputes
        """):
            ref = reference(key, b"dispute", row["id"])
            tracked_disputes[ref] = {
                "order_ref": reference(
                    key, b"order", row["order_id"]
                ),
                "status": row["status"],
            }


        # Extended trade intelligence.
        bond_index = {}
        bond_columns = ", ".join(BOND_FIELDS)

        for row in db.execute(
            "SELECT order_id, child_order_id, "
            + bond_columns + " FROM bonds"
        ):
            bond = dict(row)
            order_id = bond.pop("order_id")
            child_id = bond.pop("child_order_id")

            for linked_id in {order_id, child_id}:
                if linked_id is not None:
                    bond_index.setdefault(
                        linked_id, []
                    ).append(bond)

        dispute_index = {}

        for row in db.execute("""
            SELECT id, order_id, status,
                   order_previous_status,
                   created_at, taken_at
            FROM disputes
        """):
            dispute = dict(row)
            order_id = dispute.pop("order_id")
            dispute["ref"] = reference(
                key, b"dispute", dispute.pop("id")
            )
            dispute_index.setdefault(
                order_id, []
            ).append(dispute)

        trade_details = {}
        order_columns = ", ".join(ORDER_FIELDS)

        for row in db.execute(
            "SELECT id, " + order_columns
            + " FROM orders"
        ):
            order = dict(row)
            raw_id = order.pop("id")

            ref = reference(
                key, b"order", raw_id
            )

            details = build_trade_details(
                order,
                bond_index.get(raw_id, []),
            )

            details["disputes"] = (
                dispute_index.get(raw_id, [])
            )

            trade_details[ref] = details

        return {
            "schema_version": 3,
            "tracked_orders": tracked_orders,
            "trade_details": trade_details,
            "trade_statistics": summarize(trade_details),
            "tracked_disputes": tracked_disputes,
            "generated_at": now.isoformat(),
            "available": count(AVAILABLE),
            "maker_bonds": statuses.get(
                "waiting-maker-bond", 0
            ),
            "taker_bonds": statuses.get(
                "waiting-taker-bond", 0
            ),
            "active_count": len(active),
            "active_trades": active,
            "completed_total": count(COMPLETED),
            "completed_by_admin": statuses.get(
                "completed-by-admin", 0
            ),
            "active_disputes": sum(
                disputes.get(s, 0)
                for s in DISPUTE_ACTIVE
            ),
            "closed_disputes": sum(
                disputes.get(s, 0)
                for s in DISPUTE_CLOSED
            ),
            "unknown_order_statuses": {
                s: n for s, n in statuses.items()
                if s not in KNOWN
            },
            "unknown_dispute_statuses": {
                s: n for s, n in disputes.items()
                if s not in (
                    DISPUTE_ACTIVE | DISPUTE_CLOSED
                )
            },
            "order_statuses": statuses,
            "dispute_statuses": disputes,
        }

    finally:
        db.close()

if __name__ == "__main__":
    print(json.dumps(collect(), indent=2))
