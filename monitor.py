import time
#!/usr/bin/python3

import json
import sys
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path
from datetime import datetime

BASE = Path("/var/lib/mostro-admin-monitor")
STATE = BASE / "admin_state.json"

LABELS = {
    "waiting-buyer-invoice": "🟡 Waiting buyer invoice",
    "waiting-payment": "🟡 Waiting escrow payment",
    "active": "🔒 Trade active",
    "in-progress": "🟡 Negotiating",
    "fiat-sent": "💶 Fiat sent",
    "settled-hold-invoice": "🔄 Settlement in progress",
    "settled-by-admin": "🔄 Admin settlement",
    "dispute": "⚠️ Dispute",
}

def load_env(path):
    env = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    return env

def render(data):
    lines = [
        "🧌 MOSTRO — PRIVATE MONITOR",
        "",
        "🔒 Admin only",
        "",
        f"🟢 Available offers: {data['available']}",
        f"🟠 Maker bonds: {data['maker_bonds']}",
        f"🟡 Taker bonds: {data['taker_bonds']}",
        f"🟡 Active trades: {data['active_count']}",
        f"⚠️ Active disputes: {data['active_disputes']}",
        "",
        f"✅ Completed trades: {data['completed_total']}",
        f"⚖️ Closed disputes: {data['closed_disputes']}",
        "",
        "━━━━━━━━━━━━━━━━━━━━",
        "ACTIVE TRADES",
        "",
    ]

    if not data["active_trades"]:
        lines.append("No active negotiations.")

    for trade in data["active_trades"][:15]:
        kind = str(trade["kind"]).upper()
        icon = "🟢" if kind == "BUY" else "🔴"
        status = LABELS.get(trade["status"], "Unknown")

        lines.extend([
            f"{icon} {kind} BITCOIN",
            f"💶 {trade['fiat_amount']} {trade['fiat_code']}",
            f"⚡ {trade['amount']:,} sats",
            status,
            "",
        ])

    remaining = len(data["active_trades"]) - 15
    if remaining > 0:
        lines.append(f"... and {remaining} more trades")

    if (
        data["unknown_order_statuses"]
        or data["unknown_dispute_statuses"]
    ):
        lines.extend([
            "",
            "⚠️ Unknown database statuses detected.",
        ])

    stats = data.get("trade_statistics")

    if isinstance(stats, dict):
        volume = stats.get("volume_sats", 0)

        lines.extend([
            "",
            "━━━━━━━━━━━━━━━━━━━━",
            "📊 LIFETIME TRADE STATISTICS",
            "",
            f"Completed trades: {stats['completed_trades']}",
            f"Volume: {volume:,} sats",
            f"Volume: {volume / 100000000:.8f} BTC",
            "",
            "FIAT VOLUME",
        ])

        for currency, amount in sorted(
            stats.get("fiat_volume", {}).items()
        )[:20]:
            if currency.isascii() and currency.isalpha() and len(currency) == 3:
                lines.append(f"{currency}: {amount:,}")

        lines.extend([
            "",
            "💰 ESTIMATED REVENUE",
            f"Gross fees: {stats['estimated_gross_fee_sats']:,} sats",
            f"Developer fees: {stats['developer_fee_obligation_sats']:,} sats",
            f"Before routing: {stats['estimated_before_routing_sats']:,} sats",
            "Verified revenue: see accounting section below",
            "",
            "Estimates exclude actual routing costs.",
        ])

    from accounting_view import render_accounting
    lines.extend(render_accounting())

    text = "\n".join(lines)

    if len(text.encode("utf-16-le")) // 2 > 3900:
        text = text.encode("utf-16-le")[:7600].decode(
            "utf-16-le", errors="ignore"
        ) + "\n[Dashboard truncated]"

    return text

def save_state(state):
    tmp = STATE.with_suffix(".tmp")
    tmp.touch(mode=0o600, exist_ok=True)
    tmp.chmod(0o600)
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE)


def publish(data, text):
    public = load_env(BASE / "telegram.env")
    admin = load_env(BASE / "admin.env")

    token = public["TELEGRAM_BOT_TOKEN"]
    chat_id = admin["TELEGRAM_ADMIN_CHAT_ID"]

    if not chat_id.isdecimal() or int(chat_id) <= 0:
        raise RuntimeError("Invalid private chat ID")

    if chat_id == public["TELEGRAM_CHANNEL"]:
        raise RuntimeError("Public destination forbidden")

    def telegram(method, params):
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/{method}",
            data=urllib.parse.urlencode(params).encode()
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.load(response)

        if not result.get("ok"):
            raise RuntimeError("Telegram API failure")

        return result["result"]

    chat = telegram("getChat", {"chat_id": chat_id})

    if (
        chat.get("type") != "private"
        or str(chat.get("id")) != chat_id
    ):
        raise RuntimeError("Private destination not verified")

    state = {}

    if STATE.exists():
        state = json.loads(STATE.read_text())

    if state.get("chat_id") != chat_id:
        state = {}

    # Telegram cannot remove protection by editing: replace legacy message once.
    migrate = bool(state.get("message_id")) and state.get("content_policy") != "unprotected-v1"
    unchanged = state.get("content") == text

    if unchanged and not migrate and state.get("pinned") and not state.get("superseded_message_id") and (
        time.time() - state.get("checked_at", 0) < 300
    ):
        print("No changes")
        return

    timestamp = datetime.fromisoformat(
        data["generated_at"]
    ).strftime("%d/%m/%Y %H:%M:%S %Z")

    message = text + "\n\nLast change: " + timestamp

    if unchanged and state.get("message"):
        message = state["message"]

    result = None

    if state.get("message_id") and not migrate:
        try:
            result = telegram("editMessageText", {
                "chat_id": chat_id,
                "message_id": state["message_id"],
                "text": message,
            })

        except urllib.error.HTTPError as exc:
            if exc.code != 400:
                raise

            body = json.load(exc)
            description = body.get(
                "description", ""
            ).lower()

            if "message is not modified" in description:
                result = {
                    "message_id": state["message_id"]
                }

            elif "message to edit not found" in description:
                print("Dashboard deleted: recreating")

            else:
                raise

    if result is None:
        result = telegram("sendMessage", {
            "chat_id": chat_id,
            "text": message,
            "protect_content": "false",
            "disable_notification": "true",
        })

    new_state = {
        "chat_id": chat_id,
        "message_id": result["message_id"],
        "content": text,
        "message": message,
        "checked_at": time.time(),
        "content_policy": "unprotected-v1",
        "pinned": bool(state.get("pinned")) and result["message_id"] == state.get("message_id"),
        "superseded_message_id": state.get("message_id") if migrate else state.get("superseded_message_id"),
    }

    # Save ID before pinning: a failed pin retries without creating another message.
    save_state(new_state)
    if not new_state["pinned"] or chat.get("pinned_message", {}).get("message_id") != new_state["message_id"]:
        telegram("pinChatMessage", {
            "chat_id": chat_id,
            "message_id": new_state["message_id"],
            "disable_notification": "true",
        })
        new_state["pinned"] = True
        save_state(new_state)
        print("Private dashboard pinned silently")
    old_id = new_state.get("superseded_message_id")
    if old_id:
        try:
            telegram("deleteMessage", {"chat_id": chat_id, "message_id": old_id})
        except urllib.error.HTTPError as exc:
            body = json.load(exc)
            if exc.code != 400 or "message to delete not found" not in body.get("description", "").lower():
                raise
        new_state.pop("superseded_message_id", None)
        save_state(new_state)
        print("Superseded protected dashboard removed")

    print("Private dashboard updated")

def main():
    data = json.load(sys.stdin)

    if data.get("schema_version") != 3:
        raise RuntimeError("Unsupported snapshot schema")

    text = render(data)

    if "--send" in sys.argv:
        publish(data, text)
    else:
        print(text)

if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as exc:
        print(f"Telegram HTTP error: {exc.code}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Monitor error: {type(exc).__name__}", file=sys.stderr)
        sys.exit(1)
