"""Synthetic systemd staging fixtures with local transport substitutes."""

from contextlib import closing
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
import runpy
import sqlite3
import sys
import time
import urllib.request
from uuid import UUID

ROOT = Path("/opt/mostro-admin-monitor")
DATABASE = Path("/opt/mostro/mostro.db")
ORDER = UUID(int=1)


def hex_hash(value):
    return f"{value:064x}"


def create_fixture():
    sys.path.insert(0, str(ROOT / "src" if (ROOT / "src").is_dir() else ROOT))
    from trade_details import BOND_FIELDS, ORDER_FIELDS

    with closing(sqlite3.connect(DATABASE)) as db, db:
        db.execute("CREATE TABLE orders (id BLOB, " + ", ".join(ORDER_FIELDS)
                   + ", hash, buyer_invoice, payout_payment_hash, dev_fee_payment_hash)")
        db.execute("CREATE TABLE bonds (order_id BLOB, child_order_id BLOB, "
                   + ", ".join(BOND_FIELDS) + ")")
        db.execute("CREATE TABLE disputes (id BLOB, order_id BLOB, status, "
                   "order_previous_status, created_at, taken_at)")
        db.execute("""
            INSERT INTO orders (id, kind, status, fiat_code, fiat_amount, amount, fee,
                dev_fee, dev_fee_paid, hash, payout_payment_hash)
            VALUES (?, 'sell', 'active', 'EUR', 10, 1000, 25, 0, 0, ?, ?)
        """, (ORDER.bytes, hex_hash(4), hex_hash(5)))


def complete_fixture():
    with closing(sqlite3.connect(DATABASE)) as db, db:
        db.execute("UPDATE orders SET status='success', hold_settled_at=?", (int(time.time()),))


def mock_lnd():
    operation, payment = sys.argv[-2:]
    if operation == "lookupinvoice" and payment == hex_hash(4):
        result = dict(state="SETTLED", r_hash=payment, amt_paid_msat="1025000",
                      settle_date=str(int(time.time()) - 5))
    elif operation == "--json" and sys.argv[-3] == "trackpayment" and payment == hex_hash(5):
        result = dict(status="SUCCEEDED", payment_hash=payment, value_msat="975000", fee_msat="3")
    else:
        raise SystemExit("Unexpected synthetic Lightning request")
    print(json.dumps(result))


def mock_monitor():
    # Only the HTTP transport is replaced. The application verifies the chat,
    # renders the dashboard, and reads and writes its real local state.
    def telegram(request, **_):
        method = request.full_url.rsplit("/", 1)[-1]
        if method == "getChat":
            result = dict(id=42, type="private")
        elif method in {"editMessageText", "sendMessage"}:
            result = dict(message_id=1)
        elif method in {"pinChatMessage", "deleteMessage"}:
            result = True
        else:
            raise RuntimeError("Unexpected synthetic Telegram request")
        return BytesIO(json.dumps(dict(ok=True, result=result)).encode())

    urllib.request.urlopen = telegram
    sys.path.insert(0, str(ROOT / "src" if (ROOT / "src").is_dir() else ROOT))
    sys.argv = ["runner.py", "--send"]
    runpy.run_path(str(ROOT / "runner.py"), run_name="__main__")


if __name__ == "__main__":
    actions = {
        "create": create_fixture,
        "complete": complete_fixture,
        "journal": lambda: print(
            f"{datetime.now(timezone.utc).isoformat()} INFO mostrod::util: "
            f"Released: Order Id {ORDER}: hold invoice settled"
        ),
        "monitor": mock_monitor,
        "lnd": mock_lnd,
    }
    actions[sys.argv[1]]()
