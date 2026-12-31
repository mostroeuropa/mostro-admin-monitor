import fcntl
import subprocess
import tempfile
import unittest

from pathlib import Path
from journal_collector import collect, build_command
from journal_store import connect, checkpoint
from tests.test_journal_store import record

KEY = b"x" * 32


class CollectorTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "collector.db"

    def tearDown(self):
        self.tmp.cleanup()

    def saved(self):
        db = connect(self.path)
        try:
            return checkpoint(db)
        finally:
            db.close()

    def executor(self, output="", code=0, error=""):
        def run(command, **kwargs):
            return subprocess.CompletedProcess(
                command, code, output, error
            )
        return run

    def test_initial_command(self):
        command = build_command(None, "2 days ago")
        self.assertIn("--since", command)

    def test_resume_command(self):
        command = build_command(
            {"cursor": "cursor-1"},
            "2 days ago",
        )
        self.assertIn(
            "--after-cursor=cursor-1", command
        )
        self.assertNotIn("--since", command)

    def test_first_collection(self):
        result = collect(
            self.path, KEY,
            executor=self.executor(record(1)),
        )
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(
            self.saved()["cursor"], "cursor-1"
        )

    def test_incremental_collection(self):
        collect(
            self.path, KEY,
            executor=self.executor(record(1)),
        )

        def run(command, **kwargs):
            self.assertIn(
                "--after-cursor=cursor-1", command
            )
            return subprocess.CompletedProcess(
                command, 0, record(2), ""
            )

        collect(self.path, KEY, executor=run)

        self.assertEqual(
            self.saved()["cursor"], "cursor-2"
        )

    def test_command_failure(self):
        collect(
            self.path, KEY,
            executor=self.executor(record(1)),
        )

        with self.assertRaises(RuntimeError):
            collect(
                self.path, KEY,
                executor=self.executor(record(2), 1),
            )

        self.assertEqual(
            self.saved()["cursor"], "cursor-1"
        )

    def test_journal_warning(self):
        with self.assertRaises(RuntimeError):
            collect(
                self.path, KEY,
                executor=self.executor(
                    record(1), 0, "journal warning"
                ),
            )

        self.assertIsNone(self.saved())

    def test_empty_collection(self):
        result = collect(
            self.path, KEY,
            executor=self.executor(),
        )
        self.assertEqual(result["inserted"], 0)

    def test_invalid_json(self):
        with self.assertRaises(ValueError):
            collect(
                self.path, KEY,
                executor=self.executor("invalid"),
            )

        self.assertIsNone(self.saved())

    def test_concurrent_collection(self):
        lock_path = self.path.with_suffix(".lock")

        with lock_path.open("a") as lock:
            fcntl.flock(
                lock.fileno(),
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

            with self.assertRaises(BlockingIOError):
                collect(
                    self.path, KEY,
                    executor=self.executor(),
                )

    def test_invalid_key(self):
        with self.assertRaises(ValueError):
            collect(
                self.path, b"invalid",
                executor=self.executor(),
            )


if __name__ == "__main__":
    unittest.main()
