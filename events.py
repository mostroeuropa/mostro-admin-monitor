#!/usr/bin/python3

ACTIVE = {
    "waiting-buyer-invoice",
    "waiting-payment",
    "active",
    "in-progress",
    "fiat-sent",
    "settled-hold-invoice",
    "settled-by-admin",
    "dispute",
}

COMPLETED = {
    "success",
    "completed-by-admin",
}

CANCELED = {
    "canceled",
    "canceled-by-admin",
    "cooperatively-canceled",
    "expired",
}

DISPUTE_ACTIVE = {
    "initiated",
    "in-progress",
}

DISPUTE_CLOSED = {
    "settled",
    "released",
    "seller-refunded",
    "cooperatively-canceled",
}


def detect_events(previous, current):

    if previous is None:
        return []

    events = []

    old_orders = previous["tracked_orders"]
    new_orders = current["tracked_orders"]

    def add(event, ref, order):
        events.append({
            "event": event,
            "details": current.get("trade_details", {}).get(ref),
            "ref": ref,
            "kind": order.get("kind"),
            "fiat_code": order.get("fiat_code"),
            "fiat_amount": order.get("fiat_amount"),
            "amount": order.get("amount"),
            "status": order.get("status"),
        })

    for ref, order in new_orders.items():

        old = old_orders.get(ref, {})
        before = old.get("status")
        after = order.get("status")

        old_taken = old.get("taken_at") or 0
        new_taken = order.get("taken_at") or 0

        old_held = old.get("invoice_held_at") or 0
        new_held = order.get("invoice_held_at") or 0

        if (
            before not in ACTIVE | COMPLETED
            and (
                after in ACTIVE | COMPLETED
                or (new_taken > 0 and old_taken == 0)
            )
        ):
            add("trade_started", ref, order)

        if new_held > 0 and old_held == 0:
            add("escrow_locked", ref, order)

        old_details = previous.get(
            "trade_details", {}
        ).get(ref, {})

        new_details = current.get(
            "trade_details", {}
        ).get(ref, {})

        payout_statuses = {
            "settled-hold-invoice",
            "settled-by-admin",
        }

        if (
            after in payout_statuses
            and old_details
            and new_details
        ):
            old_failed = old_details.get("failed_payment")
            new_failed = new_details.get("failed_payment")

            old_attempts = old_details.get("payment_attempts")
            new_attempts = new_details.get("payment_attempts")

            if old_failed == 0 and new_failed == 1:
                add("payout_failed", ref, order)

            elif (
                type(old_attempts) is int
                and type(new_attempts) is int
                and new_attempts > old_attempts
            ):
                add("payout_retry", ref, order)

        old_released = old.get("hold_settled_at") or 0
        new_released = order.get("hold_settled_at") or 0

        if (
            ref in old_orders
            and new_released > 0
            and old_released == 0
        ):
            add("escrow_released", ref, order)

        if before != after:

            if after == "fiat-sent":
                add("fiat_sent", ref, order)

            elif (
                after in COMPLETED
                and before not in COMPLETED
            ):
                add("trade_completed", ref, order)

            elif (
                after in CANCELED
                and before not in CANCELED
                and (
                    before in ACTIVE
                    or new_taken > 0
                )
            ):
                add("trade_canceled", ref, order)

    old_disputes = previous["tracked_disputes"]

    for ref, dispute in current["tracked_disputes"].items():

        old = old_disputes.get(ref, {})
        before = old.get("status")
        after = dispute.get("status")

        order_ref = dispute["order_ref"]
        order = new_orders.get(order_ref, {})

        if (
            after in DISPUTE_ACTIVE
            and before not in DISPUTE_ACTIVE
        ):
            add("dispute_opened", order_ref, order)

        elif (
            after in DISPUTE_CLOSED
            and before not in DISPUTE_CLOSED
        ):
            add("dispute_closed", order_ref, order)

    return events
