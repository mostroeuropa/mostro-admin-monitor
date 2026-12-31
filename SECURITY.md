# Security Policy

## Supported Versions

| Version | Status |
|---------|--------|
| 0.4.0 RC | Pre-release testing only |
| 0.3.1 | Current supported release |
| 0.1.x | Historical preview |

## Security Architecture

Mostro Admin Monitor is designed around privilege separation
and data minimization.

- Read-only access to the Mostro SQLite database.
- Separate restricted monitoring service account.
- HMAC-SHA256 pseudonymization of trade identifiers.
- Allowlisted journal event extraction.
- Sanitization of payment method labels.
- Private Telegram destination verification.
- Restrictive runtime file permissions.
- The Telegram monitor receives aggregate Lightning results and uses no LND credentials.

## Privacy Considerations

Pseudonymization is not equivalent to anonymization.

Trade amounts, currencies, timestamps and operational statistics
may remain sensitive and potentially correlatable.

Telegram bot conversations are not end-to-end encrypted.
Dashboard messages and notifications can be forwarded.

Operators must evaluate these risks before enabling notifications.

## Deployment Requirements

- Never expose the monitoring files publicly.
- Never grant the monitoring account access to Mostro private keys.
- Never grant the monitoring account access to Lightning macaroons.
- Keep application code owned by root and non-writable by service users.
- Generate a unique reference key for each deployment.
- Use a dedicated Telegram bot whenever possible.
- Protect all configuration files and runtime databases.
- Never commit production data or credentials.

## Reporting a Vulnerability

Please use GitHub private vulnerability reporting when available.

Do not disclose credentials, production logs, private keys,
payment hashes or real trade information in public issues.

## Disclaimer

This project is independently maintained community software.
It has not undergone an independent security audit.

Operators are responsible for reviewing and securing their
deployment before using it in production.

## Accounting boundary

The optional collector requires a dedicated system user and macaroon with
only LookupInvoice, DecodePayReq and TrackPaymentV2. Keep accounting inputs,
credentials and cached state unreadable by the Telegram monitor. Restrict
network access to the configured LND endpoint and Kraken as appropriate for
the installation. The monitor separately requires Telegram connectivity.

Never attach raw snapshots, account feeds, journals, node output or
credential files to issue reports. They can identify activity even with
order identifiers pseudonymized. Share a synthetic reproducer and redact
deployment-specific details. Do not commit environment overrides, captured
invoices or real payment hashes.

## Private evidence and delivery boundaries

The observation and journal-reference ledgers contain sensitive payment
identifiers. Keep them private to their capture/verification roles, retain them
for the required audit lifetime, and never publish them or operational recovery
exceptions in this repository. Only pseudonymous, verified economic totals may
reach the private monitor. Journal statements are candidate evidence, not proof
of payment: LND must independently confirm hashes, final status, amounts and
fees. A failed or in-flight candidate cannot become a successful payout.

The journal closes the operational-marker race asynchronously. Acquire its
evidence before journal rotation; missing evidence must remain unresolved.
The collector retains references after acquisition and does not prune them on
success. Its additional writable path is the restricted accounting input
folder, not the source database or credential directories. No broader macaroon
or operational credential is required.

Accounting sends have durable claims and receipts. For an uncertain network
outcome, inspect the private delivery ledger and recipient evidence before
unblocking that one notification. Never clear deduplication state merely to
force a resend. This favors avoiding duplicate financial alerts over silent
automatic retries. Suppression for historical imports must be explicit.

## LND incident evidence

LND incident notifications are derived from recognized
Mostro journal messages, not independent node probes.

They do not establish the root cause of connectivity failures
or prove that the Lightning node process has stopped.

Recovery is based on explicit synchronization evidence.
Missing journal data must not be interpreted as recovery.

The incident tracker does not request additional Lightning
credentials or payment permissions. Its persisted state
contains operational incident metadata.

Operational notifications retain the monitor's existing
delivery semantics; exactly-once Telegram delivery is
not guaranteed.

## Operator console

Loopback does not authenticate local users. Restrict SSH forwarding and host access to trusted operators. Never expose the HTTP service externally. Grant the service account read access only to the summary and history, with traversal rights on their parent directories. Do not give it a macaroon, TLS key, reference key, journal access or Telegram configuration. SQLite uses read-only URI mode, query-only mode and an explicit read transaction. The HTTP handler uses fixed routes, host validation, same-origin assets and a restrictive content security policy.

Treat exports, channel IDs, URLs containing filters and browser history as sensitive. Import CSV as data with formula evaluation disabled even though the exporter quotes cells and prefixes suspect strings. SATS is the default. Select SATS to avoid external spot requests. The provider can observe the server address, currency and request timing. External links require user action.

## Channel discovery

Channel discovery uses an optional read-only RPC with a separate
three-second timeout. Permission failures do not prevent accounting.
Only channel identifiers and peer aliases are published to the
local dashboard. No additional write permissions are required.
