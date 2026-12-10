"""Incremental Mostro journal collector."""

import fcntl
import subprocess

from pathlib import Path
from journal_store import connect, checkpoint, ingest


def build_command(saved, initial_since):
    command = [
        "journalctl",
        "_SYSTEMD_UNIT=mostro.service",
        "--no-pager",
        "--quiet",
        "-o", "json",
        "--output-fields=MESSAGE,_SYSTEMD_UNIT",
    ]

    if saved:
        command.append(
            "--after-cursor=" + saved["cursor"]
        )
    else:
        command.extend(["--since", initial_since])

    return command


def collect(
    db_path,
    key,
    initial_since="2 days ago",
    executor=subprocess.run,
):
    if not isinstance(key, bytes) or len(key) != 32:
        raise ValueError("Invalid reference key")

    db_path = Path(db_path)
    lock_path = db_path.with_suffix(".lock")

    with lock_path.open("a") as lock:
        fcntl.flock(
            lock.fileno(),
            fcntl.LOCK_EX | fcntl.LOCK_NB,
        )

        db = connect(db_path)

        try:
            saved = checkpoint(db)

            command = build_command(
                saved, initial_since
            )

            result = executor(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="strict",
                timeout=120,
                check=False,
            )

            if result.returncode != 0:
                raise RuntimeError(
                    "Journal collection failed; "
                    "checkpoint unchanged"
                )

            if result.stderr.strip():
                raise RuntimeError(
                    "Journal warning detected; "
                    "checkpoint unchanged"
                )

            return ingest(
                db,
                result.stdout.splitlines(),
                key,
            )

        finally:
            db.close()
