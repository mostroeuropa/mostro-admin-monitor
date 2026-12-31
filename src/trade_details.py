"""Mostro private trade intelligence."""

from datetime import datetime
from zoneinfo import ZoneInfo
import os
from decimal import Decimal
from payment_methods import sanitize_payment_method

TZ = ZoneInfo(os.getenv("MOSTRO_MONITOR_TIMEZONE", "UTC"))

COMPLETED = {"success", "completed-by-admin"}

CLOSED = {
    "canceled",
    "canceled-by-admin",
    "cooperatively-canceled",
    "expired",
}

ORDER_FIELDS = (
    "kind",
    "status",
    "fiat_code",
    "fiat_amount",
    "amount",
    "min_amount",
    "max_amount",
    "premium",
    "payment_method",
    "price_from_api",
    "fee",
    "routing_fee",
    "dev_fee",
    "dev_fee_paid",
    "payment_attempts",
    "failed_payment",
    "dev_fee_failed_attempts",
    "created_at",
    "taken_at",
    "invoice_held_at",
    "hold_settled_at",
    "success_at",
    "expires_at",
    "payout_claimed_at",
    "dev_fee_next_attempt_at",
    "cashu_escrow_locked_at",
)

BOND_FIELDS = (
    "role",
    "state",
    "amount_sats",
    "slashed_share_sats",
    "node_share_sats",
    "payout_routing_fee_sats",
    "payout_attempts",
    "invoice_request_attempts",
    "created_at",
    "locked_at",
    "released_at",
    "slashed_at",
    "payout_sent_at",
)

def valid_timestamp(value):
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value > 0
    )


def format_timestamp(value):
    if not valid_timestamp(value):
        return "N/A"

    try:
        return datetime.fromtimestamp(
            value, TZ
        ).strftime("%d/%m/%Y %H:%M:%S %Z")
    except (ValueError, OverflowError, OSError):
        return "N/A"


def elapsed(start, end):
    if not valid_timestamp(start):
        return None

    if not valid_timestamp(end):
        return None

    if end < start:
        return None

    return end - start


def format_duration(seconds):
    if seconds is None or seconds < 0:
        return "N/A"

    days, remainder = divmod(int(seconds), 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)

    parts = []

    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")

    parts.append(f"{seconds}s")

    return " ".join(parts)


def nonnegative_int(value):
    if type(value) is int and value >= 0:
        return value

    return None


def financial_summary(order):
    amount = nonnegative_int(order.get("amount"))
    fee = nonnegative_int(order.get("fee"))
    dev_fee = nonnegative_int(order.get("dev_fee"))

    fixed = amount is not None and amount > 0

    gross = fee * 2 if fixed and fee is not None else None

    escrow = (
        amount + fee
        if fixed and fee is not None
        else None
    )

    payout = (
        amount - fee
        if fixed and fee is not None and fee <= amount
        else None
    )

    effective_fee = (
        float(Decimal(gross) * 100 / Decimal(amount))
        if gross is not None and fixed
        else None
    )

    before_routing = (
        gross - dev_fee
        if gross is not None and dev_fee is not None
        else None
    )

    fiat = order.get("fiat_amount")

    trade_price = (
        float(Decimal(fiat) * 100000000 / Decimal(amount))
        if fixed and type(fiat) is int and fiat > 0
        else None
    )

    return {
        "amount_sats": amount,
        "fee_per_side_sats": fee,
        "gross_fee_sats": gross,
        "effective_fee_percent": effective_fee,
        "expected_escrow_sats": escrow,
        "expected_payout_sats": payout,
        "dev_fee_sats": dev_fee,
        "dev_fee_paid": order.get("dev_fee_paid") == 1,
        "revenue_before_routing_sats": before_routing,
        "buyer_routing_fee_msat": None,
        "dev_routing_fee_msat": None,
        "net_revenue_msat": None,
        "trade_price": trade_price,
        "currency": order.get("fiat_code"),
        "accounting_status": "unreconciled",
    }


def payment_state(order):
    status = order.get("status")
    failed = order.get("failed_payment") == 1

    if status in COMPLETED:
        return (
            "completed_with_failure_flag"
            if failed else "completed"
        )

    if status in CLOSED:
        return "closed"

    if status in {"settled-hold-invoice", "settled-by-admin"}:
        if valid_timestamp(order.get("payout_claimed_at")):
            return "payout_claimed"

        if failed:
            return "payout_failure_flag"

        return "awaiting_payout"

    return "not_in_payout_phase"


def build_trade_details(order, bonds=()):
    result = {
        field: order.get(field)
        for field in ORDER_FIELDS
    }

    result["payment_method"] = sanitize_payment_method(order.get("payment_method"))
    result["financial"] = financial_summary(order)
    result["payment_state"] = payment_state(order)

    result["durations"] = {
        "creation_to_take": elapsed(
            order.get("created_at"),
            order.get("taken_at"),
        ),
        "take_to_escrow": elapsed(
            order.get("taken_at"),
            order.get("invoice_held_at"),
        ),
        "escrow_to_release": elapsed(
            order.get("invoice_held_at"),
            order.get("hold_settled_at"),
        ),
        "release_to_success": elapsed(
            order.get("hold_settled_at"),
            order.get("success_at"),
        ),
        "total_trade": elapsed(
            order.get("taken_at"),
            order.get("success_at"),
        ),
    }

    result["bonds"] = [
        {
            field: bond.get(field)
            for field in BOND_FIELDS
        }
        for bond in bonds
    ]

    return result
