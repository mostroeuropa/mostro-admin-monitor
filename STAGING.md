# Synthetic systemd staging

Start with a disposable Debian or Ubuntu VM with Python 3.11 or 3.12 at
`/usr/bin/python3`, systemd as PID 1 and a running system journal. Work as root
from a checkout of the candidate. Keep the VM off production networks. The
exercise uses the default paths and creates test-only service identities.
The only pre-existing inputs are the OS and the checkout.

Run the automated rehearsal with `sudo bash tools/check_systemd.sh`.
It follows the sequence below and leaves the installed fixture units and state
available for inspection. GitHub Actions runs it on a fresh hosted VM.

## Prepare the synthetic Mostro installation

```sh
set -eu
test "$(cat /proc/1/comm)" = systemd
systemctl is-active --quiet systemd-journald
groupadd --system mostro
useradd --system --gid mostro --no-create-home --shell /usr/sbin/nologin mostro
install -d -o root -g mostro -m 0750 /opt/mostro
install -d -o root -g root -m 0755 /opt/mostro-admin-monitor
install -m 0644 tools/staging_fixture.py /opt/mostro-admin-monitor/
cat >/etc/systemd/system/mostro.service <<'UNIT'
[Service]
Type=oneshot
RemainAfterExit=yes
User=mostro
Group=mostro
ExecStart=/usr/bin/python3 -B /opt/mostro-admin-monitor/staging_fixture.py journal
UNIT
systemctl daemon-reload
systemctl start mostro.service
```

Follow steps 1–6 of [the installation guide](INSTALL.md). Then create the
database and a dummy private key for the access checks.

```sh
/usr/bin/python3 -B /opt/mostro-admin-monitor/staging_fixture.py create
chown mostro:mostro /opt/mostro/mostro.db
chmod 0600 /opt/mostro/mostro.db
install -o mostro -g mostro -m 0600 /dev/null /opt/mostro/nostr.key
```

In step 7, install the example files and use the placeholder token and chat
ID `42`. Install all units in step 8. Before starting the monitor, install
this staging override. It replaces Telegram transport inside the Python
process and isolates the service from external networking.

```sh
install -d /etc/systemd/system/mostro-admin-monitor.service.d
cat >/etc/systemd/system/mostro-admin-monitor.service.d/staging.conf <<'UNIT'
[Service]
ExecStart=
ExecStart=/usr/bin/python3 -B /opt/mostro-admin-monitor/staging_fixture.py monitor
PrivateNetwork=yes
UNIT
systemctl daemon-reload
```

Follow steps 9–11. Confirm a journal event reached the sanitized snapshot and
the dashboard state was saved with accounting disabled.

```sh
systemctl start mostro-admin-monitor.service
test -s /var/lib/mostro-admin-monitor/admin_state.json
/usr/bin/python3 - <<'PY'
import json
from pathlib import Path
p = Path("/var/lib/mostro-admin-export/snapshot.json")
assert any(e["event"] == "escrow_settled" for e in json.loads(p.read_text())["journal_events"])
PY
runuser -u mostro-monitor -- test -r /var/lib/mostro-admin-export/snapshot.json
runuser -u mostro-monitor -- test ! -r /var/lib/mostro-admin-journal-feed/journal-events.json
runuser -u mostro-monitor -- test ! -r /opt/mostro/nostr.key
runuser -u nobody -- test ! -r /var/lib/mostro-admin-export/snapshot.json
```

## Enable synthetic accounting

Follow the optional accounting installation instructions up to the first
service start. Install empty fixture credentials and the mock client, then
disable EUR quotes and isolate the collector network.

```sh
for name in accounting.macaroon tls.cert; do
    install -o root -g mostro-accounting -m 0640 /dev/null "/etc/mostro-accounting/credentials/$name"
done
cat >/usr/local/bin/mostro-staging-lncli <<'SH'
#!/bin/sh
exec /usr/bin/python3 -B /opt/mostro-admin-monitor/staging_fixture.py lnd "$@"
SH
chmod 0755 /usr/local/bin/mostro-staging-lncli
sed -i 's|^LND_CLI=.*|LND_CLI=/usr/local/bin/mostro-staging-lncli|; s/^ACCOUNTING_EUR_ENABLED=.*/ACCOUNTING_EUR_ENABLED=0/' /etc/mostro-accounting/collector.env
install -d /etc/systemd/system/mostro-admin-accounting.service.d
printf '[Service]\nPrivateNetwork=yes\n' >/etc/systemd/system/mostro-admin-accounting.service.d/staging.conf
systemctl daemon-reload
/usr/bin/python3 -B /opt/mostro-admin-monitor/staging_fixture.py complete
systemctl start mostro-admin-accounting.service
systemctl enable --now mostro-admin-accounting.timer
systemctl start mostro-admin-monitor.service
```

Check that all three timers are active and recur, and that all five oneshot
services exit successfully.

```sh
for name in journal monitor accounting; do
    systemctl is-active --quiet "mostro-admin-${name}.timer"
done
for name in journal exporter accounting-exporter accounting monitor; do
    test "$(systemctl show -p Result --value "mostro-admin-${name}.service")" = success
done
systemctl list-timers 'mostro-admin-*'
for path in /var/lib/mostro-admin-{monitor,export,journal,journal-feed} /var/lib/mostro-accounting{,-input,-output}; do
    stat -c '%U:%G %a %n' "$path"
done
runuser -u mostro -- test -r /var/lib/mostro-admin-journal-feed/journal-events.json
runuser -u mostro-accounting -- test -r /var/lib/mostro-accounting-input/orders.json
runuser -u mostro-monitor -- test -r /var/lib/mostro-accounting-output/summary.json
runuser -u mostro-monitor -- test ! -r /var/lib/mostro-accounting-input/orders.json
runuser -u mostro-monitor -- test ! -r /etc/mostro-accounting/credentials/accounting.macaroon
runuser -u nobody -- test ! -r /var/lib/mostro-accounting-output/summary.json
```

Record the ownership and modes. Expect the journal state to be
`root:mostro 700`, monitor state `mostro-monitor:mostro-monitor 700`, and
collector state `mostro-accounting:mostro-accounting 700`. Feed directories
use mode `2750` and the JSON files use `0640`. Their group is the intended
reader group. Repeat the database and reference-key checks from step 9.

## Restart, upgrade and rollback

Stop the three timers before testing persistent state. Confirm the synthetic
trade reconciled with net revenue of 49,997 msat and that there is one
delivered accounting notification.

```sh
systemctl stop mostro-admin-{monitor,journal,accounting}.timer
systemctl restart mostro-admin-{journal,accounting,monitor}.service
/usr/bin/python3 - <<'PY'
from contextlib import closing
import json
from pathlib import Path
import sqlite3

summary = json.loads(Path("/var/lib/mostro-accounting-output/summary.json").read_text())
assert summary["reconciled"] == 1
assert summary["periods"]["lifetime"]["net_msat"] == 49997
db_path = Path("/var/lib/mostro-admin-monitor/admin_events.db")
with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
    delivered = [json.loads(row[0]) for row in db.execute(
        "SELECT payload FROM notifications WHERE delivered_at IS NOT NULL"
    )]
assert sum(e["event"] == "accounting_reconciled" for e in delivered) == 1
PY
```

Use the upgrade and rollback steps in INSTALL.md with two local checkouts
of compatible versions. For an RC rebuild rehearsal, take two copies of the
candidate and add a harmless comment to the second copy's `runner.py`.
Install each version in turn, verify its installed checksum, reload systemd,
and repeat the fixture assertions. Check that the reference-key file and
persisted state survive. For rollback, restore the first copy and verify its
original checksum. This rehearsal tests the replacement and restoration
mechanics. Migration across different schemas requires the actual two builds.
