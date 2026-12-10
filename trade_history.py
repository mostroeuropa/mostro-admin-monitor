"""Persistent trade history and payout alert deduplication."""

import json
from datetime import datetime

from payout_alerts import payout_alerts


def initialize(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS trade_history (
            ref TEXT PRIMARY KEY,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            status TEXT,
            payload TEXT NOT NULL
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS payout_alert_history (
            ref TEXT NOT NULL,
            threshold INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (ref, threshold)
        )
    """)

    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_trade_history_status
        ON trade_history(status)
    """)


def ingest_history(db, current, previous):
    timestamp = current["generated_at"]
    observed = datetime.fromisoformat(timestamp)

    if observed.tzinfo is None:
        raise ValueError("Missing snapshot timezone")

    now = int(observed.timestamp())
    events = []

    for ref, details in current.get(
        "trade_details", {}
    ).items():

        db.execute("""
            INSERT INTO trade_history (
                ref, first_seen, last_seen,
                status, payload
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(ref) DO UPDATE SET
                last_seen = excluded.last_seen,
                status = excluded.status,
                payload = excluded.payload
        """, (
            ref,
            timestamp,
            timestamp,
            details.get("status"),
            json.dumps(details),
        ))

        if not previous:
            continue

        sent = [
            row[0]
            for row in db.execute("""
                SELECT threshold
                FROM payout_alert_history
                WHERE ref = ?
            """, (ref,))
        ]

        for alert in payout_alerts(details, now, sent):
            threshold = alert["threshold"]

            # A higher threshold supersedes lower ones.
            for level in (900, 1800):
                if level <= threshold:
                    db.execute("""
                        INSERT OR IGNORE INTO
                        payout_alert_history (
                            ref, threshold, created_at
                        ) VALUES (?, ?, ?)
                    """, (ref, level, timestamp))

            alert.update({
                "ref": ref,
                "kind": details.get("kind"),
                "fiat_code": details.get("fiat_code"),
                "fiat_amount": details.get("fiat_amount"),
                "amount": details.get("amount"),
            })

            events.append(alert)

    return events
