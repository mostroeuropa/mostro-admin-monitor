"""Allowlisted payment method labels."""

METHODS = {
    "sepa": "SEPA",
    "sepa instant": "SEPA Instant",
    "bank transfer": "Bank Transfer",
    "revolut": "Revolut",
    "wise": "Wise",
    "paypal": "PayPal",
    "bizum": "Bizum",
    "twint": "TWINT",
    "cash": "Cash",
    "satispay": "Satispay",
    "pix": "Pix",
    "zelle": "Zelle",
    "cash app": "Cash App",
    "strike": "Strike",
    "monese": "Monese",
    "n26": "N26",
    "skrill": "Skrill",
    "western union": "Western Union",
}


def sanitize_payment_method(value):
    if not isinstance(value, str):
        return "Unknown"

    result = []

    for part in value.split(",")[:20]:
        label = METHODS.get(
            part.strip().casefold(), "Other"
        )

        if label not in result:
            result.append(label)

    return ", ".join(result) or "Unknown"
