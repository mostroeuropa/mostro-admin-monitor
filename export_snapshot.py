#!/usr/bin/python3

import os
import json
import tempfile
from pathlib import Path
from exporter import collect
from journal_feed import load

DIRECTORY = Path(
    "/var/lib/mostro-admin-export"
)

TARGET = DIRECTORY / "snapshot.json"

def main():

    os.umask(0o027)

    data = collect()
    data['journal_events'] = load(
        Path('/var/lib/mostro-admin-journal-feed/journal-events.json')
    )

    if data.get("schema_version") != 3:
        raise RuntimeError("Invalid snapshot schema")

    fd, filename = tempfile.mkstemp(
        prefix=".snapshot-",
        dir=DIRECTORY
    )

    tmp = Path(filename)

    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
            f.flush()
            os.fchmod(f.fileno(), 0o640)
            os.fsync(f.fileno())

        tmp.replace(TARGET)

        print("Snapshot exported: OK")

    finally:
        tmp.unlink(missing_ok=True)

if __name__ == "__main__":
    main()
