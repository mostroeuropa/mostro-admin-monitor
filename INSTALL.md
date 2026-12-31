# Installation Guide

## Requirements

- Linux with systemd
- Python 3.11 or 3.12
- A working Mostro daemon
- Mostro SQLite database
- A dedicated Telegram bot
- Root access for installation

Use a Mostro database that provides the columns selected by the exporters.
The automated suite uses synthetic data. Validate your daemon schema and
CLI responses in staging before deployment.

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

    for file in src/*.py; do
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
        -m 0700 /var/lib/mostro-admin-journal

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
    NOTIFICATION_MODE=detailed

Use `NOTIFICATION_MODE=compact` to shorten the start, escrow lock,
fiat declaration, and escrow release messages. Other notifications keep
their usual detail. See [the example](examples/admin.env.example).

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
    install -o root -g root -m 0640 examples/accounting-exporter.env.example /etc/mostro-accounting/exporter.env
    install -o root -g root -m 0640 examples/accounting-collector.env.example /etc/mostro-accounting/collector.env
    install -m 0644 systemd/mostro-admin-accounting* /etc/systemd/system/

Place `tls.cert` and `accounting.macaroon` in the credentials directory
with ownership `root:mostro-accounting` and mode `0640`. Keep the monitor
out of both the Mostro and accounting groups. The collector's private state
directory is created by systemd. Root must own the environment files.
Set the same IANA timezone in both accounting environment files and in
`/etc/mostro-admin-monitor/monitor.env` for display and calendar boundaries.
Create the latter directory and file as root with modes `0755` and `0644`.
Use `MOSTRO_MONITOR_TIMEZONE=UTC` or another installed IANA timezone.
Set `ACCOUNTING_EUR_ENABLED=0` in the collector environment to keep all
monetary reporting in Lightning units and skip the external quote request. For custom paths, update the matching systemd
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
- **Service timeout.** The collector allows up to 200 seconds for Lightning
  RPCs per run. The count budget and per-call timeout also apply. Keep
  `TimeoutStartSec=250` to allow time for feed processing and publication.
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
in a restricted backup. Stop the monitor, journal and accounting timers and wait for
active services to finish before replacing modules or taking a database copy.
Install the new source and units together, reload systemd, validate the exporter,
then re-enable the timers. Schema 2 accounting feeds require compatible exporter, collector and monitor
versions. Changed source records are reconciled again.

For rollback, stop the same timers, restore the previous modules, units and
matching configuration, and reload systemd. Restore the previous monitor
database only when required for compatibility. Restoring an older queue can
cause previously delivered notifications to be sent again. Keep archived data
private and remove obsolete accounting feeds from the active directories.


## Synthetic staging

Run the [staging procedure](docs/STAGING.md) on a disposable Linux VM with systemd
as PID 1. It uses a generated database, synthetic journal messages and local
transport substitutes. Keep this VM isolated from production services.

### LND CLI response contract

Use `lookupinvoice` with a hex hash. The collector requires a JSON object with
`state=SETTLED`, `r_hash` in hex or base64, `amt_paid_msat`, and a Unix
`settle_date`. For historical invoices, `decodepayreq` must yield a hex
`payment_hash` and `num_msat` (zero for an amountless invoice).
`trackpayment --json` may yield a stream of JSON objects. The last object
must contain `status=SUCCEEDED`, the same hex `payment_hash`, `value_msat`
and `fee_msat`. Integer fields accept decimal strings and JSON integers.
The fixture checks these shapes. Validate the installed client and server
pair in staging before enabling accounting.

## Upgrading durable accounting capture

Back up the application, unit overrides, private feeds and consistent SQLite
copies before upgrading. Pause only the private monitor/accounting/journal
timers and let their current jobs finish. Do not stop or change Mostro or LND.
Install all Python modules together, including `accounting_ledger.py`, and the
updated journal unit. Keep the existing reference key and least-privilege
accounting credential. Run the entire synthetic suite before deployment.

The private accounting input directory must remain owned by the exporter,
setgid to the accounting group, mode 2750. It contains the private
`payout-observations.db` and `journal-refs.json`; these are mode 0640 and must
not be readable by the Telegram monitor or public bridge. The root collector's
journal DB remains private. The journal unit permits writing only its existing
feed and the optional accounting input directory. A missing optional directory
is skipped. For custom paths, set `ACCOUNTING_REFERENCE_FEED` on the journal
service to `journal-refs.json` in the same directory as `ACCOUNTING_INPUT` and
adjust that service's `ReadWritePaths` narrowly. No additional LND permissions
or payment-list API are needed.

Database migrations are additive and automatic. Existing verified accounting
is revalidated when its evidence changes. `completed: false` input records are
capture-only; completed totals and schema-2 summary semantics remain unchanged.
Restart the scoped services, enable their original timers, and verify database
integrity, fresh summaries and delivery receipts over subsequent cycles.

### Explicit historical recovery

Use `tools/backfill_accounting.py --help` from the reviewed checkout. Stop the
private journal, accounting and monitor timers, wait for their jobs to finish,
and make consistent backups first. Supply the initialized private journal DB,
initialized notification DB, reference-key file and explicit journal time bounds
with `--journal-db`, `--queue-db`, `--reference-key`, `--since`, `--until`, and
`--suppress-history`. The tool refuses unrelated databases, prints counts only,
commits historical notification suppression before importing references, and
never resets the normal journal cursor. Do not point it at the Mostro database.
The ordinary collectors then publish and independently verify the recovered
candidates on LND; an absent or ambiguous association remains unresolved.
There is no amount/time heuristic and no fresh Lightning Address invoice.

Do not restore an older notification DB blindly after real delivery: doing so
can erase deduplication evidence. Reconcile receipts before any such rollback.

## LND incident monitoring upgrade

Install all Python modules together, including
`lnd_incidents.py`, `mostro_log_parser.py` and
`journal_notifications.py`.

The monitor creates its incident state table automatically.
The migration is additive and does not require deleting
or rebuilding existing monitor state.

Preserve the existing journal checkpoint and monitor database
during upgrades to avoid replaying historical notifications.

Stop the monitor and journal timers, allow running services
to finish, install the reviewed modules and restart the
timers using the upgrade procedure documented above.

A source rollback does not reverse previously delivered
notifications or committed database transactions.

## Optional operator console

Follow [the isolated trial and systemd instructions](docs/DASHBOARD.md) for versioned installation, configuration, read grants, upgrade and rollback. The dashboard uses its own account and release directory. Install it independently of the monitor. Existing sources work with reduced coverage. Deploy collector and incident tracking extensions only after a separate operational review.

## Optional automatic channel discovery

For granular accounting credentials, use the following RPC permissions:

- `uri:/lnrpc.Lightning/DecodePayReq`
- `uri:/lnrpc.Lightning/LookupInvoice`
- `uri:/routerrpc.Router/TrackPaymentV2`
- `uri:/lnrpc.Lightning/ListChannels` (optional)

Use a dedicated accounting macaroon, separate from Mostro credentials.
Creating or replacing this macaroon requires no LND restart.
Validate the new credentials before switching the accounting service.

Channel discovery supports legacy numeric channel IDs and newer
LND SCIDs. Historical aliases are retained locally.
