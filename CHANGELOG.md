# Changelog

## v0.4.1 - Repository Cleanup

- Organize application modules under `src/`.
- Move frontend assets into `static/`.
- Consolidate automated tests under `tests/`.
- Organize technical documentation under `docs/`.
- Update installation and staging scripts.
- Preserve existing installed service paths.
- Clarify automatic Lightning channel alias discovery.
- Preserve v0.4.0 financial dashboard functionality.


## 0.4.0 RC · Unreleased

- Add a loopback console with nine views, persistent preferences, current spot valuations and filtered CSV reports.
- Preserve legacy aggregates and distinguish order volume from verified settlement revenue.
- Add optional balanced Lightning shard evidence and open invoice observations within the existing RPC budget.
- Archive incident state and close RPC-only incidents on explicit GetInfo recovery while preserving synchronization warnings.
- Include a dedicated systemd unit and synthetic HTTP and collector regression tests.

## 0.3.1 - 2026-12-15

### Fixed

- Prevent false persistent LND degradation alerts across recovered incidents.
- Recognize explicit chain synchronization failures.
- Recognize successful Mostro health events as recovery evidence.
- Suppress transient incidents recovered within 60 seconds when no payment cycles were skipped.
- Preserve warnings for skipped payment cycles and escalation on repeated degradation.
- Add eight regression tests covering LND incident handling.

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

### v0.3.0 review updates

- Preserve the release candidate's strict amount/hash checks, zero developer
  fee support, integer accounting, elapsed/RPC budgets, fair persisted retries,
  stale-quote rejection, timezone-aware periods and live startup baseline.
- Capture private payout observations and terminal journal evidence durably;
  recover Lightning Address payouts without resolving new invoices.
- Verify exactly one successful candidate and reject conflicting ownership;
  retain failed candidates without treating them as successful payments.
- Add durable accounting delivery claims, receipts, historical suppression and
  uncertainty handling that does not starve other alerts.
- Add the 23 synthetic production-regression equivalents to the full RC suite.
- Provide an explicit, private-only historical backfill tool; never backfill
  accounting notifications silently.
