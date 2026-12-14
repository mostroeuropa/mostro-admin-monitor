"""Persistent incident tracking based on Mostro journal evidence."""

import json
from datetime import datetime, timezone

AGGREGATION_SECONDS = 20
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
    "lnd_rpc_restored",
    "lnd_sync_restored",
}

TITLES = {
    "lnd_incident_warning": "⚠️ LND CONNECTIVITY / SYNC WARNING",
    "lnd_incident_critical": "🔴 LND PERSISTENT DEGRADATION",
    "lnd_incident_recovered": "🟢 LND RECOVERED",
}


def initialize(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS lnd_incident_state (
            id INTEGER PRIMARY KEY CHECK(id = 1),
            payload TEXT NOT NULL
        )
    """)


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
    }


def advance(db, item, timestamp):
    state = load(db)
    output = []
    name = item["event"]

    if state and timestamp < state["last"]:
        return output

    if name in {"lnd_unavailable", "lnd_rpc_failure"}:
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
            }

        state["last"] = timestamp

        if name == "lnd_rpc_failure":
            state["rpc_restored"] = False

        if name == "lnd_unavailable":
            state["skipped"] += 1
            cycle = item.get("cycle")
            if cycle in CYCLES and cycle not in state["cycles"]:
                state["cycles"].append(cycle)

        if timestamp - state["first"] >= ESCALATION_SECONDS:
            if not state["critical"]:
                state["critical"] = True
                state["warning"] = True
                output.append(notification(
                    "lnd_incident_critical", state, timestamp
                ))

    elif state and not state["closed"]:
        state["last"] = timestamp

        if name == "lnd_rpc_restored":
            state["rpc_restored"] = True

        elif name == "lnd_sync_restored":
            if not state["warning"]:
                output.append(notification(
                    "lnd_incident_warning", state, timestamp
                ))
                state["warning"] = True

            state["closed"] = True
            state["rpc_restored"] = True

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

    if now - state["last"] < AGGREGATION_SECONDS:
        return []

    state["warning"] = True
    save(db, state)

    return [notification(
        "lnd_incident_warning", state, state["last"]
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
            "Status: Chain synchronization restored",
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
