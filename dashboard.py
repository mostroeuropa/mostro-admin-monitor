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
    tz=ZONES,
    refresh=("0", "30", "60", "300", "900"),
    sort=("newest", "oldest", "largest", "smallest"),
)
DEFAULT = dict(
    view="overview",
    period="month",
    theme="dark",
    currency="SATS",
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


def chart(title, series, unit):
    pairs = list(series.items())
    if not pairs:
        return f"<article><h2>{esc(title)}</h2>No dated observations</article>"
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
    return f'<article><h2>{esc(title)}</h2><small>■ {unit} / observed day · red = negative</small><div class="scroll">{svg}</svg></div></article>'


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
):
    q = {
        **DEFAULT,
        "period": period,
        "status": status,
        "page": str(page),
        **(query or {}),
    }
    view = q["view"]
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
        basis=created
        if view=="trades" and q.get("status")=="completed" and s in COMPLETED:
            basis=stamp(t.get("success_at"),tz) or stamp(accounting.get(ref,{}).get("settled_at"),tz) or created
        if not matches(basis) and operations is not None:
            continue
        states[s] += 1
        if s in COMPLETED:
            if type(amount) is int and amount > 0:
                volume += amount
                if created:
                    daily[created[:10]] += amount
            else:
                unknown_volume += 1
            if type(original) is int and original > 0:
                volumes[code or "Unknown"] += original
        if any(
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
    base = {k: v for k, v in q.items() if k not in (*FILTERS, "page", "sort")}
    nav = "".join(
        f'<a class="{"active" if view == k else ""}" href="{link(base, view=k)}"><b>{symbol}</b>{k.title()}</a>'
        for k, symbol in VIEWS.items()
    )
    form = f'<form><input type="hidden" name="view" value="{view}">'
    for k in ("period", "currency", "theme", "tz", "refresh"):
        if k in ("period", "currency") or view == "settings":
            form += select(q, k, OPTIONS[k])
        else:
            form += f'<input type="hidden" name="{k}" value="{esc(q[k])}">'
    for k in ("month", "start", "end"):
        form += f'<label>{k.title()}<input type="{"month" if k == "month" else "date"}" name="{k}" value="{esc(q.get(k, ""))}"></label>'
    if view == "trades":
        choices["status"].add("completed")
        for k in FILTERS:
            form += select(q, k, ["all", *sorted(choices[k])])
        form += select(q, "sort", OPTIONS["sort"])
    form += (
        "<button>Save defaults</button></form>"
        if view == "settings"
        else "<button>Apply</button></form>"
    )

    def freshness(seconds):
        if seconds is None or seconds < -30:
            return "Unknown"
        return ("Stale · " if seconds > 900 else "Recent · ") + format_duration(
            max(0, int(seconds))
        )

    health = cards(
        [
            ("Accounting", freshness(age)),
            (
                "Last order observation",
                freshness(now.timestamp() - max(seen_times) if seen_times else None),
            ),
            ("LND incidents · all", len(incidents)),
            ("Dispute observations · all", len(disputes)),
        ]
    )
    coverage = f"{data['reconciled']} / {data['completed']}"
    body = ""
    if view in ("overview", "accounting", "reports"):
        body += f"<h2>Escrow settlements · {esc(period.replace('_', ' '))}</h2><p>Lifetime reconciliation {coverage} · {data['completed'] - data['reconciled']} unresolved. Net excludes infrastructure and taxes.</p>"
        if view in ("reports", "accounting") and data.get("unresolved"):
            body += distribution(
                "Lifetime reconciliation exceptions", data["unresolved"]
            )
        if legacy:
            body += "<p>Aggregate snapshot only. Detail, exports and unsupported periods unavailable.</p>"
        if aggregate:
            gross, dev, routing, net = [aggregate[k] for k in KEYS]
            if view == "overview":
                body += financial_overview(gross, dev, routing, net, rows, legacy, fiat)
            else:
                body += cards(
                    [
                        (k, money(v))
                        for k, v in zip(
                            ("Gross fees", "Developer", "Lightning cost", "Net revenue"),
                            (gross, dev, routing, net),
                        )
                    ]
                    + [
                        ("Net / gross", f"{net * 100 / gross:.2f}%" if gross else None),
                        (
                            "Losses / settled",
                            f"{sum(t['net_msat'] < 0 for t in rows)} / {len(rows)}"
                            if not legacy
                            else None,
                        ),
                    ]
                )
        by_day = defaultdict(list)
        for d, r, t in detail:
            by_day[d[:10]].append(t)
        trend = {
            d: Decimal(totals(by_day[d])["net_msat"]) / 1000 for d in sorted(by_day)
        }
        body += '<div class="grid">' + chart("Net revenue", trend, "sats")
        if view == "overview":
            body += (
                chart(
                    "Completed volume · creation date",
                    dict(sorted(daily.items())),
                    "sats",
                )
                + "</div>"
            )
            body += "<h2>Orders by creation date</h2>" + cards(
                [
                    ("Completed", sum(states[k] for k in COMPLETED)),
                    ("Pending", states["pending"]),
                    ("Canceled", sum(v for k, v in states.items() if "canceled" in k)),
                    ("Expired", states["expired"]),
                    ("Known volume", money(volume * 1000)),
                    ("Bitcoin", f"{Decimal(volume) / 100000000:.8f} BTC"),
                ]
            )
            body += (
                f'<p>{missing} undated orders included only in lifetime · {unknown_volume} completed without a known BTC amount.</p><div class="grid">'
                + distribution("Order states", states)
                + distribution("Original fiat volume", volumes)
                + "</div>"
                + health
            )
            if incidents:
                body += incidents_panel(incidents[:1], tz, True)
            if aggregate:
                body += distribution(
                    "Fee components · msat",
                    {"Developer": dev, "Routing": routing, "Retained": max(net, 0)},
                )
            if trades:
                body += table(TRADE_HEADERS, trade_rows[:5])
        else:
            body += (
                distribution(
                    "Fees · msat",
                    {"Gross": gross, "Developer": dev, "Routing": routing},
                )
                if aggregate
                else ""
            ) + "</div>"
            if not legacy:
                body += f'<a class="download" href="/accounting.csv?{esc(urlencode(base))}">Export all settlements · CSV (msat)</a>'
                body += "<h2>Daily subtotals · sats</h2>" + table(
                    (
                        "Day",
                        "Count",
                        "Gross",
                        "Developer",
                        "Routing",
                        "Net",
                        "Current value",
                    ),
                    [
                        (
                            day,
                            len(ts),
                            *(sats(v) for v in totals(ts).values()),
                            fiat(totals(ts)["net_msat"]),
                        )
                        for day, ts in by_day.items()
                    ],
                )
                body += "<h2>Settlement ledger · sats</h2>" + table(
                    (
                        "Settled",
                        "Reference",
                        "Gross",
                        "Developer",
                        "Routing",
                        "Net",
                        "Current value",
                        "Net msat",
                    ),
                    [
                        (
                            d,
                            r,
                            *(sats(t[k]) for k in KEYS),
                            fiat(t["net_msat"]),
                            t["net_msat"],
                        )
                        for d, r, t in detail
                    ],
                    7,
                )
    elif view == "trades":
        offset = (page - 1) * 50
        body += f'<p>{len(trade_rows)} orders · completed filter uses payout date (fallback: settlement, then creation); otherwise creation date · {missing} undated across history. One snapshot per order. The order counter is not a verified retry count. Verified payments include developer legs.</p><a class="download" href="/trades.csv?{esc(urlencode(q))}">Export all matches · CSV</a>'
        body += table(TRADE_HEADERS, trade_rows[offset : offset + 50])
        if page > 1:
            body += f'<a href="{link(q, page=page - 1)}">← Previous</a> '
        body += f" Page {page} "
        if offset + 50 < len(trade_rows):
            body += f'<a href="{link(q, page=page + 1)}">Next →</a>'
    elif view == "lightning":
        body += lightning_panel(rows) if not legacy else "No settlement detail"
    elif view == "health":
        body += health + incidents_panel(incidents, tz)
    elif view == "disputes":
        body += (
            '<p>All historical observations. Confirm current state in <a rel="noreferrer" href="https://mostro.network/docs-english/clients.html">Bosstro</a>. Open invoice expiry is not an accepted HTLC deadline. Verify accepted holds immediately.</p>'
            + table(
                (
                    "Review",
                    "Dispute",
                    "Order",
                    "Status",
                    "Opened",
                    "Since opening",
                    "Fiat",
                    "Currency",
                    "Sats",
                    "Escrow",
                    "Open invoice expiry",
                    "Last seen",
                ),
                disputes,
            )
        )
    elif view == "settings":
        body += "<p>Defaults are stored in this browser. Refresh is in seconds, 0 disables it. Week begins Monday. Choose previous month for a specific month, or custom for inclusive dates.</p>"
    else:
        body += '<article><h2>Mostro · Bitcoin peer to peer</h2><p>Mostro coordinates peer-to-peer Bitcoin trades over Nostr, using Lightning for escrow and settlement.</p><a rel="noreferrer" href="https://mostro.network/">Official project ↗</a><p>Independent operator console · MostroEuropa · MIT · 0.4.0 RC</p></article>'
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{view.title()} · Mostro</title><link rel="icon" href="/mark.svg"><link rel="stylesheet" href="/style.css"><script defer src="/prefs.js"></script></head>
<body class="{q["theme"]}"><aside><h1><img src="/mark.svg" width="32" alt=""> MOSTRO</h1><nav>{nav}</nav><small>EUROPA / 0.4.0 RC</small></aside><main><header><h1>{view.title()}</h1><small>● READ ONLY · {esc(q["tz"])}</small><a href="{link(q)}">↻ Refresh</a></header>{form}
<p>{esc(freshness(age))} · Snapshot {esc(stamp(data["generated_at"], tz))} · {esc("BTC / " + currency + " " + str(price) + " · current valuation · " + source if price else currency + " · quote unavailable" if currency != "SATS" else "Sats only")}</p>{body}</main></body></html>"""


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


def handler(summary, history, port):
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
                body = Path(__file__).with_name(url.path[1:]).read_text()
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
    args = parser.parse_args()
    with HTTPServer(
        ("127.0.0.1", args.port), handler(args.summary, args.history, args.port)
    ) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
