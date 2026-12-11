# Installation Guide

## Requirements

- Linux with systemd
- Python 3.12
- A working Mostro daemon
- Mostro SQLite database
- A dedicated Telegram bot
- Root access for installation

The current release has been tested with Mostro v0.20.4.
Compatibility with other versions is not guaranteed.

No external Python dependencies are required.

## 1. Review the source code

Run the automated test suite before installation:

    python3 -B -m unittest -v

Review the security policy in SECURITY.md.

## 2. Verify the Mostro installation

The default configuration assumes:

    Service: mostro.service
    Service user: mostro
    Service group: mostro
    Database: /opt/mostro/mostro.db

If your deployment differs, review exporter.py,
journal_collector.py, journal_adapter.py and the
provided systemd units before continuing.

Do not change existing Mostro database permissions
to accommodate the monitoring account.

## 3. Create the monitoring account

Run the following commands as root on the target system:

    groupadd --system mostro-monitor

    useradd --system \
        --gid mostro-monitor \
        --home-dir /var/lib/mostro-admin-monitor \
        --no-create-home \
        --shell /usr/sbin/nologin \
        mostro-monitor

Do not add this account to the mostro group.

If the account or group already exists, verify its
configuration instead of recreating it.

## 4. Install application files

From the repository directory, as root:

    install -d -o root -g root -m 0755 \
        /opt/mostro-admin-monitor

    for file in *.py; do
        case "$file" in
            test_*) continue ;;
        esac

        install -o root -g root -m 0644 \
            "$file" /opt/mostro-admin-monitor/
    done

Application files must not be writable by service users.

## 5. Create runtime directories

    install -d -o mostro-monitor -g mostro-monitor \
        -m 0700 /var/lib/mostro-admin-monitor

    install -d -o mostro -g mostro-monitor \
        -m 2750 /var/lib/mostro-admin-export

    install -d -o root -g mostro \
        -m 2700 /var/lib/mostro-admin-journal

    install -d -o root -g mostro \
        -m 2750 /var/lib/mostro-admin-journal-feed

The setgid directories preserve group ownership when
snapshot and journal feed files are replaced atomically.

The monitoring account must not have direct access
to the Mostro database or reference key.

## 6. Generate the reference key

Generate a unique 32-byte key for this installation.

Run as root:

    (
        set -e
        umask 077
        set -C
        head -c 32 /dev/urandom \
            > /opt/mostro-admin-monitor/reference.key
    )

    chown root:mostro \
        /opt/mostro-admin-monitor/reference.key

    chmod 0640 \
        /opt/mostro-admin-monitor/reference.key

Never overwrite an existing reference key during upgrades.
Changing it invalidates existing pseudonymous references.

Keep a secure offline backup.

## 7. Configure Telegram

Create a dedicated bot using Telegram BotFather.

Open a private conversation with the bot and send
the /start command.

Obtain your private Telegram chat ID securely.

Install the configuration templates:

    install -o root -g mostro-monitor -m 0640 \
        examples/telegram.env.example \
        /var/lib/mostro-admin-monitor/telegram.env

    install -o root -g mostro-monitor -m 0640 \
        examples/admin.env.example \
        /var/lib/mostro-admin-monitor/admin.env

Edit telegram.env:

    TELEGRAM_BOT_TOKEN=YOUR_BOT_TOKEN
    TELEGRAM_CHANNEL=0

Edit admin.env:

    TELEGRAM_ADMIN_CHAT_ID=YOUR_PRIVATE_CHAT_ID

Only private Telegram conversations are supported.

Never publish these configuration files.

## 8. Install systemd units

Review all unit files before installation.

    install -o root -g root -m 0644 \
        systemd/*.service /etc/systemd/system/

    install -o root -g root -m 0644 \
        systemd/*.timer /etc/systemd/system/

    systemctl daemon-reload

Validate the installed units:

    systemd-analyze verify \
        mostro-admin-exporter.service \
        mostro-admin-journal.service \
        mostro-admin-monitor.service \
        mostro-admin-journal.timer \
        mostro-admin-monitor.timer

## 9. Initial validation

Verify permissions before starting the monitor:

    runuser -u mostro -- test -r \
        /opt/mostro/mostro.db

    runuser -u mostro -- test -r \
        /opt/mostro-admin-monitor/reference.key

    runuser -u mostro-monitor -- test ! -r \
        /opt/mostro/mostro.db

    runuser -u mostro-monitor -- test ! -r \
        /opt/mostro-admin-monitor/reference.key

All four commands must succeed.

Start the journal collector and exporter:

    systemctl start mostro-admin-journal.service
    systemctl start mostro-admin-exporter.service

Verify snapshot ownership and permissions:

    stat -c '%U:%G %a %n' \
        /var/lib/mostro-admin-export/snapshot.json \
        /var/lib/mostro-admin-journal-feed/journal-events.json

Expected snapshot ownership:

    mostro:mostro-monitor 640

Expected journal feed ownership:

    root:mostro 640

## 10. Dry run

Generate a fresh snapshot and render the dashboard
without sending Telegram messages:

    systemctl start mostro-admin-exporter.service

    runuser -u mostro-monitor -- sh -c \
        'python3 -B /opt/mostro-admin-monitor/runner.py \
        < /var/lib/mostro-admin-export/snapshot.json'

Expected output includes:

    DRY RUN: no messages sent
    DRY RUN: no state modified

The displayed information is sensitive.
Do not publish the output.

## 11. Enable monitoring

After reviewing the privacy implications:

    systemctl enable --now mostro-admin-journal.timer
    systemctl enable --now mostro-admin-monitor.timer

Verify timer status:

    systemctl list-timers 'mostro-admin-*'

Inspect service logs locally:

    journalctl -u mostro-admin-journal.service -n 30
    journalctl -u mostro-admin-exporter.service -n 30
    journalctl -u mostro-admin-monitor.service -n 30

## 12. Disable monitoring

    systemctl disable --now mostro-admin-monitor.timer
    systemctl disable --now mostro-admin-journal.timer

    systemctl stop mostro-admin-monitor.service
    systemctl stop mostro-admin-exporter.service
    systemctl stop mostro-admin-journal.service

This does not require stopping the Mostro daemon.

## Upgrades

Stop the monitoring timers and wait for active monitoring
services to finish before replacing application files.

Back up the monitoring runtime state and reference key
securely.

Run the automated tests for the new version before
deployment.

Never overwrite existing credentials or reference keys.

## Known Limitations

- Experimental early release.
- Generic installation procedure not independently validated.
- Mostro database schema compatibility is version-dependent.
- Telegram bot messages are not end-to-end encrypted.
- Trade metadata remains potentially sensitive.
- Actual Lightning routing costs are not fully reconciled.
- Journal cursor recovery and retention require further work.
- Notification delivery is not guaranteed to be exactly once.

See README.md and SECURITY.md for further information.

## Optional Lightning accounting

Enable accounting only after the baseline monitor works. Install an `lncli`
binary appropriate for the node version at `/usr/local/bin/lncli`. Validate
the read-only command response formats in staging before enabling.
Provision the TLS certificate and a dedicated LND macaroon out of band.
The macaroon must grant exactly these URI permissions:

- `uri:/lnrpc.Lightning/LookupInvoice`
- `uri:/lnrpc.Lightning/DecodePayReq`
- `uri:/routerrpc.Router/TrackPaymentV2`

Run as root:

    groupadd --system mostro-accounting
    useradd --system --gid mostro-accounting --no-create-home \
        --home-dir /var/lib/mostro-accounting --shell /usr/sbin/nologin mostro-accounting
    install -d -o root -g root -m 0755 /etc/mostro-accounting
    install -d -o root -g mostro-accounting -m 0750 /etc/mostro-accounting/credentials
    install -d -o mostro -g mostro-accounting -m 2750 /var/lib/mostro-accounting-input
    install -d -o mostro-accounting -g mostro-monitor -m 2750 /var/lib/mostro-accounting-output
    install -m 0640 examples/accounting-exporter.env.example /etc/mostro-accounting/exporter.env
    install -m 0640 examples/accounting-collector.env.example /etc/mostro-accounting/collector.env
    install -m 0644 systemd/mostro-admin-accounting* /etc/systemd/system/

Place `tls.cert` and `accounting.macaroon` in the credentials directory
with ownership `root:mostro-accounting` and mode `0640`. Keep the monitor
out of both the Mostro and accounting groups. The collector's private state
directory is created by systemd. Root must own the environment files.
Set the same IANA timezone in both environment files for dashboard and
accounting boundaries. For custom paths, update the matching systemd
path restrictions and confirm permissions using the service identities.
The monitor's accounting summary path can be overridden with
`Environment=ACCOUNTING_OUTPUT=/example/path/summary.json`.

    systemd-analyze verify /etc/systemd/system/mostro-admin-accounting*
    systemctl daemon-reload
    systemctl start mostro-admin-accounting.service
    systemctl enable --now mostro-admin-accounting.timer

Check service state and the ownership and modes of the feeds. Avoid printing
the accounting input or raw Lightning command output.

## Troubleshooting

- **Accounting unavailable.** Check the exporter and collector service
  results. Verify schema compatibility in staging, the reference key,
  and directory permissions. The Telegram monitor can run independently.
- **Low reconciliation coverage.** Read the summary's aggregate unresolved
  counts. Confirm clock synchronization and the reference, amount and fee
  columns. Pending or unverifiable trades contribute no verified revenue.
  A fresh cache takes multiple timer runs to reconcile historical orders.
- **Service timeout.** Keep the service timeout above RPC budget multiplied
  by per-call timeout, plus space for SQLite, exporting, and the rate request.
- **Missing EUR values.** Confirm Kraken availability and the clock.
  Verified millisatoshi totals remain visible. The quote lifetime is 15 minutes.
- **Stale feed.** Check timer status, exporter errors and local permissions.
  Stale data is labeled and stale feeds suppress new accounting notifications.
- **Corrupt accounting cache.** Stop the accounting timer and collector,
  quarantine the private database and its sidecars, and restart the timer
  to rebuild verification from the read-only sources. Preserve the monitor's
  separate queue database to retain notification deduplication.

## Upgrade and rollback

In staging, preserve the configuration, reference key and monitor database
in a restricted backup. Stop the monitor and accounting timers and wait for
active services to finish before replacing modules or taking a database copy.
Install the new source and units together, reload systemd, validate the exporter,
then re-enable the timers. Schema 2 accounting feeds require matching exporter,
collector and monitor versions. Older accounting cache rows are ignored and
revalidated under the new schema.

For rollback, stop both timers, restore the previous modules, units and
matching configuration, and reload systemd. Restore the previous monitor
database only when required for compatibility. Restoring an older queue can
cause previously delivered notifications to be sent again. Keep archived data
private and remove obsolete accounting feeds from the active directories.
