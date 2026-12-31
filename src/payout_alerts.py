"""Detect prolonged Mostro payouts."""

PAYOUT_STATES = {
    "settled-hold-invoice",
    "settled-by-admin",
}

THRESHOLDS = (900, 1800)


def payout_alerts(details, now, already_sent=()):
    if details.get("status") not in PAYOUT_STATES:
        return []

    released = details.get("hold_settled_at")

    if type(released) is not int or released <= 0:
        return []

    if type(now) is not int or now < released:
        return []

    age = now - released

    eligible = [
        threshold
        for threshold in THRESHOLDS
        if age >= threshold
        and threshold not in already_sent
    ]

    if not eligible:
        return []

    threshold = max(eligible)

    return [{
        "event": (
            "payout_prolonged"
            if threshold == 1800
            else "payout_delayed"
        ),
        "threshold": threshold,
        "elapsed_seconds": age,
        "released_at": released,
        "details": details,
    }]
