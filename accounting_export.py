import json
import os
import sqlite3
import tempfile
from pathlib import Path
from datetime import datetime, timezone
from exporter import reference

TARGET = Path("/var/lib/mostro-accounting-input/orders.json")

def main():
    key = Path(
        "/opt/mostro-admin-monitor/reference.key"
    ).read_bytes()

    if len(key) != 32:
        raise RuntimeError("Invalid reference key")

    with sqlite3.connect(
        "file:/opt/mostro/mostro.db?mode=ro",
        uri=True, timeout=5
    ) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT id, hash, buyer_invoice,
                   payout_payment_hash,
                   dev_fee_payment_hash,
                   dev_fee, dev_fee_paid
            FROM orders
            WHERE status IN ('success','completed-by-admin')
        """).fetchall()

    orders = []

    for row in rows:
        invoice = (row["buyer_invoice"] or "").strip()

        if invoice.lower().startswith("lightning:"):
            invoice = invoice[10:]

        orders.append({
            "ref": reference(key, b"order", row["id"]),
            "escrow": row["hash"],
            "invoice": invoice if invoice.lower().startswith("lnbc") else None,
            "payout": row["payout_payment_hash"],
            "developer": row["dev_fee_payment_hash"],
            "dev_fee": row["dev_fee"],
            "dev_paid": row["dev_fee_paid"],
        })

    fd, name = tempfile.mkstemp(dir=TARGET.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump({
                "schema": 1,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "orders": orders
            }, f)
            os.fchmod(f.fileno(), 0o640)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, TARGET)
    finally:
        Path(name).unlink(missing_ok=True)

    print("Accounting export: OK;", len(orders), "orders")

if __name__ == "__main__":
    main()
