"""Local-only Mostro operator console. Run behind an SSH tunnel."""

import argparse
import csv
import html
import io
import json
import re
import sqlite3
import time
import urllib.request
from calendar import monthrange
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo, available_timezones

from trade_details import COMPLETED, elapsed, format_duration

PERIODS = ("today", "last_7_days", "month", "lifetime")
KEYS = ("gross_msat", "developer_msat", "routing_msat", "net_msat")


def load_summary(path):
    data = json.loads(Path(path).read_text())
    if type(data["schema"]) is not int or data["schema"] not in (1, 2):
        raise ValueError("Unsupported accounting schema")
    if (
        any(type(data[k]) is not int for k in ("reconciled", "completed"))
        or not 0 <= data["reconciled"] <= data["completed"]
    ):
        raise ValueError("Invalid coverage")
    for period in PERIODS:
        p = data["periods"][period]
        if any(type(p[k]) is not int for k in KEYS):
            raise ValueError("Invalid totals")
        if (
            min(p[k] for k in KEYS[:3]) < 0
            or p["net_msat"]
            != p["gross_msat"] - p["developer_msat"] - p["routing_msat"]
        ):
            raise ValueError("Invalid balance")
    stamp = datetime.fromisoformat(data["generated_at"])
    if stamp.utcoffset() is None:
        raise ValueError("Missing timezone")
    age = (datetime.now(timezone.utc) - stamp).total_seconds()
    if age < -30:
        raise ValueError("Future snapshot")
    return data, age


def load_trades(path, status="all", page=1):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        where = (
            ""
            if status == "all"
            else (
                " WHERE status IN ('success','completed-by-admin')"
                if status == "completed"
                else " WHERE status = ?"
            )
        )
        params = () if status in ("all", "completed") else (status,)
        rows = db.execute(
            "SELECT status,payload FROM trade_history"
            + where
            + " ORDER BY last_seen DESC LIMIT 100 OFFSET ?",
            (*params, (page - 1) * 100),
        ).fetchall()
    return [(status, json.loads(payload)) for status, payload in rows]


def esc(value):
    return html.escape(str(value if value is not None else "—"))


def sats(value):
    sign = "-" if value < 0 else ""
    whole, fraction = divmod(abs(value), 1000)
    return f"{sign}{whole:,}.{fraction:03d}"


CURRENCIES = (
    "SATS",
    "EUR",
    "USD",
    "GBP",
    "CHF",
    "BRL",
    "ARS",
    "MXN",
    "JPY",
    "CAD",
    "AUD",
    "INR",
    "CLP",
    "COP",
    "PLN",
    "SEK",
    "PEN",
    "CZK",
    "HUF",
    "RON",
    "DKK",
    "NOK",
)
_RATE_CACHE = {}
_RETRY = {}


def display_rate(data, currency, now=None, fetch=False):
    from accounting import rate_price

    now = time.time() if now is None else now
    if currency == "SATS" or currency not in CURRENCIES:
        return None, ""
    if currency == "EUR":
        rate = data.get("rate")
        price = rate_price(rate, now)
        if price is not None:
            return price, "Kraken · " + datetime.fromtimestamp(
                rate["timestamp"], timezone.utc
            ).isoformat()
    cached = _RATE_CACHE.get(currency)
    if cached and 0 <= now - cached[0] <= 300:
        return cached[1], cached[2]
    stale = (
        (cached[1], "STALE · " + cached[2])
        if cached and 0 <= now - cached[0] <= 3600
        else (None, "Unavailable")
    )
    if now < _RETRY.get("*", 0) or now < _RETRY.get(currency, 0) or not fetch:
        return stale
    try:
        # Only a public currency identifier is transmitted; no trade data.
        with urllib.request.urlopen(
            "https://api.coinbase.com/v2/prices/BTC-" + currency + "/spot", timeout=3
        ) as response:
            quote = json.loads(response.read(32768))["data"]
        if not re.fullmatch(r"[0-9]{1,15}(?:[.][0-9]{1,16})?", quote["amount"]):
            raise ValueError()
        price = Decimal(quote["amount"])
        if (
            quote["base"] != "BTC"
            or quote["currency"] != currency
            or not price.is_finite()
            or not 0 < price <= Decimal("1e15")
        ):
            raise ValueError("Invalid quote")
        source = (
            "Coinbase spot · fetched "
            + datetime.fromtimestamp(now, timezone.utc).isoformat()
        )
        _RATE_CACHE[currency] = (now, price, source)
        return price, source
    except urllib.error.HTTPError as error:
        _RETRY["*" if error.code == 429 else currency] = now + (
            300 if error.code == 429 else 60
        )
        error.close()
        return stale
    except (OSError, ValueError, KeyError, TypeError, InvalidOperation):
        _RETRY[currency] = now + 60
        return stale


VIEWS = dict(
    overview="▦",
    accounting="∑",
    trades="⇄",
    lightning="ϟ",
    health="♥",
    disputes="⚑",
    reports="▤",
    settings="⚙",
    about="ⓘ",
)
RANGES = (*PERIODS, "week", "year", "previous_month", "custom")
ZONES = sorted(available_timezones())
OPTIONS = dict(
    view=VIEWS,
    period=RANGES,
    theme=("dark", "light"),
    currency=CURRENCIES,
    lang=("en", "it"),
    tz=ZONES,
    refresh=("0", "30", "60", "300", "900"),
    sort=("newest", "oldest", "largest", "smallest"),
)
DEFAULT = dict(
    view="overview",
    period="month",
    theme="dark",
    currency="EUR",
    lang="en",
    tz="UTC",
    refresh="0",
    sort="newest",
    page="1",
)
FILTERS = ("status", "fiat", "direction", "method")
TRADE_HEADERS = (
    "Created",
    "Reference",
    "Side",
    "Status",
    "Currency",
    "Fiat",
    "Sats",
    "Advertised methods",
    "Premium %",
    "Created → taken",
    "Taken → success",
    "Order counter",
    "Verified payments",
    "Taken",
    "Success",
    "Last seen",
    "Taken → release",
    "BTC",
    "Payout / developer routing (sat)",
    "Net (sat)",
    "Current value",
)


def options(raw):
    q = DEFAULT.copy()
    for k, v in parse_qs(raw, max_num_fields=24).items():
        if (
            len(v) != 1
            or len(v[0]) > 160
            or k not in (*DEFAULT, *FILTERS, "start", "end", "month")
        ):
            raise ValueError()
        q[k] = v[0]
    if any(q[k] not in choices for k, choices in OPTIONS.items()) or not re.fullmatch(
        "[1-9][0-9]{0,5}", q["page"]
    ):
        raise ValueError()
    bounds(q, datetime.now(ZoneInfo(q["tz"])).date())
    return q


def bounds(q, end):
    p = q["period"]
    if p == "lifetime":
        return date.min, date.max
    if p == "custom":
        a, b = date.fromisoformat(q["start"]), date.fromisoformat(q["end"])
        if a > b:
            raise ValueError()
        return a, b
    if p == "previous_month":
        a = (
            date.fromisoformat(q["month"] + "-01")
            if q.get("month")
            else (end.replace(day=1) - timedelta(days=1)).replace(day=1)
        )
        return a, a.replace(day=monthrange(a.year, a.month)[1])
    return {
        "today": end,
        "month": end.replace(day=1),
        "week": end - timedelta(days=end.weekday()),
        "last_7_days": end - timedelta(days=6),
        "year": end.replace(month=1, day=1),
    }[p], end


def history_data(path):
    with closing(
        sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    ) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        tables = {
            r[0]
            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if "trade_history" not in tables:
            raise ValueError()
        fields = {r[1] for r in db.execute("PRAGMA table_info(trade_history)")}
        sql = (
            "SELECT "
            + ("ref" if "ref" in fields else "NULL")
            + ",status,payload,last_seen FROM trade_history"
        )
        records = [(ref, s, json.loads(t), seen) for ref, s, t, seen in db.execute(sql)]
        incidents = {}
        for table in ("lnd_incident_history", "lnd_incident_state"):
            if table in tables:
                for (raw,) in db.execute("SELECT payload FROM " + table):
                    item = json.loads(raw)
                    incidents[item["first"]] = item
        return records, sorted(
            incidents.values(), key=lambda i: i["first"], reverse=True
        )


def reference(value):
    return (
        value
        if isinstance(value, str) and re.fullmatch("[0-9a-fA-F]{24}", value)
        else None
    )


def stamp(value, tz):
    if type(value) is int and value > 0:
        return datetime.fromtimestamp(value, tz).isoformat(timespec="seconds")
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
            if dt.tzinfo:
                return dt.astimezone(tz).isoformat(timespec="seconds")
        except ValueError:
            pass


def totals(rows):
    return {k: sum(t[k] for t in rows) for k in KEYS}


def ledger(data):
    rows = data.get("trades", {})
    if not isinstance(rows, dict):
        raise ValueError()
    for t in rows.values():
        if (
            any(type(t[k]) is not int for k in (*KEYS, "settled_at"))
            or min(t[k] for k in KEYS[:3]) < 0
            or t["net_msat"]
            != t["gross_msat"] - t["developer_msat"] - t["routing_msat"]
            or not 0
            < t["settled_at"]
            <= datetime.fromisoformat(data["generated_at"]).timestamp() + 30
        ):
            raise ValueError()
    if rows and (
        len(rows) != data["reconciled"]
        or any(
            data["periods"]["lifetime"][k] != v
            for k, v in totals(rows.values()).items()
        )
    ):
        raise ValueError()
    return rows


def export(headers, rows):
    def safe(v):
        if isinstance(v, str) and (
            v.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))
            or any(c in v for c in "\r\n\t")
        ):
            return "'" + v
        return v

    out = io.StringIO(newline="")
    writer = csv.writer(out, quoting=csv.QUOTE_ALL)
    writer.writerow(headers)
    writer.writerows([safe(v) for v in row] for row in rows)
    return out.getvalue()


def table(headers, rows, loss=None):
    head = "".join(f"<th>{esc(k)}</th>" for k in headers)
    body = ""
    for row in rows:
        cls = (
            "loss"
            if row[0] == "CHECK NOW"
            or (loss is not None and row[loss] is not None and row[loss] < 0)
            else ""
        )
        body += (
            f'<tr class="{cls}">' + "".join(f"<td>{esc(v)}</td>" for v in row) + "</tr>"
        )
    return (
        f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'
        + ("" if body else "<p>No observations in this selection.</p>")
    )


def cards(pairs):
    return (
        '<div class="cards">'
        + "".join(
            f"<article><small>{esc(k)}</small><strong>{esc(v)}</strong></article>"
            for k, v in pairs
        )
        + "</div>"
    )


def chart(title, series, unit, tr=lambda en, it: en):
    pairs = list(series.items())
    if not pairs:
        return f'<article><h2>{esc(title)}</h2>{tr("No dated observations", "Nessun dato con data")}</article>'
    lo = min(0, min(series.values()))
    hi = max(0, max(series.values())) or 1

    def y(v):
        return 154 - 132 * (v - lo) / (hi - lo)

    step = max(5, 480 / len(pairs))
    width = int(step * len(pairs) + 122)
    svg = f'<svg role="img" aria-label="{esc(title)}" viewBox="0 0 {width} 192" width="{width}">'
    ticks = [0]
    for v in [hi, lo, (lo + hi) / 2]:
        if all(abs(y(prev) - y(v)) > 15 for prev in ticks):
            ticks.append(v)
    for v in ticks:
        svg += f'<path d="M96 {y(v)} H{width - 12}"/><text x="90" text-anchor="end" y="{y(v) + 4}">{v:,.5g}</text>'
    for i, (day, v) in enumerate(pairs):
        x = 96 + (i + 0.5) * step
        svg += f'<rect class="{"neg" if v < 0 else "bar"}" x="{x - min(17, step * 0.36)}" y="{min(y(0), y(v))}" width="{min(34, step * 0.72)}" height="{max(1 if v else 0, abs(y(0) - y(v)))}"><title>{esc(day)} · {esc(v)} {unit}</title></rect>'
        if i % max(1, int(90 / step) + 1) == 0:
            svg += f'<text x="{x}" y="178" text-anchor="middle">{esc(day)}</text>'
    return f'<article><h2>{esc(title)}</h2><small>{unit} · {tr("red = negative", "rosso = perdita")}</small><div class="scroll">{svg}</svg></div></article>'


def distribution(title, series):
    if any(type(v) is not int or v < 0 for v in series.values()):
        raise ValueError()
    top = max([1, *series.values()])
    return (
        "<article><h2>"
        + esc(title)
        + "</h2>"
        + (
            "".join(
                f'<label class="dist">{esc(k)} <meter max="{top}" value="{v}"></meter>{esc(v)}</label>'
                for k, v in series.items()
            )
            or "No data"
        )
        + "</article>"
    )


def incidents_panel(items, tz, latest=False):
    rows = []
    days = Counter()
    months = Counter()
    for i in items:
        start = stamp(int(i["first"]), tz)
        days[start[:10]] += 1
        months[start[:7]] += 1
        rows.append(
            (
                start,
                stamp(int(i["last"]), tz),
                "Critical"
                if i.get("critical")
                else "Warning"
                if i.get("warning")
                else "Transient",
                i.get("recovery_reason")
                or ("Closed" if i.get("closed") else "Recovery unobserved"),
                format_duration(i["last"] - i["first"]),
                i["skipped"],
                ", ".join(i.get("cycles", [])),
            )
        )
    if latest:
        return "<h2>Latest LND incident</h2>" + table(
            ("First", "Last", "Severity", "Recovery", "Span", "Skipped", "Cycles"), rows
        )
    return (
        "<h2>LND timeline · all observations</h2><p>Durations span first to last evidence. Silence does not establish health.</p>"
        + table(
            ("First", "Last", "Severity", "Recovery", "Span", "Skipped", "Cycles"), rows
        )
        + '<div class="grid">'
        + distribution("Starts by day", days)
        + distribution("Starts by month", months)
        + "</div>"
    )


def lightning_panel(rows):
    channels = defaultdict(Counter)
    stats = Counter()
    costs = Counter()
    for t in rows:
        cost = t["routing_msat"]
        costs[
            "Free"
            if not cost
            else "< 10 sats"
            if cost < 10000
            else "10–99.999 sats"
            if cost < 100000
            else "≥ 100 sats"
        ] += 1
        if "lightning" not in t:
            continue
        ev = t["lightning"]
        stats.update(
            {
                k: ev[k]
                for k in (
                    "observed_payments",
                    "failed_payments",
                    "htlcs",
                    "failed_htlcs",
                )
                if k in ev
            }
        )
        stats["covered"] += 1
        stats["attempts"] += int("htlcs" in ev)
        for side, key in (("in", "incoming_msat"), ("out", "outgoing_msat")):
            parts = ev[side]
            volume = sum(p["amount_msat"] for p in parts)
            fees = sum(p["fee_msat"] for p in parts)
            if volume > t[key] or fees > (cost if side == "out" else 0):
                raise ValueError()
            stats[side] += int(volume == t[key] and volume > 0)
            for p in parts:
                if (
                    any(
                        type(p[k]) is not int or p[k] < 0
                        for k in ("channel", "amount_msat", "fee_msat")
                    )
                    or not p["channel"]
                ):
                    raise ValueError()
                channels[side, p["channel"]].update(
                    volume=p["amount_msat"], fee=p["fee_msat"], parts=1
                )
    n = len(rows)
    total = totals(rows)["routing_msat"]
    return (
        cards(
            [
                ("Routing · sats", sats(total)),
                (
                    "Mean sats / settlement",
                    f"{Decimal(total) / (1000 * n):,.3f}" if n else None,
                ),
                ("Fully attributed in / out", f"{stats['in']} / {stats['out']} of {n}"),
                ("Payment evidence", f"{stats['covered']} of {n}"),
                (
                    "Observed payments / failed",
                    f"{stats['observed_payments']} / {stats['failed_payments']}"
                    if stats["covered"]
                    else None,
                ),
                (
                    "HTLCs / failed",
                    f"{stats['htlcs']} / {stats['failed_htlcs']}"
                    if stats["attempts"]
                    else None,
                ),
            ]
        )
        + f"<p>HTLC detail for {stats['attempts']} settlements. Shards include retries. Payment counts include developer legs and observed failed candidates. Outbound fees are end-to-end route costs grouped by first hop.</p>"
        + table(
            ("Flow", "Channel", "Settled parts", "Principal sats", "Route cost sats"),
            [
                (
                    side,
                    c,
                    v["parts"],
                    sats(v["volume"]),
                    sats(v["fee"]) if side == "out" else None,
                )
                for (side, c), v in channels.items()
            ],
        )
        + distribution("Routing cost per settlement", costs)
    )


def load_aliases(path):
    """Optional operator-managed local mapping; no Lightning RPC or network."""
    try:
        with Path(path).open("rb") as f:
            raw = json.loads(f.read(1024 * 1024 + 1))
        if not isinstance(raw, dict):
            return {}
        return {int(k): v.strip() for k, v in raw.items()
                if re.fullmatch(r"[1-9][0-9]{0,19}", k)
                and int(k) < 2**64 and isinstance(v, str)
                and 0 < len(v.strip()) <= 128 and all(c.isprintable() for c in v)}
    except (OSError, ValueError, TypeError, RecursionError):
        return {}



def trade_channel_details(trade, aliases, tr):
    evidence = trade.get("lightning") or {}
    lines = []
    for side, en, it in (
        ("in", "Incoming", "Ingresso"),
        ("out", "Outgoing", "Uscita"),
    ):
        names = []
        for part in evidence.get(side, []):
            channel = part["channel"]
            name = aliases.get(channel) or (
                tr("Unknown channel", "Canale sconosciuto")
                + " (" + str(channel) + ")"
            )
            if name not in names:
                names.append(name)
        value = ", ".join(names) or tr(
            "Not available", "Non disponibile"
        )
        lines.append(
            "<div><strong>" + esc(tr(en, it))
            + ":</strong> " + esc(value) + "</div>"
        )
    return (
        '<details class="trade-channels"><summary>'
        + esc(tr("Channels", "Canali"))
        + "</summary>" + "".join(lines) + "</details>"
    )


def channel_ranking(rows, aliases, tr):
    channels = defaultdict(Counter)
    covered = 0
    for t in rows:
        ev = t.get("lightning")
        if not ev:
            continue
        covered += 1
        for side, key in (("in", "incoming_msat"), ("out", "outgoing_msat")):
            seen = set()
            parts = ev[side]
            if (sum(p["amount_msat"] for p in parts) > t[key]
                    or sum(p["fee_msat"] for p in parts) > (t["routing_msat"] if side=="out" else 0)):
                raise ValueError("Invalid channel attribution")
            for p in parts:
                c = p["channel"]
                if any(type(p[k]) is not int or p[k] < 0 for k in ("channel","amount_msat","fee_msat")) or not c:
                    raise ValueError("Invalid channel part")
                v = channels[c]
                v[side] += p["amount_msat"]
                if side == "out":
                    v["fees"] += p["fee_msat"]
                seen.add(c)
            for c in seen:
                channels[c][side+"_trades"] += 1
        for c in {p["channel"] for side in ("in","out") for p in ev[side]}:
            channels[c]["trades"] += 1
    # Separate physical channels even when their peer aliases are identical.
    counts = Counter(aliases.get(c) for c in channels if aliases.get(c))
    out = []
    for c, v in sorted(channels.items(), key=lambda cv: (-cv[1]["trades"], -(cv[1]["in"]+cv[1]["out"]), cv[0])):
        alias = aliases.get(c)
        name = alias or tr("Alias unavailable", "Alias non disponibile")
        if not alias or counts[alias] > 1:
            name += " (" + str(c) + ")"
        out.append((name, v["trades"], v["in_trades"], v["out_trades"],
                    sats(v["in"]), sats(v["out"]), sats(v["fees"])))
    return table(tuple(tr(en,it) for en,it in (
        ("Channel alias", "Alias canale"), ("Trades", "Scambi"),
        ("In trades", "Scambi in"), ("Out trades", "Scambi out"),
        ("In sat", "Entrata sat"), ("Out sat", "Uscita sat"), ("Routing sat", "Costi sat"))), out) + '<p class="note">' + esc(tr(
        f"Channel data for {covered} of {len(rows)} verified trades; outgoing includes developer payments. Unknown aliases are shown with their channel ID.",
        f"Dati canali per {covered} su {len(rows)} scambi verificati; uscite incluse fee sviluppatori. Gli alias mancanti sono mostrati con l'identificativo del canale."
    )) + '</p>'


def select(q, k, values):
    return (
        f'<label>{esc(k.title())}<select name="{k}">'
        + "".join(
            f'<option value="{esc(v)}" {"selected" if q.get(k) == v else ""}>{esc(v.replace("_", " ") if k == "period" else v)}</option>'
            for v in values
        )
        + "</select></label>"
    )


def link(q, **changes):
    return esc("/?" + urlencode({**q, **changes}))



def financial_overview(gross, dev, routing, net, rows, legacy, fiat):
    def label(en, it):
        return (
            f'<span class="fin-en">{esc(en)}</span>'
            f'<span class="fin-it">{esc(it)}</span>'
        )

    def amount(v):
        if v is None:
            return "—"
        value = fiat(v)
        return (
            f'<strong>{esc(value if value is not None else sats(v))}</strong>'
            f'<small>{esc(sats(v))} sat</small>'
        )

    def tile(en, it, v, cls):
        return (
            f'<article class="{cls}">'
            + label(en, it) + amount(v) + '</article>'
        )

    margin = f"{net * 100 / gross:.2f}%" if gross else "—"
    avg = net // len(rows) if rows and not legacy else None

    out = '<section class="financial">'
    out += '<div class="fin-heading"><h2>'
    out += label("Financial overview", "Riepilogo economico")
    out += '</h2><select id="fin-language" aria-label="Language">'
    out += '<option value="en">English</option>'
    out += '<option value="it">Italiano</option></select></div>'

    out += '<div class="fin-grid">'
    out += tile("Gross revenue", "Ricavi lordi", gross, "fin-gross")
    out += tile("Total fees", "Costi totali", dev + routing, "fin-cost")
    out += tile("Net trade revenue", "Guadagno netto trade", net, "fin-net" if net >= 0 else "fin-negative")
    out += '</div><article class="fin-breakdown"><h2>'
    out += label("Revenue breakdown", "Distribuzione dei ricavi")
    out += '</h2>'

    if gross > 0 and min(net, dev, routing) >= 0 and net + dev + routing == gross:
        out += '<svg class="fin-bar" viewBox="0 0 1000 24" preserveAspectRatio="none" aria-hidden="true">'
        offset = 0
        for value, cls in ((net, "fin-retained"), (routing, "fin-routing"), (dev, "fin-developer")):
            width = value * 1000 / gross
            out += f'<rect class="{cls}" x="{offset:.6f}" y="0" width="{width:.6f}" height="24"/>'
            offset += width
        out += '</svg>'

    for en, it, value, cls in (
        ("Net trade revenue", "Guadagno netto trade", net, "fin-retained"),
        ("Lightning routing", "Costi Lightning", routing, "fin-routing"),
        ("Developer fees", "Commissioni sviluppatori", dev, "fin-developer"),
    ):
        pct = f"{value * 100 / gross:.2f}%" if gross else "—"
        out += f'<div class="fin-row"><i class="{cls}"></i>'
        out += label(en, it)
        out += f'<b>{esc(fiat(value) or sats(value))}</b><small>{pct}</small></div>'

    out += '</article><div class="fin-grid">'
    out += '<article>' + label("Net margin", "Margine netto")
    out += f'<strong>{margin}</strong></article>'
    out += tile("Average net / trade", "Netto medio / trade", avg, "fin-average")
    out += '<article>' + label("Losses / settled", "Perdite / regolati")
    count = f"{sum(t['net_msat'] < 0 for t in rows)} / {len(rows)}" if not legacy else "—"
    out += f'<strong>{count}</strong></article></div>'
    out += '<p>' + label(
        "Current BTC valuation. Infrastructure and taxes excluded.",
        "Valutazione BTC corrente. Infrastruttura e imposte escluse."
    ) + '</p></section>'
    return out


def render(
    data,
    age,
    trades,
    period,
    status="all",
    page=1,
    query=None,
    fetch_rates=False,
    operations=None,
    route="/",
    aliases=None,
):
    q = {
        **DEFAULT,
        "period": period,
        "status": status,
        "page": str(page),
        **(query or {}),
    }
    view = q["view"]
    period = q["period"]
    tr = lambda en, it: it if q["lang"] == "it" else en
    tz = ZoneInfo(q["tz"])
    now = datetime.now(tz)
    start, end = bounds(q, now.date())

    def matches(iso):
        return period == "lifetime" or bool(
            iso and start <= date.fromisoformat(iso[:10]) <= end
        )

    currency = q["currency"]
    price, source = display_rate(data, currency, fetch=fetch_rates and route == "/")

    def fiat(msat):
        return (
            f"{Decimal(msat) * price / 100000000000:,.2f} {currency}" if price else None
        )

    def money(msat):
        return sats(msat) + " sat" + (" · " + fiat(msat) if price else "")

    records, incidents = (
        operations
        if operations is not None
        else ([(None, s, t, None) for s, t in trades], [])
    )
    accounting = ledger(data)
    detail = sorted(
        [
            (stamp(t["settled_at"], tz), reference(ref), t)
            for ref, t in accounting.items()
            if matches(stamp(t["settled_at"], tz))
        ],
        key=lambda x: x[0],
        reverse=True,
    )
    rows = [t for _, _, t in detail]
    aggregate = totals(rows)
    legacy = not accounting and data["reconciled"] > 0
    if legacy:
        aggregate = (
            data["periods"].get(period)
            if period == "lifetime"
            or (
                q["tz"] == data.get("timezone", "UTC")
                and datetime.fromisoformat(data["generated_at"]).astimezone(tz).date()
                == now.date()
            )
            else None
        )
    if route == "/accounting.csv":
        if legacy:
            raise ValueError()
        return export(
            ("settled_at", "reference", *KEYS),
            [(d, r, *(t[k] for k in KEYS)) for d, r, t in detail],
        )
    states = Counter()
    volumes = Counter()
    volume = 0
    daily = Counter()
    disputes = []
    trade_rows = []
    choices = {k: set() for k in FILTERS}
    seen_times = []
    missing = 0
    unknown_volume = 0
    undated_completed = 0
    settlement_fallback = 0
    for ref, s, t, seen in records:
        ref = reference(ref)
        created = stamp(t.get("created_at"), tz)
        last = stamp(seen, tz)
        if last:
            seen_times.append(datetime.fromisoformat(last).timestamp())
        code = t.get("fiat_code")
        method = t.get("payment_method")
        kind = str(t.get("kind") or "").upper()
        amount = t.get("amount")
        original = t.get("fiat_amount")
        ds = t.get("disputes") or (
            [{"status": s}] if s in ("dispute", "in-dispute", "disputed") else []
        )
        for dispute in ds:
            opened = dispute.get("created_at")
            active = dispute.get("status") in (
                "initiated",
                "in-progress",
                "dispute",
                "in-dispute",
                "disputed",
            )
            if not active:
                continue
            hold = data.get("holds", {}).get(ref, {})
            expiry = hold.get("expires_at") if hold.get("state") == "OPEN" else None
            urgent = active and (
                hold.get("state") == "ACCEPTED"
                or (expiry and expiry - now.timestamp() <= 3600)
            )
            disputes.append(
                (
                    "CHECK NOW" if urgent else "Verify" if active else "Historical",
                    reference(dispute.get("ref")),
                    ref,
                    dispute.get("status"),
                    stamp(opened, tz),
                    format_duration(elapsed(opened, int(now.timestamp())))
                    if active
                    else None,
                    original,
                    code,
                    amount,
                    hold.get("state")
                    or (
                        "Settled"
                        if stamp(t.get("hold_settled_at"), tz)
                        else "Held at observation"
                        if stamp(t.get("invoice_held_at"), tz)
                        else None
                    ),
                    stamp(expiry, tz),
                    last,
                )
            )
        values = dict(status=s, fiat=code, direction=kind, method=method)
        for k, v in values.items():
            if isinstance(v, str) and v:
                choices[k].add(v)
        if not created:
            missing += 1
        success_date = stamp(t.get("success_at"), tz) if s in COMPLETED else None
        settlement_date = stamp(accounting.get(ref, {}).get("settled_at"), tz)
        # Never use order creation or refreshed last_seen as completion.
        basis = (success_date or settlement_date) if s in COMPLETED else created
        if s in COMPLETED and not basis:
            undated_completed += 1
        if not matches(basis) and operations is not None:
            continue
        states[s] += 1
        if s in COMPLETED:
            if not success_date and settlement_date:
                settlement_fallback += 1
            if type(amount) is int and amount > 0:
                volume += amount
                if basis:
                    daily[basis[:10]] += amount
            else:
                unknown_volume += 1
            if type(original) is int and original > 0:
                volumes[code or "Unknown"] += original
        if route == "/trades.csv" and any(
            q.get(k, "all") != "all"
            and v != q[k]
            and not (k == "status" and q[k] == "completed" and s in COMPLETED)
            for k, v in values.items()
        ):
            continue
        taken = t.get("taken_at")
        success = t.get("success_at") if s in COMPLETED else None
        release = t.get("hold_settled_at")
        durations = t.get("durations") or {}

        def duration(a, b, key):
            value = elapsed(a, b)
            if a is None and b is None:
                value = durations.get(key)
            return format_duration(value if type(value) is int else None)

        verified=accounting.get(ref,{})
        split=None
        outs=verified.get("lightning",{}).get("out",[])
        dev=verified.get("developer_msat")
        if len(outs)==2 and all(type(o.get("fee_msat")) is int for o in outs) and sum(o["fee_msat"] for o in outs)==verified.get("routing_msat") and sum(o.get("amount_msat")==dev for o in outs)==1:
            split=" / ".join(f"{o['fee_msat']/1000:.3f}" for o in sorted(outs,key=lambda x:x.get("amount_msat")==dev))
        trade_rows.append(
            (
                created,
                ref,
                kind,
                s,
                code,
                original,
                amount,
                method,
                t.get("premium"),
                duration(t.get("created_at"), taken, "creation_to_take"),
                duration(taken, success, "total_trade") if s in COMPLETED else None,
                t.get("payment_attempts"),
                accounting.get(ref, {}).get("lightning", {}).get("observed_payments"),
                stamp(taken, tz),
                stamp(success, tz),
                last,
                format_duration(elapsed(taken, release)),
                f"{Decimal(amount) / 100000000:.8f}" if type(amount) is int else None,
                split,
                f"{verified['net_msat']/1000:.3f}" if type(verified.get("net_msat")) is int else None,
                fiat(amount * 1000) if type(amount) is int else None,
            )
        )
    col = 0 if q["sort"] in ("newest", "oldest") else 6
    trade_rows.sort(
        key=lambda row: row[col] or ("" if col == 0 else 0),
        reverse=q["sort"] in ("newest", "largest"),
    )
    if route == "/trades.csv":
        return export(TRADE_HEADERS[:-1], [row[:-1] for row in trade_rows])
    # All historical view URLs now lead to the same operator summary.
    base = {k: v for k, v in q.items() if k not in (*FILTERS, "page", "sort", "view")}
    base["view"] = "overview"
    form = '<form class="filters"><input type="hidden" name="view" value="overview">'
    period_labels = dict(zip(RANGES, (
        tr("Today", "Oggi"), tr("Last 7 days", "Ultimi 7 giorni"),
        tr("Current month", "Mese corrente"), tr("All time", "Tutto lo storico"),
        tr("This week", "Settimana corrente"), tr("This year", "Anno corrente"),
        tr("Choose month", "Scegli mese"), tr("Custom dates", "Date personalizzate"),
    )))
    def dropdown(name, label, values):
        return f'<label>{esc(label)}<select name="{name}">' + "".join(
            f'<option value="{esc(k)}" {"selected" if q.get(name) == k else ""}>{esc(v)}</option>'
            for k, v in values
        ) + "</select></label>"
    form += dropdown("period", tr("Period", "Periodo"), period_labels.items())
    form += dropdown("currency", tr("Currency", "Valuta"), [(v, v) for v in CURRENCIES])
    form += dropdown("lang", tr("Language", "Lingua"), [("en", "English"), ("it", "Italiano")])
    for k in ("theme", "tz", "refresh"):
        form += f'<input type="hidden" name="{k}" value="{esc(q[k])}">'
    for k, label in (("month", tr("Month", "Mese")), ("start", tr("From", "Dal")), ("end", tr("To", "Al"))):
        form += f'<label>{label}<input type="{"month" if k == "month" else "date"}" name="{k}" value="{esc(q.get(k, ""))}"></label>'
    form += f'<button>{tr("Apply", "Applica")}</button></form>'

    def metric(label, primary, secondary="", cls=""):
        return (f'<article class="metric {cls}"><span>{esc(label)}</span>'
                f'<strong>{esc(primary)}</strong>'
                + (f'<small>{esc(secondary)}</small>' if secondary else "") + "</article>")

    def financial(label, value, cls=""):
        if value is None:
            return metric(label, "—", tr("Unavailable", "Non disponibile"), cls)
        return metric(label, sats(value) + " sat", fiat(value) or (
            tr("Quote unavailable", "Quotazione non disponibile") if currency != "SATS" else ""
        ), cls)

    completed = sum(states[k] for k in COMPLETED)
    count_text = str(completed)
    if period == "lifetime":
        # The accounting feed is an independent count of actual completed orders.
        count_text = str(data["completed"])
    known_verified = len(rows) if not legacy else (aggregate or {}).get("trades")
    body = '<section class="summary"><div class="section-title"><h2>' + tr("Trade summary", "Riepilogo scambi") + "</h2>"
    body += '<span>' + esc(tr("All time", "Tutto lo storico") if period == "lifetime" else f"{start:%d/%m/%Y} – {end:%d/%m/%Y}") + '</span></div>'
    body += '<div class="hero-metrics">'
    body += metric(tr("Completed trades", "Scambi completati"), count_text,
                   tr("Recorded in trade history", "Registrati nello storico") if period != "lifetime" else tr("Accounting input: all completed", "Fonte contabile: tutti i completati"))
    body += metric(tr("Recorded trade volume", "Volume scambiato registrato"), f"{volume:,} sat",
                   f"{Decimal(volume) / 100000000:.8f} BTC" + (" · " + fiat(volume * 1000) if price else ""))
    body += financial(tr("Net trade earnings", "Guadagno netto scambi"),
                      aggregate["net_msat"] if aggregate is not None else None, "net" if aggregate is None or aggregate["net_msat"] >= 0 else "negative")
    body += '</div><div class="cost-metrics">'
    for k, en, it in (("gross_msat", "Gross fees", "Commissioni incassate"),
                      ("developer_msat", "Developer fees", "Commissioni sviluppatori"),
                      ("routing_msat", "Lightning costs", "Costi Lightning")):
        body += financial(tr(en, it), aggregate[k] if aggregate is not None else None)
    body += '</div><p class="note">' + esc(tr(
        f"Verified financial records in period: {known_verified if known_verified is not None else '—'}. Lifetime: {data['reconciled']} of {data['completed']} completed verified; {data['completed'] - data['reconciled']} not yet verified. Net excludes infrastructure and taxes.",
        f"Scambi con ricavi verificati nel periodo: {known_verified if known_verified is not None else '—'}. Totale storico: {data['reconciled']} su {data['completed']} completati verificati; {data['completed'] - data['reconciled']} non ancora verificati. Il netto esclude infrastruttura e imposte."
    )) + '</p>'
    if legacy:
        body += '<p class="note">' + tr("Aggregate snapshot only; detail and exports unavailable.", "Solo dati aggregati; dettagli ed esportazioni non disponibili.") + '</p>'
    if undated_completed or settlement_fallback or unknown_volume or (period=="lifetime" and completed != data["completed"]):
        body += '<p class="note">' + esc(tr(
            f"History: {completed} completed in selection; {undated_completed} without completion or settlement date (all time only); {settlement_fallback} use escrow settlement date; {unknown_volume} without volume.",
            f"Storico: {completed} completati nel periodo; {undated_completed} senza data di completamento o rilascio (solo nello storico totale); {settlement_fallback} datati al rilascio escrow; {unknown_volume} senza importo."
        )) + '</p>'
    body += '</section>'
    by_day = defaultdict(int)
    for d, ref, t in detail:
        by_day[d[:10]] += t["net_msat"]
    body += '<section class="chart-section">' + chart(tr("Daily net earnings", "Guadagno netto giornaliero"),
        {d: Decimal(v) / 1000 for d, v in sorted(by_day.items())}, "sat", tr) + '</section>'
    body += '<section><div class="section-title"><h2>' + tr("Most used Lightning channels", "Canali Lightning più utilizzati") + '</h2></div>'
    resolved_aliases = {**(aliases or {}), **{
            int(k): v for k, v in
            data.get("channel_aliases", {}).items()
            if isinstance(k, str)
            and re.fullmatch(r"[1-9][0-9]{0,19}", k)
            and int(k) < 2**64
            and isinstance(v, str)
            and 0 < len(v.strip()) <= 128
            and all(c.isprintable() for c in v)
        }}
    body += channel_ranking(rows, resolved_aliases, tr) if not legacy else '<p>' + tr("No channel details.", "Dettagli canali non disponibili.") + '</p>'
    body += '</section><section><div class="section-title"><h2>' + tr("Open disputes", "Dispute in corso") + f' <span class="count">{len(disputes)}</span></h2></div>'
    if disputes:
        body += table(tuple(tr(en,it) for en,it in (
            ("Dispute", "Disputa"), ("Order", "Ordine"), ("Status", "Stato"), ("Opened", "Apertura"),
            ("Fiat", "Fiat"), ("Currency", "Valuta"), ("Sats", "Sats"),
            ("Escrow", "Escrow"), ("Last seen", "Ultima osservazione"))),
            [(r[1],r[2],r[3],r[4],r[6],r[7],r[8],r[9],r[11]) for r in disputes])
        if any(r[0]=="CHECK NOW" for r in disputes):
            body += '<p class="loss">' + tr("Check pending holds immediately in Bosstro.", "Verifica subito gli escrow pendenti in Bosstro.") + '</p>'
    else:
        body += '<p class="empty">' + tr("No open disputes observed.", "Nessuna disputa aperta rilevata.") + '</p>'
    body += '<p class="note">' + tr("Latest observations across all dates. Confirm current dispute state in Bosstro.", "Ultime osservazioni di tutto lo storico. Verifica lo stato attuale in Bosstro.") + '</p></section>'
    # Completed trades only in HTML; CSV remains backward compatible with explicit filters.
    completed_rows = sorted((r for r in trade_rows if r[3] in COMPLETED),
                            key=lambda r: r[14] or stamp(accounting.get(r[1], {}).get("settled_at"), tz) or "", reverse=True)
    offset = (int(q["page"]) - 1) * 10
    body += '<section><div class="section-title"><h2>' + tr("Completed trade history", "Storico scambi completati") + '</h2><div class="actions">'
    body += f'<a class="download" href="/trades.csv?{esc(urlencode({**base, "status":"completed"}))}">CSV · {tr("Trades", "Scambi")}</a>'
    if not legacy:
        body += f'<a class="download" href="/accounting.csv?{esc(urlencode(base))}">CSV · {tr("Earnings", "Ricavi")}</a>'
    body += '</div></div>'
    history_html = table(tuple(tr(en,it) for en,it in (
        ("Completed", "Completato"), ("Reference", "Riferimento"), ("Side", "Tipo"),
        ("Fiat", "Fiat"), ("Currency", "Valuta"), ("Sats", "Sats"),
        ("Payment method", "Pagamento"), ("Duration", "Durata"), ("Net sat", "Netto sat"))),
        [(r[14] or stamp(accounting.get(r[1],{}).get("settled_at"),tz), r[1], r[2], r[5], r[4], r[6], r[7], r[10], r[19]) for r in completed_rows[offset:offset+10]])

    for r in completed_rows[offset:offset+10]:
        cell = "<td>" + esc(r[1]) + "</td>"
        expanded = (
            "<td>" + esc(r[1])
            + trade_channel_details(
                accounting.get(r[1], {}), resolved_aliases, tr
            ) + "</td>"
        )
        history_html = history_html.replace(cell, expanded, 1)
    body += history_html
    body += '<div class="pagination">'
    if int(q["page"]) > 1:
        body += f'<a href="{link(base, page=int(q["page"])-1)}">← {tr("Previous", "Precedente")}</a>'
    if offset + 10 < len(completed_rows):
        body += f'<a href="{link(base, page=int(q["page"])+1)}">{tr("Next", "Successiva")} →</a>'
    body += '</div></section>'
    freshness = tr("Data older than 15 minutes", "Dati aggiornati oltre 15 minuti fa") if age > 900 else tr("Snapshot", "Aggiornamento")
    quote = ("BTC / " + currency + " " + str(price) + " · " + source if price else
             tr("Fiat quote unavailable", "Quotazione fiat non disponibile") if currency != "SATS" else "")
    return f"""<!doctype html><html lang="{q['lang']}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Mostro · {tr("Trade summary", "Riepilogo scambi")}</title><link rel="icon" href="/mark.svg"><link rel="stylesheet" href="/style.css"><script defer src="/prefs.js"></script></head>
<body class="{q['theme']}"><main class="single"><header><h1><img src="/mark.svg" width="36" alt=""> MOSTRO <span>ADMIN MONITOR</span></h1><a href="{link(q)}">↻ {tr("Refresh", "Aggiorna")}</a></header>{form}
<p class="snapshot">{esc(freshness)} · {esc(stamp(data["generated_at"], tz))} {esc(" · " + quote if quote else "")}</p>{body}<footer>{tr("Read only", "Sola lettura")} · Mostro Admin Monitor</footer></main></body></html>"""


def degraded_health(summary, history, q):
    """Report independent failures without exposing exception text or file paths."""
    tz = ZoneInfo(q["tz"])
    errors = (
        OSError,
        ValueError,
        LookupError,
        TypeError,
        AttributeError,
        sqlite3.Error,
        ArithmeticError,
        RecursionError,
    )
    try:
        data, age = load_summary(summary)
        ledger(data)
        feed = "Snapshot age " + format_duration(max(0, int(age)))
    except errors:
        feed = "Unavailable or invalid"
    timeline = ""
    try:
        records, items = history_data(history)
        timeline = incidents_panel(items, tz)
        state = f"{len(records)} observations"
    except errors:
        state = "Unavailable or invalid"
    return (
        '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/style.css"><title>Health</title><main><h1>Health · degraded</h1><p>Some data could not be rendered. Check the input feeds.</p>'
        + cards([("Accounting", feed), ("History", state)])
        + timeline
        + '<a href="/">Overview</a></main>'
    )


def handler(summary, history, port, alias_path=None):
    class Handler(BaseHTTPRequestHandler):
        timeout = 8

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.headers.get("Host") not in {
                f"localhost:{port}",
                f"127.0.0.1:{port}",
            } or self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
                self.send_error(403)
                return
            try:
                url = urlsplit(self.path)
            except ValueError:
                self.send_error(400)
                return
            assets = {
                "/style.css": "text/css",
                "/prefs.js": "text/javascript",
                "/mark.svg": "image/svg+xml",
            }
            status = 200
            if url.path in assets:
                body = (
                    Path(__file__).with_name(url.path[1:])
                    if Path(__file__).with_name(url.path[1:]).is_file()
                    else Path(__file__).resolve().parent.parent / "static" / url.path[1:]
                ).read_text()
                mime = assets[url.path]
            elif url.path in ("/", "/accounting.csv", "/trades.csv"):
                try:
                    q = options(url.query)
                except (ValueError, KeyError, OverflowError):
                    self.send_error(400)
                    return
                try:
                    data, age = load_summary(summary)
                    body = render(
                        data,
                        age,
                        [],
                        q["period"],
                        q.get("status", "all"),
                        int(q["page"]),
                        q,
                        True,
                        history_data(history),
                        url.path,
                        load_aliases(alias_path or Path(summary).with_name("channel_aliases.json")),
                    )
                    mime = "text/html" if url.path == "/" else "text/csv"
                except (
                    OSError,
                    ValueError,
                    LookupError,
                    TypeError,
                    AttributeError,
                    sqlite3.Error,
                    ArithmeticError,
                    RecursionError,
                ):
                    body, mime, status = "Dashboard data unavailable", "text/plain", 503
                    if q["view"] == "health" and url.path == "/":
                        body, mime, status = (
                            degraded_health(summary, history, q),
                            "text/html",
                            200,
                        )
            else:
                self.send_error(404)
                return
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            if mime == "text/csv":
                self.send_header(
                    "Content-Disposition",
                    "attachment; filename=mostro-" + url.path[1:],
                )
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'self'; img-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            )
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(raw)

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", required=True)
    parser.add_argument("--history", required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--aliases", help="Local channel ID to alias JSON map; defaults to channel_aliases.json beside summary")
    args = parser.parse_args()
    with HTTPServer(
        ("127.0.0.1", args.port), handler(args.summary, args.history, args.port, args.aliases)
    ) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
