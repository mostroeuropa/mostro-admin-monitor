# Operator console · 0.4.0 RC

The optional console serves one trusted operator over IPv4 loopback. It has no authentication. Use a single-tenant machine and a local SSH forward on the same port. Keep proxies and port publishing disabled. Browser storage contains presentation preferences only. The single summary opens on the current month, in EUR and English by default. Change the period, currency or language and click Apply. Browser preferences persist without saving the selected date range. Old view URLs open the same summary; CSV endpoints remain available.

## Isolated trial

From a clean checkout run Python 3.11 or 3.12 with system timezone data installed.

    python3 -B -m unittest discover
    python3 -B tools/audit_release.py

Run `bash tools/trial_dashboard.sh` for a self-cleaning synthetic trial with both CSV checks on port 8766. The manual equivalent follows.

To exercise the UI without operational data, use a temporary directory and synthetic observations.

    work=$(mktemp -d)
    python3 -B -c 'from test_console import fixture, Path; import sys; fixture(Path(sys.argv[1]))' "$work"
    python3 -B dashboard.py --summary "$work/summary.json" --history "$work/history.db" --port 8766

Forward the port from a workstation with `ssh -N -L 127.0.0.1:8766:127.0.0.1:8766 operator@example.org`. Visit http://127.0.0.1:8766/?currency=SATS&period=lifetime and choose a period at the top of the summary. Stop the trial with Ctrl-C. For a read-only trial against existing sources use the permanent service on a spare port. Leave the existing monitor and collector unchanged.

## Permanent installation

Use a separate system account with no login, supplementary groups or secrets. Run as root from the reviewed checkout. The commands assume the standard directories, POSIX ACL support, the acl package and an existing summary and history. Check for existing ACLs before modifying them. Keep a protected copy of the original ACLs. A default ACL is needed because the collector replaces summary.json atomically. Only the accounting output directory may use this default. Keep it dedicated to sanitized summaries.

    useradd --system --user-group --no-create-home --shell /usr/sbin/nologin mostro-dashboard
    install -d -m 0755 /opt/mostro-dashboard
    version=$(git rev-parse HEAD)
    target=/opt/mostro-dashboard/$version
    install -d -m 0755 "$target"
    install -m 0644 dashboard.py accounting.py trade_details.py payment_methods.py style.css prefs.js mark.svg "$target/"
    ln -s "$version" /opt/mostro-dashboard/current
    install -m 0644 systemd/mostro-admin-dashboard.service /etc/systemd/system/
    install -m 0644 examples/dashboard.env.example /etc/mostro-dashboard.env
    history=/var/lib/mostro-admin-monitor
    output=/var/lib/mostro-accounting-output
    umask 077
    getfacl -p "$history" "$history/admin_events.db" "$output" "$output/summary.json" > /root/dashboard-acl-before
    setfacl -m u:mostro-dashboard:--x "$history" "$output"
    setfacl -m u:mostro-dashboard:r-- "$history/admin_events.db" "$output/summary.json"
    setfacl -m d:u:mostro-dashboard:r-- "$output"
    systemctl daemon-reload
    systemctl enable --now mostro-admin-dashboard.service
    curl -fsS 'http://127.0.0.1:8765/?currency=SATS' >/dev/null

Stop a conflicting preview or change PORT in the environment file before starting. Forward port 8765 in the same way as the trial. Verify access again after the next snapshot rotation. If using WAL, provide readable existing sidecars or a consistent read-only replica. Never grant directory write access, change journal mode or copy an active database with plain cp. If a replacement source loses its ACL, restore only the necessary read grant.

## Upgrade and rollback

Record the current symlink target. Install the same seven files into a fresh version directory, repeat tests, then switch atomically and restart only the dashboard.

    cd /opt/mostro-dashboard
    readlink current > previous
    ln -s "$version" next && mv -Tf next current
    systemctl restart mostro-admin-dashboard
    curl -fsS 'http://127.0.0.1:8765/?currency=SATS' >/dev/null

To restore the previous console run the following from that directory.

    ln -s "$(cat previous)" restore && mv -Tf restore current
    systemctl restart mostro-admin-dashboard

For a first installation, disable the unit with systemctl disable --now mostro-admin-dashboard and restore the saved ACLs with setfacl --restore=/root/dashboard-acl-before after checking for intervening changes. Keep operational data intact.

## Data contract

For optional legacy enrichment set `ACCOUNTING_CHANNEL_RECHECK=1` in the collector environment after separate approval. The default is zero. The supported range is zero to ten cached trades per cycle. Only spare RPC capacity after normal collection and dispute checks is used. Existing successful legs must match all hashes, amounts, costs and settlement time before adding details. Failed checks wait at least a day. Rechecks cannot reconstruct other historical failed candidates. Set the option back to zero to stop.


- Schema 1 and 2 snapshots retain the original four aggregate periods. Aggregate-only snapshots cannot supply arbitrary periods, other time zones or a ledger CSV. Incompatible or corrupt data returns HTTP 503. A missing row date is never inferred from last_seen.
- Accounting uses verified escrow settlement dates. Net equals gross less developer and routing fees. The margin denominator is gross fees. Accounting CSV uses integer msat. The main financial tiles show precise sats and current fiat value when available. Sum the detail once. Daily net revenue is shown on the summary. Reconciliation coverage is lifetime because unresolved orders have no verified settlement time.
- Completed trade count and volume use the observed success date, falling back only to a verified escrow settlement date. Undated completed orders appear only in lifetime. Lifetime count comes from the accounting input, while recorded volume comes from observed trade history; differences and missing amounts are disclosed. Financial totals continue to use verified escrow settlement dates, so the two date bases can differ near a period boundary. Creation to take is waiting time. Take to success measures a complete trade. Take to release is a separate interval. Legacy history stores one latest observation per order and cannot reconstruct earlier attempts. Advertised payment labels do not identify the method actually used. CSV contains all matches without the current conversion.
- The optional collector update requires accounting.py and accounting_export.py together. No new RPC permissions are needed. Fresh verifications include balanced settled ingress and successful egress shards, identified by channel number. Outbound principal excludes route costs. Failed payment candidates and failed HTLC attempts are distinct. Only observed legs of reconciled trades are counted. Missing parts remain unattributed. Existing verified cache entries are preserved without automatic replay.
- For disputed orders, spare lookupinvoice budget permits a hash-checked OPEN expiry from creation_date plus expiry. ACCEPTED has no reliable wall-clock HTLC deadline here. Check Bosstro immediately. The summary displays only open dispute observations, independently of the selected date range. Confirm the current state in Bosstro. Incident monitoring remains in the backend but is not part of this summary. The monitor update to lnd_incidents.py creates lnd_incident_history and seeds the latest state. Previous binaries can ignore the extra table and fields. Roll back those components separately as a matched version without dropping tables or clearing the cache.
- Quotes are indicative current values. A recent Kraken EUR snapshot takes priority. Coinbase receives only the requested public BTC currency pair. Cache duration is five minutes, timeout three seconds, HTTP 429 pauses requests for five minutes and stale values expire after one hour. SATS disables requests. Quotes are unavailable when providers cannot supply a valid pair. A last observation older than 15 minutes is marked stale.
- The local monogram and UI are original MIT assets. The project site at https://mostro.network/ and its client documentation are linked for attribution and Bosstro. No redistribution permission for official artwork or video was confirmed. No external assets load automatically.

## Channel aliases

The dashboard does not contact LND and the restricted collector macaroon is unchanged. For human-readable channel names, supply a local JSON object mapping decimal channel IDs (strings) to peer aliases. The default lookup is `channel_aliases.json` beside the dashboard's **actual** summary file, including when a read-only replica is used; `--aliases /path/to/channel_aliases.json` can override it.

On a trusted host already authorized to run `lncli listchannels`, pipe its JSON response into the helper (adapt the command to the local LND installation):

    lncli listchannels | python3 -B tools/update_channel_aliases.py /private/path/channel_aliases.json

The helper preserves known historical aliases, updates current aliases and writes atomically with private permissions. Transfer only the mapping to the dashboard host if separate. Install it with mode 0440 and the dashboard's dedicated group; repeat when channels or peer names change. Do not copy the full LND response, macaroon, or peer public keys. Never commit the mapping to Git. Unmapped channels remain explicitly identified by channel number rather than guessed names. Identical aliases on different physical channels are disambiguated. Counts are distinct trades per channel, not HTLC parts. Both inbound and outbound counts and principal volumes are reported; outbound includes developer payments. Attribution may be incomplete on historical settlements.

## Migrating a legacy schema-1 accounting ledger

Some earlier operators used a separate accounting engine with
`reconciled`, `payout_candidates`, `verified_candidate_sets` and
`decoded_invoices` tables. Do not delete or rename that cache, and do not
copy its rows directly into `verified_v2`. Old verification did not
necessarily check all returned payment identities.

Use the offline migration utility with a consistent SQLite backup and
the corresponding schema-1 order snapshot. Optional private journal and
payout-observation snapshots are read from the order snapshot's directory.
Keep all snapshots and staging state outside the repository.

```sh
umask 077
python3 -B legacy_accounting.py prepare \
  --source-db "$LAB/state/accounting.db" \
  --feed "$LAB/input/orders.json" \
  --target "$LAB/v2-stage"
```

This creates a new, private directory, checks the old fingerprint,
candidate ownership, expected amounts and integer accounting identities,
retains the original legacy tables and metadata, and transfers candidate
references without marking them v2-verified. It does not start services,
contact LND, publish notifications or refresh the snapshot's timestamp.
Existing targets are refused; use a different staging directory for a
new snapshot. Inconsistent historical evidence stops preparation instead
of silently dropping balances.

Review the aggregate baseline against the old collector. The following
offline check initially returns exit 2 (not ready); it does not edit the
staging database or use the network.

```sh
python3 -B legacy_accounting.py check --target "$LAB/v2-stage"
```

Only after the offline baseline is accepted, run bounded verification
under the accounting service identity, with its existing read-only LND
configuration (`LND_CLI`, `LND_RPC_SERVER`, `LND_TLS_CERT`,
`LND_MACAROON`). Do not grant additional RPC permissions or run the live
collector against the stage. For example:

```sh
python3 -B legacy_accounting.py verify --target "$LAB/v2-stage" --rpc-budget 12
```

Repeat deliberately as needed, respecting retry backoff. The command
uses the normal v2 verifier, persists its work and returns aggregates
only. It may also verify previously unresolved snapshot trades. Exit 2
means pending or mismatched rows; exit 1 means an error; exit 0 means all
legacy rows agree with current verification, including payment identities,
settlement timestamps and all four millisatoshi amounts. A different
payout with the same amount is not considered a match. Missing LND
history must be investigated, not replaced with synthetic evidence.
Old historical conversion metadata remains available in the preserved
legacy table; it is not used as a fresh fiat quotation.

A ready result is a snapshot comparison, not a deployment. Before
cutover, recheck against a current consistent snapshot and the new
exporter's actual schema-2 output, preserve the production backup and
review any new settlements since the snapshot. Dispute status is not
available in the schema-1 feed. The migration never publishes a summary
or automatically changes a production path.
