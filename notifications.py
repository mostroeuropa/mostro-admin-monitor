#!/usr/bin/python3

import json
import urllib.parse
import urllib.request
from monitor import BASE, load_env
from queue_store import pending, mark_delivered

TITLES = {
    "payout_delayed": "⏳ PAYOUT DELAYED",
    "payout_prolonged": "🚨 PAYOUT PROLONGED",
    "payout_failed": "⚠️ PAYOUT FAILURE FLAG",
    "payout_retry": "🔄 PAYOUT RETRY COUNTER INCREASED",
    "trade_started": "🟡 TRADE STARTED",
    "escrow_locked": "🔒 ESCROW LOCKED",
    "fiat_sent": "💶 FIAT PAYMENT DECLARED",
    "trade_completed": "✅ TRADE COMPLETED",
    "trade_canceled": "❌ TRADE CANCELED",
    "dispute_opened": "🚨 DISPUTE OPENED",
    "dispute_closed": "⚖️ DISPUTE CLOSED",
}


from detailed_notifications import render_details
from journal_notifications import (
    TITLES as JOURNAL_TITLES, journal_lines
)
TITLES.update(JOURNAL_TITLES)

def render_notification(event, timestamp):

    title = (
        "🔓 ESCROW RELEASED"
        if event["event"] == "escrow_released"
        else TITLES[event["event"]]
    )
    kind = str(event.get("kind") or "").upper()
    icon = {"BUY": "🟢", "SELL": "🔴"}.get(kind, "⚪")

    lines = [
        "🧌 MOSTRO",
        "",
        title,
        "",
    ]

    if kind in {"BUY", "SELL"}:
        lines.append(f"{icon} {kind} BITCOIN")

    fiat = event.get("fiat_amount")
    currency = event.get("fiat_code")

    if fiat is not None and currency:
        lines.append(f"💶 {fiat} {currency}")

    amount = event.get("amount")

    if isinstance(amount, int) and amount > 0:
        lines.append(f"⚡ {amount:,} sats")

    lines.extend([
        "",
        f"Trade ref: {event['ref'][:12]}",
        f"Detected: {timestamp[:19].replace('T', ' ')}",
        "",
        "🔒 Admin only",
    ])

    if event.get("elapsed_seconds") is not None:
        minutes = event["elapsed_seconds"] // 60
        lines.append(f"Payout waiting: {minutes} minutes")

    lines.extend(journal_lines(event))
    extra = render_details(event)

    if extra:
        lines.append(extra)

    result = "\n".join(lines)

    # Conservative Telegram message size limit.
    if len(result.encode("utf-16-le")) // 2 > 4000:
        result = result.encode("utf-16-le")[:7800].decode(
            "utf-16-le", errors="ignore"
        ) + "\n[Details truncated]"

    return result


class PrivateTelegram:

    def __init__(self):

        public = load_env(BASE / "telegram.env")
        admin = load_env(BASE / "admin.env")

        self.token = public["TELEGRAM_BOT_TOKEN"]
        self.chat_id = admin["TELEGRAM_ADMIN_CHAT_ID"]

        if not self.chat_id.isdecimal():
            raise RuntimeError("Invalid private destination")

        if int(self.chat_id) <= 0:
            raise RuntimeError("Invalid private destination")

        if self.chat_id == public["TELEGRAM_CHANNEL"]:
            raise RuntimeError("Public destination forbidden")

        chat = self.request("getChat", {
            "chat_id": self.chat_id,
        })

        if (
            chat.get("type") != "private"
            or str(chat.get("id")) != self.chat_id
        ):
            raise RuntimeError("Private chat not verified")

    def request(self, method, params):

        url = (
            f"https://api.telegram.org/"
            f"bot{self.token}/{method}"
        )

        request = urllib.request.Request(
            url,
            data=urllib.parse.urlencode(params).encode(),
        )

        with urllib.request.urlopen(
            request, timeout=15
        ) as response:
            result = json.load(response)

        if not result.get("ok"):
            raise RuntimeError("Telegram API failure")

        return result["result"]

    def send(self, text):

        return self.request("sendMessage", {
            "chat_id": self.chat_id,
            "text": text,
            "protect_content": "false",
            "disable_notification": "false",
        })


def deliver_pending(db):

    rows = pending(db)

    if not rows:
        return 0

    telegram = PrivateTelegram()
    delivered = 0

    for row in rows:

        event = json.loads(row["payload"])

        text = render_notification(
            event,
            row["created_at"],
        )

        telegram.send(text)

        mark_delivered(db, row["id"])
        delivered += 1

    return delivered
