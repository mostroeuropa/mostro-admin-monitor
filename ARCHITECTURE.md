# Architecture

| Component | Input | Output and readers |
| --- | --- | --- |
| Snapshot exporter | Local Mostro SQLite read-only connection and sanitized journal feed | Sanitized snapshot for the monitor |
| Journal collector | Mostro unit journal and reference key | Sanitized event feed for the snapshot exporter |
| Accounting exporter | Local Mostro SQLite read-only connection and reference key | Private payment references for the accounting collector |
| Accounting collector | Private payment references, read-only LND endpoint and public Kraken ticker | Sanitized revenue summary for the monitor |
| Telegram monitor | Sanitized snapshot, optional revenue summary and its own bot token | Private dashboard, notifications and local delivery queue |

The reference key creates stable pseudonymous order identifiers. Restrict
the key to the exporters and journal collector. The private accounting feed
can contain invoices and payment hashes. The sanitized summary contains
pseudonyms and exact economic values and is still sensitive.

## Reconciliation

The supported accounting record layout has the Mostro per-side fee in
`fee`, the base trade amount in `amount` and the developer obligation in
`dev_fee`, all in satoshis. Escrow and payout must match the base amount plus
and minus that per-side fee respectively. A positive developer fee must have
a recorded paid flag and payment hash, and LND must independently confirm it.
A positive developer obligation must fit within the gross fee. A zero
obligation uses no developer payment unless the record contains a
conflicting hash, in which case the trade remains unverified.

Payout markers are observations, not a permanent accounting identity. The
exporter captures them for active and completed orders in a private observation
ledger before publishing its feed. The journal collector also stores exact
order-linked terminal references in its private database in the cursor
transaction. It publishes these references only to the restricted accounting
input directory, never to the sanitized event feed.

The accounting worker retains all candidates independently of marker removal.
Stored BOLT11 can supply a missing reference via read-only decoding. Lightning
Addresses are never resolved for reconciliation. With multiple candidates, all
must be terminal and exactly one must be independently successful with the
expected amount. Failed candidates contribute no successful payout. Unknown
states, multiple successes and cross-order/role collisions fail closed.
Historical verified ownership remains reserved even when an order disappears
from the input. New evidence invalidates incompatible cached verification and
re-arms stale backoff; the RC fairness and RPC limits remain in force.

SQLite records verified results and retry position. Each RPC consumes one
budget unit, including failed and timed-out requests. A 200-second elapsed
time limit bounds the RPC phase. A process lock covers
reconciliation and publication. Failed work uses bounded exponential backoff,
and due orders with the least recent attempt go first. A new schema causes
the collector to verify records again. An unavailable source can lower
coverage or prevent publication of a fresh summary.

Time windows use escrow settlement in the configured IANA timezone. The
seven-day window covers today and the six previous calendar days. Lifetime
totals cover currently exported, verified orders. Kraken's ticker sample
timestamp records when the quote was acquired. A missing or expired quote
suppresses EUR values and leaves integer Lightning totals available.

## Verification scope

The test suite uses synthetic inputs and mock transports. Supported database
columns and CLI responses must be verified in staging for each deployment.
The monitor has no payment RPCs. It records observed completions while
awaiting the first accounting feed, so those completions can notify when
reconciliation catches up. Accounting delivery uses a durable pre-send claim, an event uniqueness guard
and the returned Telegram message receipt. An uncertain result is held instead
of retried blindly, and held claims do not starve other notifications. Telegram
has no bot-send idempotency key: this is fail-closed at-most-once automatic
accounting delivery, not a promise of exactly-once delivery after every network
failure. Other notification types retain their existing delivery behavior.
