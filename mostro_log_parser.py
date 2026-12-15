"""Allowlisted Mostro journal event parser."""

import hashlib
import hmac
import re
import uuid

from datetime import datetime

UUID = (
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{12})"
)

HEADER = re.compile(
    r"(?P<timestamp>\d{4}-\d{2}-\d{2}T\S+)"
    r"\s+(?P<level>INFO|WARN|ERROR|DEBUG|TRACE)"
    r"\s+(?P<module>mostrod::[\w:]+):\s+"
    r"(?P<message>.*)$"
)

RULES = (
    (
        "escrow_settled",
        "mostrod::util",
        rf"Released: Order Id {UUID}: hold invoice settled",
    ),
    (
        "payment_failure_reported",
        "mostrod::util",
        rf"Sending message action=PaymentFailed order_id={UUID}(?:\s|$)",
    ),
    (
        "payout_in_flight",
        "mostrod::app::release",
        rf"Order Id {UUID}: keeping payout claim for hash "
        r"\S+: no terminal state after (\d+)s;",
    ),
    (
        "buyer_invoice_rejected",
        "mostrod::app::add_invoice",
        rf"Ignoring buyer invoice update for order {UUID}:",
    ),
    (
        "dev_fee_succeeded",
        "mostrod::app::dev_fee",
        rf"Dev fee payment succeeded for order {UUID}"
        r" - amount: (\d+) sats",
    ),
    (
        "dev_fee_verified",
        "mostrod::app::dev_fee",
        rf"VERIFICATION: order_id={UUID}, dev_fee_paid=true",
    ),
    (
        "escrow_payment_timeout",
        "mostrod::scheduler",
        rf"Order Id {UUID}: Hold invoice canceled"
        r" - seller did not pay it in time",
    ),
)


def order_ref(order_id, key):
    raw = uuid.UUID(order_id).bytes

    return hmac.new(
        key,
        b"order:" + raw,
        hashlib.sha256,
    ).hexdigest()[:24].upper()


def parse_line(line, key):
    if not isinstance(key, bytes) or len(key) != 32:
        raise ValueError("Invalid reference key")

    line = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line)
    header = HEADER.search(line)

    if not header:
        return None

    timestamp = header["timestamp"]
    module = header["module"]
    message = header["message"]

    try:
        dt = datetime.fromisoformat(timestamp)
        if dt.tzinfo is None:
            return None
    except ValueError:
        return None

    for event, expected_module, pattern in RULES:
        if module != expected_module:
            continue

        match = re.match(pattern, message)

        if not match:
            continue

        result = {
            "event": event,
            "ref": order_ref(match.group(1), key),
            "timestamp": dt.isoformat(),
            "source": "mostro_journal",
        }

        if event == "payout_in_flight":
            result["timeout_seconds"] = int(match.group(2))

        if event == "dev_fee_succeeded":
            result["amount_sats"] = int(match.group(2))

        return result

    if module == "mostrod::app::health::lnd_sync":
        event = None

        if re.fullmatch(
            r"LND did not answer GetInfo; outgoing payments wait after \d+s",
            message,
        ):
            event = "lnd_rpc_failure"

        elif re.fullmatch(
            r"LND reports synced_to_chain = false "
            r"\(block height (?:Some\(\d+\)|None)\); "
            r"outgoing payments wait after \d+s",
            message,
        ):
            event = "lnd_sync_failure"

        elif message == "LND answers GetInfo again":
            event = "lnd_rpc_restored"

        elif re.fullmatch(
            r"LND is synced to chain again \(block height (?:Some\(\d+\)|None)\)",
            message,
        ):
            event = "lnd_sync_restored"

        if event:
            return {
                "event": event,
                "timestamp": dt.isoformat(),
                "source": "mostro_journal",
            }

    if (
        module == "mostrod::app::health::publisher"
        and header["level"] == "INFO"
        and re.fullmatch(
            r"Published health event: status ok, seq \d+",
            message,
        )
    ):
        return {
            "event": "lnd_health_ok",
            "timestamp": dt.isoformat(),
            "source": "mostro_journal",
        }

    if module == "mostrod::scheduler":
        match = re.fullmatch(
            r"Skipping (bond payout cycle|dev fee cycle|failed payment retries): "
            r"LND is not synced to chain or not reachable",
            message,
        )

        if match:
            return {
                "event": "lnd_unavailable",
                "cycle": match.group(1).removesuffix(" cycle"),
                "timestamp": dt.isoformat(),
                "source": "mostro_journal",
            }

    return None
