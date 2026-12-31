"""Detailed private Mostro notifications."""

import re
from datetime import datetime

from trade_details import format_timestamp, format_duration, elapsed, COMPLETED, TZ


def number(value):
    if type(value) not in (int, float):
        return "N/A"
    return f"{value:,}"


def sats(value):
    if value is None:
        return "N/A"
    return f"{number(value)} sats"


def safe_text(value, limit=120):
    if not isinstance(value, str) or not value.strip():
        return "N/A"

    value = " ".join(value.split())

    # Avoid exposing unexpected payment instructions.
    if not re.fullmatch(
        r"[A-Za-z0-9 /,+()._&-]+", value
    ):
        return "Not displayed"

    if len(value) > limit:
        return "Not displayed"

    if re.search(r"\d{5,}", value):
        return "Not displayed"

    return value


def render_details(event, timestamp=None):
    details = event.get("details")

    if not isinstance(details, dict):
        return ""

    financial = details.get("financial", {})
    durations = details.get("durations", {})
    bonds = details.get("bonds", [])
    disputes = details.get("disputes", [])

    event_type = event.get("event")
    completed = details.get("status") in COMPLETED or event_type == "trade_completed"

    lines = [
        "",
        "📋 TRADE DETAILS",
        f"Status: {details.get('status') or 'N/A'}",
        f"Payment: {safe_text(details.get('payment_method'))}",
    ]

    premium = details.get("premium")

    if type(premium) in (int, float):
        lines.append(f"Premium: {premium:+g}%")
    else:
        lines.append("Premium: N/A")

    price = financial.get("trade_price")
    currency = financial.get("currency") or ""

    if type(price) in (int, float):
        lines.append(
            f"BTC price: {price:,.2f} {currency}"
        )

    lines.extend([
        "",
        "💰 FINANCIAL DETAILS",
        "Fee per side: "
        + sats(financial.get("fee_per_side_sats")),
        "Gross fee (expected): "
        + sats(financial.get("gross_fee_sats")),
        "Expected escrow: "
        + sats(financial.get("expected_escrow_sats")),
        "Expected payout: "
        + sats(financial.get("expected_payout_sats")),
        "Developer fee: "
        + sats(financial.get("dev_fee_sats")),
    ])

    rate = financial.get("effective_fee_percent")

    if type(rate) in (int, float):
        lines.append(f"Effective total fee: {rate:.4f}%")

    dev_paid = details.get("dev_fee_paid")

    lines.append(
        "Developer fee status: "
        + ("Paid" if dev_paid == 1 else
           "Not due" if financial.get("dev_fee_sats") == 0 else
           "Unpaid (retry recorded)" if dev_paid == 0 and (details.get("dev_fee_failed_attempts") or 0) > 0 else
           "Not yet recorded as paid" if dev_paid == 0 else "Unknown")
    )

    if completed:
        lines.extend([
            "Revenue before routing (estimated): "
            + sats(financial.get(
                "revenue_before_routing_sats"
            )),
            "Actual routing fees: N/A",
            "Net revenue: N/A (awaiting LND reconciliation)",
        ])

    lines.extend([
        "",
        "⚡ PAYMENT STATUS",
        "State: "
        + str(details.get("payment_state") or "N/A"),
        "Stored retry counter: "
        + number(details.get("payment_attempts")),
    ])

    if details.get("failed_payment") == 1:
        if completed:
            lines.append("Historical payment failure flag: Yes")
        else:
            lines.append("Payment failure flag: Yes")

    lines.extend([
        "",
        "⏱️ TIMELINE",
        "Created: "
        + format_timestamp(details.get("created_at")),
        "Taken: "
        + format_timestamp(details.get("taken_at")),
        "Escrow locked: "
        + format_timestamp(details.get("invoice_held_at")),
        "Escrow released: "
        + format_timestamp(details.get("hold_settled_at")),
        "Order wait: "
        + format_duration(durations.get("creation_to_take")),
        "Time to escrow: "
        + format_duration(durations.get("take_to_escrow")),
        "Escrow to release: "
        + format_duration(durations.get("escrow_to_release")),
    ])

    if completed:
        lines.extend([
            "Completed: "
            + format_timestamp(details.get("success_at")),
            "Total duration: "
            + format_duration(durations.get("total_trade")),
        ])

    if event_type == "trade_completed" and not details.get("success_at"):
        observed = event.get("success_observed_at") or timestamp
        if observed:
            try:
                dt = datetime.fromisoformat(observed)
                if dt.utcoffset() is not None:
                    epoch = int(dt.timestamp())
                    lines.extend([
                        "Success observed: " + format_timestamp(epoch),
                        "Taken to observation: " + format_duration(elapsed(details.get("taken_at"), epoch)),
                        "Release to observation: " + format_duration(elapsed(details.get("hold_settled_at"), epoch)),
                    ])
            except (ValueError, TypeError, OverflowError):
                pass

    if bonds:
        lines.extend(["", "🛡️ BONDS"])

        for bond in bonds[:10]:
            role = safe_text(bond.get("role"))
            state = safe_text(bond.get("state"))
            amount = sats(bond.get("amount_sats"))

            lines.append(f"{role}: {amount} — {state}")

            if bond.get("locked_at"):
                lines.append(
                    "Locked: "
                    + format_timestamp(bond["locked_at"])
                )

            if bond.get("released_at"):
                lines.append(
                    "Released: "
                    + format_timestamp(bond["released_at"])
                )

        if len(bonds) > 10:
            lines.append(
                f"Additional bonds: {len(bonds) - 10}"
            )

    if disputes:
        lines.extend(["", "⚖️ DISPUTES"])

        for dispute in disputes[:5]:
            lines.append(
                "Status: "
                + safe_text(dispute.get("status"))
            )

    return "\n".join(lines)
