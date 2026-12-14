"""Integrate sanitized journal events into the admin queue."""

import re
import lnd_incidents
from datetime import datetime

TITLES = {
    "payment_failure_reported": "⚠️ PAYOUT FAILURE REPORTED",
    "payout_in_flight": "⏳ PAYOUT STILL IN FLIGHT",
    "buyer_invoice_rejected": "⚠️ BUYER INVOICE REJECTED",
    "dev_fee_succeeded": "💰 DEVELOPER FEE PAID",
    "escrow_payment_timeout": "❌ ESCROW PAYMENT TIMEOUT",
    "lnd_unavailable": "🔴 LND UNAVAILABLE",
}

TITLES.update(lnd_incidents.TITLES)

# Escrow release is already handled by snapshot events.
# Dev fee verification is retained for audit only.

COOLDOWN = {
    "payment_failure_reported": 300,
    "payout_in_flight": 900,
    "buyer_invoice_rejected": 300,
    "dev_fee_succeeded": 0,
    "escrow_payment_timeout": 0,
    "lnd_unavailable": 900,
}


def initialize_journal_notifications(db):
    lnd_incidents.initialize(db)
    db.execute("""
        CREATE TABLE IF NOT EXISTS journal_seen (
            event_id TEXT PRIMARY KEY
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS journal_alert_state (
            scope TEXT PRIMARY KEY,
            last_alert INTEGER NOT NULL,
            occurrences INTEGER NOT NULL
        )
    """)


def ingest_journal_notifications(db, current, previous):
    records = current.get("journal_events", [])

    if not isinstance(records, list):
        raise ValueError("Invalid journal events")


    now = int(datetime.fromisoformat(
        current["generated_at"]
    ).timestamp())

    details = current.get("trade_details", {})
    output = []

    for item in records:
        if not isinstance(item, dict):
            continue

        event_id = item.get("event_id", "")
        name = item.get("event")
        ref = item.get("ref")

        if not isinstance(event_id, str):
            continue

        if not re.fullmatch(r"[a-f0-9]{64}", event_id):
            continue

        if name not in TITLES and name not in lnd_incidents.INPUT_EVENTS:
            continue

        if name not in lnd_incidents.INPUT_EVENTS:
            if not isinstance(ref, str):
                continue

            if not re.fullmatch(r"[A-F0-9]{24}", ref):
                continue

        try:
            dt = datetime.fromisoformat(item["timestamp"])
            if dt.tzinfo is None:
                continue
            timestamp = int(dt.timestamp())
        except (ValueError, TypeError, KeyError):
            continue

        if timestamp > now + 30:
            continue

        inserted = db.execute("""
            INSERT INTO journal_seen(event_id)
            VALUES (?)
            ON CONFLICT(event_id) DO NOTHING
        """, (event_id,))

        if not inserted.rowcount:
            continue

        # Do not notify historical events.
        if previous is None or now - timestamp > 300:
            continue

        if name in lnd_incidents.INPUT_EVENTS:
            output.extend(
                lnd_incidents.advance(db, item, timestamp)
            )
            continue

        if name in lnd_incidents.TITLES:
            continue

        scope = f"{ref or 'node'}:{name}"

        row = db.execute("""
            SELECT last_alert, occurrences
            FROM journal_alert_state
            WHERE scope = ?
        """, (scope,)).fetchone()

        last = row[0] if row else 0
        count = (row[1] if row else 0) + 1

        notify = (
            row is None
            or timestamp >= last + COOLDOWN[name]
        )

        db.execute("""
            INSERT INTO journal_alert_state
                (scope, last_alert, occurrences)
            VALUES (?, ?, ?)
            ON CONFLICT(scope) DO UPDATE SET
                last_alert = excluded.last_alert,
                occurrences = excluded.occurrences
        """, (
            scope,
            timestamp if notify else last,
            count,
        ))

        if not notify:
            continue

        trade = details.get(ref, {})

        event = {
            "event": name,
            "ref": ref or "NODE",
            "source": "mostro_journal",
            "event_timestamp": dt.isoformat(),
            "occurrences": count,
        }

        if trade:
            event["details"] = trade

            for field in (
                "kind", "status", "amount",
                "fiat_amount", "fiat_code"
            ):
                event[field] = trade.get(field)

        for field in ("amount_sats", "timeout_seconds"):
            value = item.get(field)

            if type(value) is int and value >= 0:
                event[field] = value

        output.append(event)

    if previous is not None:
        output.extend(lnd_incidents.flush(db, now))

    return output


def journal_lines(event):
    if event.get("source") != "mostro_journal":
        return []

    lines = [
        "Source: Mostro journal",
        "Event time: " + event["event_timestamp"],
        "Observed occurrences: " + str(event["occurrences"]),
    ]

    if event.get("event") in lnd_incidents.TITLES:
        return [
            "Source: Mostro journal",
            "Event time: " + event["event_timestamp"],
        ] + lnd_incidents.render(event)

    if "timeout_seconds" in event:
        lines.append(
            f"No terminal state after "
            f"{event['timeout_seconds']} seconds"
        )
        lines.append("Payment may still settle")

    if "amount_sats" in event:
        lines.append(
            f"Developer fee: {event['amount_sats']:,} sats"
        )

    return lines
