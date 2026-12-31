#!/usr/bin/env bash
# Run without sudo from a clean, reviewed checkout. Leave the existing service running.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
python3 -B -m unittest discover
python3 -B tools/audit_release.py
trial=$(mktemp -d)
pid=
cleanup() {
    if [[ -n "$pid" ]]; then
        kill "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    fi
    rm -rf -- "$trial"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
python3 -B -c 'import sys; from tests.test_console import fixture,Path; fixture(Path(sys.argv[1]))' "$trial"
python3 -B - "$trial" <<'PYDATA'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
p = root / "summary.json"
data = json.loads(p.read_text())
for i, row in enumerate(data["trades"].values()):
    row.update(incoming_msat=10000000, outgoing_msat=9900000, lightning={
        "in": [{"channel": 1001, "amount_msat": 10000000, "fee_msat": 0}],
        "out": [{"channel": 1002 + i % 2, "amount_msat": 9900000,
                 "fee_msat": row["routing_msat"]}],
    })
p.write_text(json.dumps(data))
(root / "channel_aliases.json").write_text(json.dumps({"1001":"Demo ingress","1002":"Demo egress A","1003":"Demo egress B"}))
PYDATA
python3 -B src/dashboard.py --summary "$trial/summary.json" --history "$trial/history.db" --port 8766 &
pid=$!
base=http://127.0.0.1:8766
for attempt in {1..30}; do
    kill -0 "$pid"
    if curl --noproxy '*' -fs "$base/?period=lifetime&currency=SATS" > "$trial/home"; then break; fi
    sleep 0.2
done
kill -0 "$pid"
grep -q '3,048.430 sat' "$trial/home"
grep -q 'Demo ingress' "$trial/home"
for name in trades accounting; do
    curl --noproxy '*' -fsS "$base/$name.csv?period=lifetime" > "$trial/$name.csv"
done
python3 -B - "$trial" <<'PY'
import csv
import sys
from pathlib import Path
for name in ("trades", "accounting"):
    with (Path(sys.argv[1]) / (name + ".csv")).open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 60
    if name == "accounting":
        assert sum(int(r["net_msat"]) for r in rows) == 3048430
PY
printf '%s\n' 'Synthetic trial ready on 127.0.0.1:8766. Press Ctrl-C to stop.'
wait "$pid"
