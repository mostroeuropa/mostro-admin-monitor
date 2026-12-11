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

Recorded payout hashes take precedence. A stored BOLT11 request can supply a
missing payout hash via LND decoding. Historical Lightning Addresses are
never resolved. Duplicate references and known hash collisions are held out
of the totals. An invoice whose hash cannot be decoded within the current
budget may reveal a conflict only in a later cycle.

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
reconciliation catches up. Telegram delivery uses a durable queue;
a crash between remote delivery and local acknowledgement can duplicate a
message because Telegram does not expose an idempotency key for bot sends.
