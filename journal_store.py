"""Transactional journal cursor and event storage."""

import json
import sqlite3

from journal_adapter import parse_json_line
import accounting_ledger


def connect(path):
    db = sqlite3.connect(path, timeout=10)

    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")

    db.executescript("""
        CREATE TABLE IF NOT EXISTS journal_checkpoint (
            id INTEGER PRIMARY KEY CHECK(id = 1),
            cursor TEXT NOT NULL,
            timestamp_us INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS journal_events (
            event_id TEXT PRIMARY KEY,
            ref TEXT,
            event_type TEXT NOT NULL,
            timestamp_us INTEGER NOT NULL,
            payload TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_journal_ref
            ON journal_events(ref, timestamp_us);

        CREATE INDEX IF NOT EXISTS idx_journal_type
            ON journal_events(event_type, timestamp_us);
    """)

    accounting_ledger.initialize(db)
    db.commit()
    return db


def checkpoint(db):
    row = db.execute("""
        SELECT cursor, timestamp_us
        FROM journal_checkpoint
        WHERE id = 1
    """).fetchone()

    if row is None:
        return None

    return {
        "cursor": row[0],
        "timestamp_us": row[1],
    }


def ingest(db, lines, key):
    counts = {
        "scanned": 0,
        "recognized": 0,
        "inserted": 0,
        "duplicates": 0,
        "invalid": 0,
    }

    db.execute("BEGIN IMMEDIATE")

    try:
        last = checkpoint(db)

        for line in lines:
            counts["scanned"] += 1
            record = parse_json_line(line, key)

            if record is None:
                counts["invalid"] += 1
                raise ValueError("Invalid journal record")

            accounting_ledger.ingest_line(db,line,key)
            event = record["event"]

            if event:
                counts["recognized"] += 1

                result = db.execute("""
                    INSERT INTO journal_events (
                        event_id, ref, event_type,
                        timestamp_us, payload
                    )
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(event_id) DO NOTHING
                """, (
                    event["event_id"],
                    event.get("ref"),
                    event["event"],
                    record["timestamp_us"],
                    json.dumps(event, sort_keys=True),
                ))

                if result.rowcount:
                    counts["inserted"] += 1
                else:
                    counts["duplicates"] += 1

            last = {
                "cursor": record["cursor"],
                "timestamp_us": record["timestamp_us"],
            }

        if last:
            db.execute("""
                INSERT INTO journal_checkpoint (
                    id, cursor, timestamp_us
                )
                VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    cursor = excluded.cursor,
                    timestamp_us = excluded.timestamp_us
            """, (
                last["cursor"],
                last["timestamp_us"],
            ))

        db.commit()

    except BaseException:
        db.rollback()
        raise

    return counts
