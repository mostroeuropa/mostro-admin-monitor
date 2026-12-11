# Changelog

## 0.3.0 release candidate

- Add Detailed and Compact lifecycle notifications and observed completion
  for records with missing official timestamps.
- Add per-trade Lightning reconciliation and a private revenue dashboard.
- Validate LND hashes, amounts, settled timestamps and developer fee records.
- Count each LND call, persist retry position, and defer failed orders with backoff.
- Publish durable sanitized summaries and label timestamped Kraken valuations.
- Add optional accounting systemd units and document the credential boundaries.
- Extend synthetic tests for failure, restart, privacy and accounting scenarios.

## 0.1.0

- Initial private monitor, database export, journal collection and Telegram dashboard.
