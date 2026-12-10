#!/usr/bin/python3

import sys
import os
import json
import fcntl
import time
import urllib.error

from datetime import datetime, timezone
from monitor import BASE, render, publish
from queue_store import connect, ingest, pending
from notifications import deliver_pending

sys.dont_write_bytecode = True

LOCK = BASE / "admin_runner.lock"


BACKOFF = BASE / "admin_backoff.json"


def register_backoff(exc):
    try:
        body = json.load(exc)
        delay = int(
            body.get("parameters", {}).get(
                "retry_after", 60
            )
        )
    except Exception:
        delay = 60

    delay = max(1, delay) + 2

    tmp = BACKOFF.with_suffix(".tmp")
    tmp.write_text(json.dumps({
        "until": time.time() + delay
    }))
    tmp.chmod(0o600)
    tmp.replace(BACKOFF)

    print("Telegram backoff:", delay, "seconds")


def backoff_active():
    if not BACKOFF.exists():
        return False

    state = json.loads(BACKOFF.read_text())

    if time.time() < state["until"]:
        return True

    BACKOFF.unlink()
    return False


def cleanup(db):
    with db:
        db.execute("""
            DELETE FROM notifications
            WHERE delivered_at IS NOT NULL
              AND delivered_at < datetime('now', '-7 days')
        """)


def main():

    os.umask(0o077)

    data = json.load(sys.stdin)

    if data.get("schema_version") != 3:
        raise RuntimeError("Invalid snapshot schema")

    generated = datetime.fromisoformat(
        data["generated_at"]
    )

    age = (
        datetime.now(timezone.utc) - generated
    ).total_seconds()

    if age > 120 or age < -30:
        raise RuntimeError("Invalid snapshot age")

    text = render(data)

    if "--send" not in sys.argv:
        print(text)
        print("\nDRY RUN: no messages sent")
        print("DRY RUN: no state modified")
        return 0

    with LOCK.open("a") as lock:

        try:
            fcntl.flock(
                lock,
                fcntl.LOCK_EX | fcntl.LOCK_NB
            )
        except BlockingIOError:
            print("Another execution is running")
            return 0

        db = connect()
        errors = 0

        try:
            created = ingest(db, data)
            print("New events:", created)

            if backoff_active():
                print("Telegram paused: events retained")
                return 0


            try:
                delivered = deliver_pending(db)
                print("Notifications delivered:", delivered)

            except urllib.error.HTTPError as exc:
                print("Notification HTTP error:", exc.code)
                errors += 1

                if exc.code == 429:
                    register_backoff(exc)
                    return 0

            except Exception as exc:
                print("Notification error:",
                      type(exc).__name__)
                errors += 1

            try:
                publish(data, text)

            except urllib.error.HTTPError as exc:
                print("Dashboard HTTP error:", exc.code)
                errors += 1

                if exc.code == 429:
                    register_backoff(exc)
                    return 0

            except Exception as exc:
                print("Dashboard error:",
                      type(exc).__name__)
                errors += 1

            cleanup(db)

            queued = db.execute("""
                SELECT COUNT(*)
                FROM notifications
                WHERE delivered_at IS NULL
            """).fetchone()[0]

            print("Pending notifications:", queued)

        finally:
            db.close()

        return 1 if errors else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("Runner error:", type(exc).__name__)
        sys.exit(1)
