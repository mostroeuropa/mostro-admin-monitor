"""Decode journald JSON records safely."""

import hashlib
import json

from mostro_log_parser import parse_line


def decode_message(value):
    if isinstance(value, str):
        return value

    if isinstance(value, list):
        if all(
            type(item) is int and 0 <= item <= 255
            for item in value
        ):
            return bytes(value).decode(
                "utf-8", errors="replace"
            )

    return None


def parse_record(record, key):
    if not isinstance(record, dict):
        return None

    if record.get("_SYSTEMD_UNIT") != "mostro.service":
        return None

    cursor = record.get("__CURSOR")
    timestamp = record.get("__REALTIME_TIMESTAMP")

    if not isinstance(cursor, str) or not cursor:
        return None

    try:
        timestamp = int(timestamp)
    except (TypeError, ValueError):
        return None

    if timestamp <= 0:
        return None

    message = decode_message(record.get("MESSAGE"))

    event = parse_line(message, key) if message else None

    if event:
        event["event_id"] = hashlib.sha256(
            cursor.encode("utf-8")
        ).hexdigest()

        event["journal_timestamp_us"] = timestamp

    return {
        "cursor": cursor,
        "timestamp_us": timestamp,
        "event": event,
    }


def parse_json_line(line, key):
    try:
        record = json.loads(line)
    except (ValueError, TypeError):
        return None

    return parse_record(record, key)
