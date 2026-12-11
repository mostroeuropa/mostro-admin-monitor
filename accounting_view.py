import json
import os
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from accounting import rate_price, age_seconds, PERIODS, TOTALS

SOURCE = Path(
    os.getenv("ACCOUNTING_OUTPUT", "/var/lib/mostro-accounting-output/summary.json")
)


def sats(msat):
    return f"{Decimal(msat) / 1000:,.3f}"

def revenue(msat, price=None):
    value = sats(msat) + " sats"
    if price is not None:
        euros = (
            Decimal(msat) * price
            / Decimal(100_000_000_000)
        )
        value += f" | EUR {euros:,.2f}"
    return value

def render_accounting(path=SOURCE):
    try:
        data = json.loads(path.read_text())

        if data["schema"] != 2:
            raise ValueError("Invalid schema")

        age = age_seconds(data["generated_at"], datetime.now(timezone.utc))

        if age < -30:
            raise ValueError("Invalid timestamp")

        periods = data["periods"]
        lifetime = periods["lifetime"]
        completed = int(data["completed"])
        reconciled = int(data["reconciled"])

        if not 0 <= reconciled <= completed:
            raise ValueError("Invalid coverage")

        if lifetime["net_msat"] != (
            lifetime["gross_msat"]
            - lifetime["developer_msat"]
            - lifetime["routing_msat"]
        ):
            raise ValueError("Invalid accounting totals")

        for name in PERIODS:
            period = periods[name]
            if any(type(period[key]) is not int for key in TOTALS):
                raise ValueError("Invalid accounting period")
            if period["net_msat"] != period["gross_msat"] - period["developer_msat"] - period["routing_msat"]:
                raise ValueError("Inconsistent accounting period")
        rate = data.get("rate")
        price = rate_price(rate, time.time())

        coverage = (
            reconciled / completed * 100
            if completed else 0
        )

        lines = [
            "",
            "━━━━━━━━━━━━━━━━━━━━",
            "💰 VERIFIED REVENUE",
            "",
            f"Gross fees: {sats(lifetime['gross_msat'])} sats",
            f"Developer fees: {sats(lifetime['developer_msat'])} sats",
            f"Routing costs: {sats(lifetime['routing_msat'])} sats",
            "",
            "NET REVENUE",
            "",
            "Today: " + revenue(
                periods["today"]["net_msat"], price
            ),
            "Last 7 days: " + revenue(
                periods["last_7_days"]["net_msat"], price
            ),
            "This month: " + revenue(
                periods["month"]["net_msat"], price
            ),
            "",
            "Lifetime: " + revenue(
                lifetime["net_msat"], price
            ),
            "",
            f"Reconciled: {reconciled}/{completed} ({coverage:.1f}%)",
            f"Not reconciled: {completed - reconciled}",
        ]

        if price is not None:
            quoted = datetime.fromtimestamp(
                rate["timestamp"], timezone.utc
            ).strftime("%Y-%m-%d %H:%M:%S %Z")

            lines.extend([
                f"BTC/EUR: {price:,.2f}",
                f"Rate: Kraken | {quoted}",
                "EUR values at current market rate",
            ])
        else:
            lines.append("EUR conversion unavailable or stale")

        if age > 180:
            lines.append("⚠️ Accounting data stale")

        lines.extend([
            f"Periods based on escrow settlement ({data['timezone']})",
            "Net revenue after developer and routing fees, before infrastructure costs and taxes",
        ])

        return lines

    except Exception:
        return [
            "",
            "━━━━━━━━━━━━━━━━━━━━",
            "💰 VERIFIED REVENUE",
            "Accounting data unavailable",
        ]
