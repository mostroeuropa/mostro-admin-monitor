"""Persistent incident tracking based on Mostro journal evidence."""

import json
from datetime import datetime, timezone

AGGREGATION_SECONDS = 20
WARNING_SECONDS = 60
ESCALATION_SECONDS = 180
INCIDENT_GAP_SECONDS = 900

CYCLES = {
    "bond payout": "Bond payout",
    "dev fee": "Developer fee",
    "failed payment retries": "Payment retries",
}

INPUT_EVENTS = {
    "lnd_unavailable",
    "lnd_rpc_failure",
    "lnd_sync_failure",
    "lnd_health_ok",
    "lnd_rpc_restored",
    "lnd_sync_restored",
}

TITLES = {
    "lnd_incident_warning": "⚠️ LND CONNECTIVITY / SYNC WARNING",
    "lnd_incident_critical": "🔴 LND PERSISTENT DEGRADATION",
    "lnd_incident_recovered": "🟢 LND RECOVERED",
}


def initialize(db):
    db.execute("CREATE TABLE IF NOT EXISTS lnd_incident_history(first REAL PRIMARY KEY, payload TEXT NOT NULL)")
    db.execute("""
        CREATE TABLE IF NOT EXISTS lnd_incident_state (
            id INTEGER PRIMARY KEY CHECK(id = 1),
            payload TEXT NOT NULL
        )
    """)


    prior = load(db)
    if prior:
        archive(db, prior)


def archive(db, state):
    db.execute("INSERT OR REPLACE INTO lnd_incident_history VALUES (?,?)",
               (state["first"], json.dumps(state)))


def stamp(value):
    return datetime.fromtimestamp(
        value, timezone.utc
    ).isoformat()


def load(db):
    row = db.execute(
        "SELECT payload FROM lnd_incident_state WHERE id=1"
    ).fetchone()
    return json.loads(row[0]) if row else None


def save(db, state):
    archive(db, state)
    db.execute("""
        INSERT INTO lnd_incident_state(id, payload)
        VALUES(1, ?)
        ON CONFLICT(id) DO UPDATE SET
            payload=excluded.payload
    """, (json.dumps(state),))


def notification(name, state, timestamp):
    return {
        "event": name,
        "ref": "NODE",
        "source": "mostro_journal",
        "event_timestamp": stamp(timestamp),
        "occurrences": state["skipped"],
        "incident_started_at": stamp(state["first"]),
        "incident_duration": max(
            0, timestamp - state["first"]
        ),
        "affected_cycles": sorted(
            CYCLES[c] for c in state["cycles"]
        ),
        "rpc_restored": state["rpc_restored"],
        "recovery_reason": state.get("recovery_reason"),
    }


def advance(db, item, timestamp):
    state = load(db)
    output = []
    name = item["event"]

    if state and timestamp < state["last"]:
        return output

    failures = {
        "lnd_unavailable",
        "lnd_rpc_failure",
        "lnd_sync_failure",
    }

    if name in failures:
        if (
            not state
            or state["closed"]
            or timestamp - state["last"] >= INCIDENT_GAP_SECONDS
        ):
            state = {
                "first": timestamp,
                "last": timestamp,
                "skipped": 0,
                "cycles": [],
                "warning": False,
                "critical": False,
                "closed": False,
                "rpc_restored": False,
                "sync_pending": False,
                "recovery_reason": None,
            }

        state["last"] = timestamp

        if name == "lnd_rpc_failure":
            state["rpc_restored"] = False

        if name == "lnd_sync_failure":
            state["sync_pending"] = True

        if name == "lnd_unavailable":
            state["skipped"] += 1
            state["sync_pending"] = True
            cycle = item.get("cycle")

            if cycle in CYCLES and cycle not in state["cycles"]:
                state["cycles"].append(cycle)

        age = timestamp - state["first"]

        if age >= ESCALATION_SECONDS and not state["critical"]:
            state["critical"] = True
            state["warning"] = True
            output.append(notification(
                "lnd_incident_critical", state, timestamp
            ))

        elif age >= WARNING_SECONDS and not state["warning"]:
            state["warning"] = True
            output.append(notification(
                "lnd_incident_warning", state, timestamp
            ))

    elif state and not state["closed"]:
        state["last"] = timestamp

        if name == "lnd_rpc_restored":
            state["rpc_restored"] = True

        if name in {"lnd_sync_restored", "lnd_health_ok"} or (
            name == "lnd_rpc_restored" and state.get("sync_pending") is False
            and not state["skipped"]
        ):
            age = timestamp - state["first"]

            if not state["warning"] and (
                state["skipped"] or age >= WARNING_SECONDS
            ):
                state["warning"] = True
                output.append(notification(
                    "lnd_incident_warning", state, timestamp
                ))

            state["closed"] = True
            state["rpc_restored"] = True
            state["sync_pending"] = False
            state["recovery_reason"] = name

            if state["warning"]:
                output.append(notification(
                    "lnd_incident_recovered", state, timestamp
                ))

    if state:
        save(db, state)

    return output


def flush(db, now):
    state = load(db)

    if not state or state["closed"] or state["warning"]:
        return []

    if state["skipped"]:
        eligible = now - state["last"] >= AGGREGATION_SECONDS
    else:
        eligible = now - state["first"] >= WARNING_SECONDS

    if not eligible:
        return []

    state["warning"] = True
    save(db, state)

    return [notification(
        "lnd_incident_warning", state, now
    )]


def render(event):
    lines = [
        "Incident started: " + event["incident_started_at"],
        "Skipped cycles: " + str(event["occurrences"]),
        "Affected cycles: " + (
            ", ".join(event["affected_cycles"])
            or "None observed yet"
        ),
    ]

    name = event["event"]

    if name == "lnd_incident_recovered":
        lines.extend([
            ("Status: Mostro health returned to OK"
             if event.get("recovery_reason") == "lnd_health_ok"
             else "Status: GetInfo RPC restored"
             if event.get("recovery_reason") == "lnd_rpc_restored"
             else "Status: Chain synchronization restored"),
            "Observed incident duration: "
            + str(event["incident_duration"]) + " seconds",
        ])
    elif name == "lnd_incident_critical":
        lines.append(
            "Status: Repeated degradation over at least 180 seconds"
        )
    else:
        lines.append(
            "Status: Mostro reported connectivity or sync issues"
        )

    return lines
