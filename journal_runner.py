"""Privileged sanitized journal collector entry point."""

import os
import json
from pathlib import Path

from journal_collector import collect
from journal_store import connect
from journal_feed import publish

BASE = Path("/opt/mostro-admin-monitor")
STATE = Path("/var/lib/mostro-admin-journal")
FEED = Path("/var/lib/mostro-admin-journal-feed/journal-events.json")


def main():
    os.umask(0o077)

    key = (BASE / "reference.key").read_bytes()
    path = STATE / "journal.db"

    result = collect(path, key)

    db = connect(path)

    try:
        result["published"] = publish(db, FEED)
    finally:
        db.close()

    print(json.dumps(result))


if __name__ == "__main__":
    main()
