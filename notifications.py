#!/usr/bin/python3

import json
from datetime import datetime
from trade_details import TZ, format_duration
import urllib.parse
import urllib.request
import urllib.error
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
TITLES["accounting_reconciled"] = "💰 TRADE REVENUE RECONCILED"
from accounting_events import render_accounting_event

def render_notification(event, timestamp, mode="detailed"):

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

    dt = datetime.fromisoformat(timestamp)
    detected = dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S %Z") if dt.utcoffset() is not None else timestamp + " (timezone unknown)"
    lines.extend([
        "",
        f"Trade ref: {event['ref'][:12]}",
        f"Detected: {detected}",
        "",
        "🔒 Admin only",
    ])

    if event.get("elapsed_seconds") is not None:
        minutes = event["elapsed_seconds"] // 60
        lines.append(f"Payout waiting: {minutes} minutes")

    if event["event"] == "accounting_reconciled":
        lines.append(render_accounting_event(event))
        return "\n".join(lines)

    lines.extend(journal_lines(event))
    if mode == "compact" and event["event"] in {"trade_started", "escrow_locked", "fiat_sent", "escrow_released"}:
        details = event.get("details") or {}
        lines.append("Status: " + str(details.get("status") or event.get("status") or "N/A"))
        durations = details.get("durations") or {}
        for key, label in (("take_to_escrow", "Time to escrow"), ("escrow_to_release", "Escrow to release")):
            if durations.get(key) is not None:
                lines.append(label + ": " + format_duration(durations[key]))
        extra = ""
    else:
        extra = render_details(event, timestamp)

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
        self.mode = admin.get("NOTIFICATION_MODE", "detailed").lower()
        if self.mode not in {"detailed", "compact"}:
            raise RuntimeError("Invalid notification mode")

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
            mode=telegram.mode,
        )

        if event.get("event") == "accounting_reconciled":
            # Durable claim before external I/O. A crash/unknown transport result
            # must never cause an automatic duplicate accounting notification.
            with db:
                claimed = db.execute("""INSERT OR IGNORE INTO accounting_deliveries
                    (notification_id,ref,state,claimed_at) VALUES(?,?,?,?)""",
                    (row["id"],event["ref"],"sending",datetime.now().isoformat())).rowcount
            if not claimed:
                continue
            try:
                receipt = telegram.send(text)
            except BaseException as exc:
                with db:
                    if isinstance(exc, urllib.error.HTTPError) and exc.code in (400,401,403,404,429):
                        db.execute("DELETE FROM accounting_deliveries WHERE notification_id=?",(row["id"],))
                    else:
                        db.execute("UPDATE accounting_deliveries SET state='uncertain' WHERE notification_id=?",(row["id"],))
                raise
            if not isinstance(receipt,dict) or not isinstance(receipt.get("message_id"),int):
                with db:
                    db.execute("UPDATE accounting_deliveries SET state='uncertain' WHERE notification_id=?",(row["id"],))
                raise RuntimeError("Accounting delivery requires receipt verification")
            with db:
                db.execute("UPDATE notifications SET delivered_at=datetime('now') WHERE id=?",(row["id"],))
                db.execute("UPDATE accounting_deliveries SET state='delivered',telegram_message_id=? WHERE notification_id=?",(receipt["message_id"],row["id"]))
        else:
            telegram.send(text)
            mark_delivered(db, row["id"])
        delivered += 1

    return delivered
