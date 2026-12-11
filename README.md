# Mostro Admin Monitor

Privacy-focused Telegram administration and trade monitoring
for Mostro P2P node operators.

**Version:** 0.1.0
**Status:** Early release
**Tested with:** Mostro v0.20.4, Python 3.12, Linux/systemd

This is an independent community project, not an official
Mostro component.

## Features

- Private Telegram administration dashboard.
- Detailed trade lifecycle notifications.
- Escrow, settlement and payout monitoring.
- Bond and dispute information.
- Payout failure, retry and delay alerts.
- Persistent notification queue and trade history.
- Incremental systemd journal collection.
- Local trading volume and estimated fee statistics.
- Telegram rate-limit handling.
- Pseudonymous order references using HMAC-SHA256.
- Read-only access to the Mostro SQLite database.
- No third-party Python dependencies.

## Architecture

    Mostro SQLite --> Read-only exporter --> Sanitized snapshot
                                                    |
    Mostro journal --> Journal collector --> Event feed
                                                    |
                                         Private monitor
                                                    |
                                           Telegram admin

The exporter runs under the Mostro service account.
The Telegram monitor uses a separate restricted account.
The journal collector runs as root under systemd restrictions.

The Telegram monitor does not require access to the Mostro
database, Nostr private keys or Lightning macaroons.

## Installation

See [INSTALL.md](INSTALL.md).

Review the code and service permissions before installing.
Do not install over an existing production monitor.

## Testing

    python3 -B -m unittest -v

The initial implementation passed 129 automated tests
and was deployed successfully on a live Mostro node.

## Privacy and security

Only use a verified private Telegram chat.
A dedicated Telegram bot is recommended.

Order identifiers are pseudonymized, not fully anonymized.
Trade amounts, currencies and timestamps remain sensitive.
Telegram bot messages are not end-to-end encrypted.

Never publish runtime databases, snapshots, credentials,
reference keys or journal feeds.

## Current limitations

- Actual Lightning routing costs are not reconciled.
- Fee totals are estimates, not audited net revenue.
- Cashu and alternative settlement accounting require
  additional validation.
- Multi-node market intelligence is not implemented.
- Automatic journal cursor recovery after rotation is
  not implemented.
- Historical storage does not yet have automatic retention.
- Notification delivery is not exactly-once.
- Compatibility with other Mostro versions is unverified.
- Generic installation instructions require independent testing.

## Roadmap

- Read-only Lightning accounting reconciliation.
- Actual routing fee and payout analytics.
- Multi-node public market intelligence.
- Journal recovery and retention policies.
- Extended compatibility and integration testing.

## Contributions

Issues, security reviews, tests and pull requests are welcome.
Never include sensitive production data in issue reports.

## v0.3.0 release candidate

Mostro Admin Monitor is an independent MostroEuropa project. It provides
a private Telegram dashboard, Detailed and Compact trade notifications,
transaction timelines, escrow, payout, bond and dispute status, and optional
Lightning accounting. Use only a private Telegram destination whose members
are authorized to see order and revenue information.

The accounting collector independently reconciles completed trades against
the escrow invoice and recorded outgoing payments. The dashboard distinguishes
Mostro-derived estimates from verified Lightning totals and reports coverage.
Net revenue is gross escrow minus payout, developer fees and routing costs,
before infrastructure costs and taxes. Optional EUR conversions use a
timestamped Kraken BTC/EUR quote sampled around collection time. They are
current valuations of satoshi totals, independent of the trade date.

See [installation](INSTALL.md), [security](SECURITY.md),
[architecture](ARCHITECTURE.md), and [changes](CHANGELOG.md).
