#!/usr/bin/env bash
# Run as root from the checkout on a clean, disposable systemd VM.
set -euo pipefail
test "$(id -u)" = 0
test "$(cat /proc/1/comm)" = systemd
systemctl is-active --quiet systemd-journald

app=/opt/mostro-admin-monitor
monitor=/var/lib/mostro-admin-monitor
snapshot=/var/lib/mostro-admin-export/snapshot.json
journal=/var/lib/mostro-admin-journal-feed/journal-events.json
accounting_input=/var/lib/mostro-accounting-input/orders.json
accounting_output=/var/lib/mostro-accounting-output/summary.json
accounting_config=/etc/mostro-accounting
fixture=$app/staging_fixture.py
units=/etc/systemd/system
python=/usr/bin/python3
backup=$(mktemp -d)
trap 'rm -rf -- "$backup"' EXIT

create_user() {
    groupadd --system "$1"
    useradd --system --gid "$1" --no-create-home --shell /usr/sbin/nologin "$1"
}

install_app() {
    install -d -o root -g root -m 0755 "$app"
    for file in src/*.py; do
        case "$file" in test_*) continue ;; esac
        install -o root -g root -m 0644 "$file" "$app/"
    done
    install -o root -g root -m 0644 tools/staging_fixture.py "$app/"
    install -o root -g root -m 0644 systemd/*.service systemd/*.timer "$units/"
}

owner_mode() {
    test "$(stat -c '%U:%G %a' "$1")" = "$2"
}

create_user mostro
create_user mostro-monitor
install_app
install -d -o root -g mostro -m 0750 /opt/mostro
install -d -o mostro-monitor -g mostro-monitor -m 0700 "$monitor"
install -d -o mostro -g mostro-monitor -m 2750 "${snapshot%/*}"
install -d -o root -g mostro -m 0700 /var/lib/mostro-admin-journal
install -d -o root -g mostro -m 2750 "${journal%/*}"
(umask 077; set -C; head -c 32 /dev/urandom > "$app/reference.key")
chown root:mostro "$app/reference.key"
chmod 0640 "$app/reference.key"
"$python" -B "$fixture" create
chown mostro:mostro /opt/mostro/mostro.db
chmod 0600 /opt/mostro/mostro.db
install -o mostro -g mostro -m 0600 /dev/null /opt/mostro/nostr.key
install -o root -g mostro-monitor -m 0640 examples/telegram.env.example "$monitor/telegram.env"
install -o root -g mostro-monitor -m 0640 examples/admin.env.example "$monitor/admin.env"
sed -i 's/REPLACE_WITH_PRIVATE_CHAT_ID/42/; s/^NOTIFICATION_MODE=.*/NOTIFICATION_MODE=compact/' "$monitor/admin.env"

cat > "$units/mostro.service" <<'UNIT'
[Service]
Type=oneshot
RemainAfterExit=yes
User=mostro
Group=mostro
ExecStart=/usr/bin/python3 -B /opt/mostro-admin-monitor/staging_fixture.py journal
UNIT
install -d "$units/mostro-admin-monitor.service.d"
cat > "$units/mostro-admin-monitor.service.d/staging.conf" <<'UNIT'
[Service]
ExecStart=
ExecStart=/usr/bin/python3 -B /opt/mostro-admin-monitor/staging_fixture.py monitor
PrivateNetwork=yes
UNIT
systemctl daemon-reload
systemctl start mostro.service
journalctl --sync
systemctl start mostro-admin-journal.service
systemctl start mostro-admin-exporter.service
runuser -u mostro-monitor -- "$python" -B "$app/runner.py" < "$snapshot" > "$backup/dry-run"
grep -q 'DRY RUN: no state modified' "$backup/dry-run"
test ! -e "$monitor/admin_events.db"
systemctl start mostro-admin-monitor.service
test -s "$monitor/admin_state.json"
test ! -e "$accounting_output"
"$python" -c 'import json,sys; assert any(e["event"] == "escrow_settled" for e in json.load(open(sys.argv[1]))["journal_events"])' "$snapshot"

owner_mode "$app" 'root:root 755'
owner_mode "$monitor" 'mostro-monitor:mostro-monitor 700'
owner_mode /var/lib/mostro-admin-journal 'root:mostro 700'
owner_mode "${snapshot%/*}" 'mostro:mostro-monitor 2750'
owner_mode "${journal%/*}" 'root:mostro 2750'
owner_mode "$snapshot" 'mostro:mostro-monitor 640'
owner_mode "$journal" 'root:mostro 640'
runuser -u mostro -- test -r /opt/mostro/mostro.db
runuser -u mostro -- test -r "$app/reference.key"
runuser -u mostro -- test -r "$journal"
runuser -u mostro-monitor -- test -r "$snapshot"
for path in /opt/mostro/mostro.db /opt/mostro/nostr.key "$app/reference.key" "$journal"; do
    runuser -u mostro-monitor -- test ! -r "$path"
done
runuser -u nobody -- test ! -r "$snapshot"

create_user mostro-accounting
install -d -o root -g root -m 0755 "$accounting_config"
install -d -o root -g mostro-accounting -m 0750 "$accounting_config/credentials"
install -d -o mostro -g mostro-accounting -m 2750 "${accounting_input%/*}"
install -d -o mostro-accounting -g mostro-monitor -m 2750 "${accounting_output%/*}"
for name in exporter collector; do
    install -o root -g root -m 0640 "examples/accounting-$name.env.example" "$accounting_config/$name.env"
done
for name in tls.cert accounting.macaroon; do
    install -o root -g mostro-accounting -m 0640 /dev/null "$accounting_config/credentials/$name"
done
cat > /usr/local/bin/mostro-staging-lncli <<'SH'
#!/bin/sh
exec /usr/bin/python3 -B /opt/mostro-admin-monitor/staging_fixture.py lnd "$@"
SH
chmod 0755 /usr/local/bin/mostro-staging-lncli
sed -i 's|^LND_CLI=.*|LND_CLI=/usr/local/bin/mostro-staging-lncli|; s/^ACCOUNTING_EUR_ENABLED=.*/ACCOUNTING_EUR_ENABLED=0/' "$accounting_config/collector.env"
install -d "$units/mostro-admin-accounting.service.d"
printf '[Service]\nPrivateNetwork=yes\n' > "$units/mostro-admin-accounting.service.d/staging.conf"
systemctl daemon-reload
"$python" -B "$fixture" complete
systemctl start mostro-admin-accounting.service
systemctl start mostro-admin-monitor.service

owner_mode /var/lib/mostro-accounting 'mostro-accounting:mostro-accounting 700'
owner_mode "${accounting_input%/*}" 'mostro:mostro-accounting 2750'
owner_mode "${accounting_output%/*}" 'mostro-accounting:mostro-monitor 2750'
owner_mode "$accounting_input" 'mostro:mostro-accounting 640'
owner_mode "$accounting_output" 'mostro-accounting:mostro-monitor 640'
runuser -u mostro-accounting -- test -r "$accounting_input"
runuser -u mostro-accounting -- test -r "$accounting_config/credentials/accounting.macaroon"
runuser -u mostro-monitor -- test -r "$accounting_output"
runuser -u mostro-monitor -- test ! -r "$accounting_input"
runuser -u mostro-monitor -- test ! -r "$accounting_config/credentials/accounting.macaroon"
runuser -u nobody -- test ! -r "$accounting_output"

timers=(mostro-admin-{journal,monitor,accounting}.timer)
systemctl enable --now "${timers[@]}"
wait_for_timers() {
    for _ in {1..50}; do
        local ran=0
        for timer in "${timers[@]}"; do
            systemctl is-active --quiet "$timer"
            if [[ $(systemctl show -p LastTriggerUSecMonotonic --value "$timer") != 0 ]]; then
                ((ran+=1))
            fi
        done
        if ((ran == ${#timers[@]})); then return 0; fi
        sleep 2
    done
    return 1
}
wait_for_timers
systemctl list-timers 'mostro-admin-*'
systemctl disable --now "${timers[@]}"

verify_state() {
    for service in journal exporter accounting-exporter accounting monitor; do
        test "$(systemctl show -p Result --value "mostro-admin-$service.service")" = success
    done
    "$python" -B - "$accounting_output" "$monitor/admin_events.db" <<'PY'
import json
import sqlite3
import sys

with open(sys.argv[1]) as stream:
    data = json.load(stream)
assert data["reconciled"] == 1
assert data["rate"] is None
assert data["periods"]["lifetime"]["net_msat"] == 49997
with sqlite3.connect("file:" + sys.argv[2] + "?mode=ro", uri=True) as db:
    delivered = [json.loads(row[0]) for row in db.execute(
        "SELECT payload FROM notifications WHERE delivered_at IS NOT NULL")]
assert sum(e["event"] == "accounting_reconciled" for e in delivered) == 1
PY
}

restart_units() {
    systemctl restart mostro-admin-journal.service
    systemctl restart mostro-admin-accounting.service
    systemctl restart mostro-admin-monitor.service
    verify_state
}

restart_units
cp -p "$app/runner.py" "$backup/runner.py"
sha256sum "$app/reference.key" > "$backup/reference.sha256"
cp -p "$backup/runner.py" "$backup/upgrade.py"
printf '\n# Synthetic upgrade rehearsal\n' >> "$backup/upgrade.py"
install -o root -g root -m 0644 "$backup/upgrade.py" "$app/runner.py"
cmp -s "$backup/upgrade.py" "$app/runner.py"
systemctl daemon-reload
restart_units
install -o root -g root -m 0644 "$backup/runner.py" "$app/runner.py"
cmp -s "$backup/runner.py" "$app/runner.py"
systemctl daemon-reload
restart_units
sha256sum --check "$backup/reference.sha256"

# Stage the console against isolated synthetic files with no operational grants.
create_user mostro-dashboard
console=/opt/mostro-dashboard/current
inputs=/var/lib/mostro-dashboard-test
install -d -m 0755 "$console"
install -d -m 0750 -g mostro-dashboard "$inputs"
install -m 0644 src/dashboard.py src/accounting.py src/trade_details.py src/payment_methods.py static/style.css static/prefs.js static/mark.svg "$console/"
install -m 0440 -g mostro-dashboard "$accounting_output" "$inputs/summary.json"
install -m 0440 -g mostro-dashboard "$monitor/admin_events.db" "$inputs/history.db"
printf 'SUMMARY=%s/summary.json\nHISTORY=%s/history.db\n' "$inputs" "$inputs" >/etc/mostro-dashboard.env
for path in "$app/reference.key" /opt/mostro/mostro.db "$monitor/admin_events.db" "$accounting_input"; do
    runuser -u mostro-dashboard -- test ! -r "$path"
done
runuser -u mostro-dashboard -- test ! -w "$inputs/history.db"
sha256sum "$inputs"/* > "$backup/dashboard.sha256"
systemctl start mostro-admin-dashboard
base=http://127.0.0.1:8765
curl --noproxy '*' --retry 6 --retry-connrefused -fsS "$base/?period=lifetime&currency=SATS" > "$backup/home"
grep -q '49.997 sat' "$backup/home"
curl --noproxy '*' -fsS "$base/accounting.csv?period=lifetime" | grep -q '49997'
curl --noproxy '*' -fsS "$base/trades.csv?period=lifetime" | grep -q 'Reference'
systemctl stop mostro-admin-dashboard
sha256sum --check "$backup/dashboard.sha256"
echo "Synthetic systemd staging passed"
