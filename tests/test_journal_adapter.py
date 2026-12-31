import json
import unittest

from journal_adapter import (
    decode_message,
    parse_record,
    parse_json_line,
)

KEY = b"x" * 32

MESSAGE = (
    "\x1b[2m2026-12-10T15:06:19.341829Z\x1b[0m "
    "\x1b[32m INFO\x1b[0m "
    "\x1b[2mmostrod::util\x1b[0m"
    "\x1b[2m:\x1b[0m "
    "Released: Order Id "
    "11111111-2222-4333-8444-555555555555"
    ": hold invoice settled"
)


class JournalAdapterTests(unittest.TestCase):

    def setUp(self):
        self.record = {
            "_SYSTEMD_UNIT": "mostro.service",
            "__CURSOR": "test-cursor-1",
            "__REALTIME_TIMESTAMP": "1796915599485465",
            "MESSAGE": MESSAGE,
        }

    def test_string_message(self):
        self.assertEqual(decode_message("test"), "test")

    def test_byte_message(self):
        self.assertEqual(
            decode_message([65, 66, 67]), "ABC"
        )

    def test_invalid_bytes(self):
        self.assertIsNone(decode_message([999]))

    def test_invalid_type(self):
        self.assertIsNone(decode_message(None))

    def test_real_format(self):
        self.record["MESSAGE"] = list(
            MESSAGE.encode("utf-8")
        )

        result = parse_record(self.record, KEY)

        self.assertEqual(
            result["event"]["event"], "escrow_settled"
        )

    def test_stable_event_id(self):
        a = parse_record(self.record, KEY)
        b = parse_record(self.record, KEY)

        self.assertEqual(
            a["event"]["event_id"],
            b["event"]["event_id"]
        )

    def test_distinct_cursor(self):
        a = parse_record(self.record, KEY)

        self.record["__CURSOR"] = "test-cursor-2"
        b = parse_record(self.record, KEY)

        self.assertNotEqual(
            a["event"]["event_id"],
            b["event"]["event_id"]
        )

    def test_noise_preserves_cursor(self):
        self.record["MESSAGE"] = "Unrecognized message"

        result = parse_record(self.record, KEY)

        self.assertIsNone(result["event"])
        self.assertEqual(
            result["cursor"], "test-cursor-1"
        )

    def test_wrong_unit(self):
        self.record["_SYSTEMD_UNIT"] = "ssh.service"

        self.assertIsNone(
            parse_record(self.record, KEY)
        )

    def test_missing_cursor(self):
        self.record.pop("__CURSOR")

        self.assertIsNone(
            parse_record(self.record, KEY)
        )

    def test_invalid_timestamp(self):
        self.record["__REALTIME_TIMESTAMP"] = "invalid"

        self.assertIsNone(
            parse_record(self.record, KEY)
        )

    def test_json(self):
        result = parse_json_line(
            json.dumps(self.record), KEY
        )

        self.assertIsNotNone(result["event"])

    def test_invalid_json(self):
        self.assertIsNone(
            parse_json_line("invalid", KEY)
        )

    def test_no_raw_message_exported(self):
        result = parse_record(self.record, KEY)

        self.assertNotIn(
            "MESSAGE", json.dumps(result)
        )
        self.assertNotIn(
            "11111111-2222-4333-8444-555555555555",
            json.dumps(result)
        )


if __name__ == "__main__":
    unittest.main()
