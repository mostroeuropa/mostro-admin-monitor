#!/usr/bin/python3

import os
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from events import detect_events
from accounting_events import (
    initialize_accounting_events,
    ingest_accounting_events,
)
from journal_notifications import (
    initialize_journal_notifications,
    ingest_journal_notifications,
)
from trade_history import initialize, ingest_history

BASE = Path("/var/lib/mostro-admin-monitor")
DB = BASE / "admin_events.db"


def connect(path=DB):
    os.umask(0o077)

    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row

    db.executescript("""
        CREATE TABLE IF NOT EXISTS snapshot (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            payload TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            delivered_at TEXT
        );
    """)

    initialize(db)
    initialize_accounting_events(db)
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS accounting_notification_once
        ON notifications(json_extract(payload,'$.ref'))
        WHERE json_extract(payload,'$.event')='accounting_reconciled'""")
    initialize_journal_notifications(db)
    db.commit()
    return db


def ingest(db, current):

    if current.get("schema_version") != 3:
        raise ValueError("Invalid snapshot schema")

    db.execute("BEGIN IMMEDIATE")

    try:
        row = db.execute(
            "SELECT payload FROM snapshot WHERE id=1"
        ).fetchone()

        previous = json.loads(row["payload"]) if row else None

        observed = datetime.fromisoformat(current["generated_at"])
        if observed.utcoffset() is None:
            raise ValueError("Missing snapshot timezone")
        if previous and observed < datetime.fromisoformat(previous["generated_at"]):
            raise ValueError("Outdated snapshot")

        events = detect_events(previous, current)
        events.extend(
            ingest_history(db, current, previous)
        )
        new_completions = []
        for event in events:
            if event.get("event") == "trade_completed":
                event["success_observed_at"] = current["generated_at"]
                new_completions.append(event["ref"])

        events.extend(
            ingest_journal_notifications(db, current, previous)
        )

        events.extend(ingest_accounting_events(db, current, new_completions=new_completions))

        for event in events:
            db.execute("""
                INSERT INTO notifications (
                    payload, created_at
                ) VALUES (?, ?)
            """, (
                json.dumps(event),
                current["generated_at"],
            ))

        db.execute("""
            INSERT INTO snapshot (id, payload)
            VALUES (1, ?)
            ON CONFLICT(id) DO UPDATE
            SET payload=excluded.payload
        """, (json.dumps(current),))

        db.commit()

        return len(events)

    except Exception:
        db.rollback()
        raise


def pending(db, limit=20):
    return db.execute("""
        SELECT id, payload, created_at
        FROM notifications
        WHERE delivered_at IS NULL
          AND NOT EXISTS (SELECT 1 FROM accounting_deliveries d WHERE d.notification_id=notifications.id)
        ORDER BY id
        LIMIT ?
    """, (limit,)).fetchall()


def mark_delivered(db, notification_id):
    with db:
        db.execute("""
            UPDATE notifications
            SET delivered_at = datetime('now')
            WHERE id = ?
        """, (notification_id,))
