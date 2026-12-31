# Mostro Admin Monitor

Mostro Admin Monitor v0.4.0 RC is an independent MostroEuropa project for
operators of a single Mostro P2P node. It uses Python 3.11 or 3.12, Linux
and systemd. The Python application uses the standard library.

- An optional [local operator console](docs/DASHBOARD.md) with a single monthly trade summary, net earnings in sats and fiat, Lightning channel aliases, open disputes and CSV downloads.
- A pinned dashboard and trade notifications in a verified private Telegram chat.
- Detailed and Compact messages for trade milestones, with escrow, payout,
  bond and dispute information sourced from SQLite and allowlisted journal events.
- A persistent delivery queue, trade history and Telegram rate-limit backoff.
- Local trade volume and estimated fees, plus optional read-only Lightning
  reconciliation of escrow, payouts, developer fees and routing costs.
- Coverage counts and verified totals for today, seven calendar days, the
  current month and the lifetime of the exported records.

The Telegram process consumes sanitized feeds. Separate service identities
read the Mostro database, collect the journal, and access Lightning. HMAC-based
trade references are pseudonyms. Trade amounts, currencies and timestamps
remain sensitive, and Telegram bot conversations lack end-to-end encryption.

## Install and test

Follow the [installation guide](INSTALL.md), including the synthetic staging
procedure. Run the test suite with `python3 -B -m unittest discover -v`.
See [architecture](docs/ARCHITECTURE.md), [security](SECURITY.md) and
[changes](CHANGELOG.md). The project is available under the [MIT license](LICENSE).

## Notification format

Set `NOTIFICATION_MODE=detailed` in `admin.env` for full trade details
(the default). Use `NOTIFICATION_MODE=compact` for shorter start, escrow
lock, fiat declaration and escrow release notifications. Completion, alerts
and verified accounting retain their normal detail in both modes.

## Accounting scope

Verified net revenue subtracts the payout, developer fees and outgoing Lightning
routing fees from the settled escrow. Infrastructure costs and taxes are outside
the calculation. Optional EUR amounts use a recent Kraken BTC/EUR quote, so
they reflect current value. Historical payments without verifiable references,
pending payments and unsupported settlement methods can reduce coverage.

Validate the Mostro schema and the installed `lncli` against the response
contract in staging. Journal cursor failures require operator intervention.
Delivered queue entries are pruned after seven days. Trade history and journal
state require local retention planning. A crash between Telegram delivery and
local acknowledgement can resend a notification.

Report issues using synthetic inputs. Keep production logs, snapshots,
invoices, payment hashes and credentials private.

## Durable accounting references

Accounting preserves observed payout markers and exact order-linked journal
references in private SQLite ledgers. Lightning Address trades can reconcile
after their operational marker disappears, without requesting a new invoice.
Only independently verified LND success is counted; failed retries, unknown
states and ambiguous associations are excluded. Accounting notifications have
persistent claims and Telegram receipts rather than blind resend after a crash.
See [ARCHITECTURE](docs/ARCHITECTURE.md), [INSTALL](INSTALL.md) and [SECURITY](SECURITY.md).
All regression fixtures are generated synthetic data; no deployment snapshots
or operator-specific recovery exceptions are included.

## LND incident monitoring

The journal monitor correlates recognized Mostro connectivity
and chain synchronization messages into persistent incidents.

- Warning notifications report observed connectivity or
  synchronization problems.
- Skipped bond payouts, developer fee cycles and failed
  payment retries are counted within the current incident.
- A critical notification requires additional degradation
  evidence at least 180 seconds after the incident started.
- Recovery requires an explicit chain synchronization
  recovery message from Mostro.
- Incident state survives monitor restarts through SQLite.

A successful GetInfo response alone does not establish chain
synchronization. Silence is not treated as recovery.

After a gap of at least 900 seconds between observed events,
new degradation evidence starts a separate incident without
asserting that the previous incident recovered.

This feature uses the existing sanitized journal feed.
It requires no additional LND RPC permissions.

## Automatic Lightning channel aliases

Channel aliases are refreshed automatically by the accounting
collector. No manual mapping or additional service is required.
Previously discovered aliases are retained for historical trades.

The optional `/lnrpc.Lightning/ListChannels` permission enables
automatic discovery. Accounting remains operational without it.
