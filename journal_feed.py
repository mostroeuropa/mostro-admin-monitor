"""Atomic sanitized journal event feed."""

import json
import os
import tempfile
import time

from pathlib import Path


def publish(db, target, now=None):
    target = Path(target)
    now = time.time() if now is None else now
    cutoff = int((now - 86400) * 1000000)

    rows = db.execute("""
        SELECT payload
        FROM journal_events
        WHERE timestamp_us >= ?
        ORDER BY timestamp_us, event_id
    """, (cutoff,)).fetchall()

    data = {
        "schema_version": 1,
        "generated_at": int(now),
        "events": [json.loads(row[0]) for row in rows],
    }

    fd, filename = tempfile.mkstemp(
        prefix=".journal-feed-",
        dir=target.parent,
    )

    tmp = Path(filename)

    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
            f.flush()
            os.fchmod(f.fileno(), 0o640)
            os.fsync(f.fileno())

        tmp.replace(target)

    finally:
        tmp.unlink(missing_ok=True)

    return len(data["events"])


def load(target, now=None):
    now = time.time() if now is None else now

    try:
        with Path(target).open() as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []

    if not isinstance(data, dict):
        return []

    if data.get("schema_version") != 1:
        return []

    generated = data.get("generated_at")

    if type(generated) is not int:
        return []

    if not -30 <= now - generated <= 180:
        return []

    events = data.get("events")

    return events if isinstance(events, list) else []
