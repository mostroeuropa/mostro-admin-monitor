from contextlib import closing
import os
import sqlite3
import re
from pathlib import Path
from datetime import datetime, timezone
from exporter import reference
from accounting import atomic_json

TARGET = Path(os.getenv("ACCOUNTING_INPUT", "/var/lib/mostro-accounting-input/orders.json"))

def main():
    key = Path(
        os.getenv("MOSTRO_REFERENCE_KEY", "/opt/mostro-admin-monitor/reference.key")
    ).read_bytes()

    if len(key) != 32:
        raise RuntimeError("Invalid reference key")

    database = Path(os.getenv("MOSTRO_DB", "/opt/mostro/mostro.db")).resolve()
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT id, hash, buyer_invoice,
                   payout_payment_hash,
                   dev_fee_payment_hash,
                   amount, fee, dev_fee, dev_fee_paid, status
            FROM orders
            WHERE status NOT IN ('canceled','canceled-by-admin','cooperatively-canceled','expired')
        """).fetchall()

    orders = []

    for row in rows:
        invoice = row["buyer_invoice"]
        invoice = invoice.strip() if isinstance(invoice, str) else ""

        if invoice.lower().startswith("lightning:"):
            invoice = invoice[10:]

        orders.append({
            **({"disputed": True} if row["status"] == "dispute" else {}),
            "ref": reference(key, b"order", row["id"]),
            "escrow": row["hash"],
            "invoice": invoice if invoice.lower().startswith("lnbc") else None,
            "payout": row["payout_payment_hash"],
            "developer": row["dev_fee_payment_hash"],
            "amount": row["amount"],
            "fee": row["fee"],
            "dev_fee": row["dev_fee"],
            "dev_paid": row["dev_fee_paid"],
            "completed": row["status"] in ("success", "completed-by-admin"),
        })

    observations=TARGET.parent / "payout-observations.db"
    with closing(sqlite3.connect(observations)) as ledger, ledger:
        ledger.execute("CREATE TABLE IF NOT EXISTS observed_payouts(ref TEXT NOT NULL,payment_hash TEXT NOT NULL,PRIMARY KEY(ref,payment_hash))")
        for order in orders:
            h=order.get("payout")
            if isinstance(h,str) and re.fullmatch(r"[0-9a-fA-F]{64}",h):
                ledger.execute("INSERT OR IGNORE INTO observed_payouts VALUES(?,?)",(order["ref"],h.lower()))
    os.chmod(observations,0o640)

    atomic_json(TARGET, {
        "schema": 2,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "orders": orders,
    })

    print("Accounting export: OK;", len(orders), "orders")

if __name__ == "__main__":
    try:
        main()
    except (OSError, sqlite3.Error, ValueError, TypeError, RuntimeError):
        raise SystemExit("Accounting export failed; check database and configuration") from None
