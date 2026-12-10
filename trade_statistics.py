"""Local node statistics without exposing user identities."""

from collections import Counter

COMPLETED = {"success", "completed-by-admin"}


def summarize(details):
    completed = 0
    volume = 0
    gross = 0
    dev = 0
    estimated = 0
    accounted = 0
    currencies = Counter()
    methods = Counter()

    for trade in details.values():
        if trade.get("status") not in COMPLETED:
            continue

        completed += 1
        financial = trade.get("financial", {})

        amount = trade.get("amount")

        if type(amount) is int and amount > 0:
            volume += amount

        currency = trade.get("fiat_code")
        fiat = trade.get("fiat_amount")

        if isinstance(currency, str):
            if type(fiat) is int and fiat > 0:
                currencies[currency] += fiat

        for method in trade.get(
            "payment_method", "Unknown"
        ).split(", "):
            methods[method] += 1

        fee = financial.get("gross_fee_sats")
        developer = financial.get("dev_fee_sats")

        if (
            type(fee) is int
            and type(developer) is int
            and fee >= 0
            and developer >= 0
        ):
            accounted += 1
            gross += fee
            dev += developer
            estimated += fee - developer

    return {
        "completed_trades": completed,
        "volume_sats": volume,
        "fiat_volume": dict(currencies),
        "payment_methods": dict(methods),
        "financial_records": accounted,
        "estimated_gross_fee_sats": gross,
        "developer_fee_obligation_sats": dev,
        "estimated_before_routing_sats": estimated,
        "actual_net_revenue_msat": None,
        "accounting_status": "unreconciled",
    }
