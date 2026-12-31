import unittest

from mostro_log_parser import parse_line

KEY = b"x" * 32


class AnsiTests(unittest.TestCase):

    def test_colored_event(self):
        line = (
            "\x1b[2m2026-12-10T15:06:19.341829Z\x1b[0m "
            "\x1b[32m INFO\x1b[0m "
            "\x1b[2mmostrod::util\x1b[0m"
            "\x1b[2m:\x1b[0m "
            "Released: Order Id "
            "11111111-2222-4333-8444-555555555555"
            ": hold invoice settled"
        )

        event = parse_line(line, KEY)
        self.assertIsNotNone(event)
        self.assertEqual(event["event"], "escrow_settled")

    def test_colored_noise(self):
        line = (
            "\x1b[2m2026-12-10T15:06:19.341829Z\x1b[0m "
            "\x1b[32m INFO\x1b[0m "
            "\x1b[2mmostrod::app::dev_fee\x1b[0m"
            "\x1b[2m:\x1b[0m "
            "Checking for unpaid development fees"
        )

        self.assertIsNone(parse_line(line, KEY))


if __name__ == "__main__":
    unittest.main()
