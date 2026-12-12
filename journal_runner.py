"""Privileged sanitized journal collector entry point."""

import os
import json
from pathlib import Path

from journal_collector import collect
from journal_store import connect
from journal_feed import publish
from accounting_ledger import publish as publish_references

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
        references=Path(os.getenv("ACCOUNTING_REFERENCE_FEED", "/var/lib/mostro-accounting-input/journal-refs.json"))
        if references.parent.is_dir():
            result["accounting_references"] = publish_references(db,references)
    finally:
        db.close()

    print(json.dumps(result))


if __name__ == "__main__":
    main()
