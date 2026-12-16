"""Local-only Mostro operator console. Run behind an SSH tunnel."""
import argparse
import html
import json
import sqlite3
from pathlib import Path
from contextlib import closing
from datetime import datetime, timezone, date
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit, parse_qs

PERIODS = ("today", "last_7_days", "month", "lifetime")
KEYS = ("gross_msat", "developer_msat", "routing_msat", "net_msat")

def load_summary(path):
    data = json.loads(Path(path).read_text())
    if type(data["schema"]) is not int or data["schema"] not in (1, 2):
        raise ValueError("Unsupported accounting schema")
    if not 0 <= data["reconciled"] <= data["completed"]:
        raise ValueError("Invalid coverage")
    for period in PERIODS:
        p = data["periods"][period]
        if any(type(p[k]) is not int for k in KEYS):
            raise ValueError("Invalid totals")
        if min(p[k] for k in KEYS[:3]) < 0 or p["net_msat"] != p["gross_msat"] - p["developer_msat"] - p["routing_msat"]:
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
        where = "" if status == "all" else (" WHERE status IN ('success','completed-by-admin')" if status == "completed" else " WHERE status = ?")
        params = () if status in ("all", "completed") else (status,)
        rows = db.execute("SELECT status,payload FROM trade_history" + where + " ORDER BY last_seen DESC LIMIT 100 OFFSET ?", (*params, (page-1)*100)).fetchall()
    return [(status, json.loads(payload)) for status, payload in rows]

def esc(value):
    return html.escape(str(value if value is not None else "—"))

def sats(value):
    sign = "-" if value < 0 else ""
    whole, fraction = divmod(abs(value), 1000)
    return f"{sign}{whole:,}.{fraction:03d}"

def custom_period(data, start, end):
    tz = ZoneInfo(data.get("timezone") or "UTC")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last:
        raise ValueError("Invalid date range")
    selected = []
    for trade in data["trades"].values():
        if any(type(trade[k]) is not int for k in (*KEYS, "settled_at")):
            raise ValueError("Invalid trade")
        if min(trade[k] for k in KEYS[:3]) < 0 or trade["net_msat"] != trade["gross_msat"] - trade["developer_msat"] - trade["routing_msat"]:
            raise ValueError("Invalid trade balance")
        if first <= datetime.fromtimestamp(trade["settled_at"], tz).date() <= last:
            selected.append(trade)
    return dict({k:sum(t[k] for t in selected) for k in KEYS}, trades=len(selected), losses=sum(t["net_msat"] < 0 for t in selected))

def render(data, age, trades, period, status="all", page=1, query=None):
    p = data["periods"][period]
    links = " ".join(f'<a class="{"selected" if k == period else ""}" href="/?period={k}">{k.replace("_", " ").title()}</a>' for k in PERIODS)
    metrics = "".join(f'<div class="metric"><small>{label}</small><strong>{sats(p[key])}</strong><small>sats</small></div>' for label,key in zip(("Gross fees","Developer fees","Routing costs","Net revenue"),KEYS))
    from urllib.parse import urlencode
    base = dict(query or {})
    filters = " ".join('<a href="/?' + esc(urlencode(dict(base,status=k,page=1))) + '#trades">' + label + '</a>' for k,label in (("completed","Completed"),("all","All"),("canceled","Canceled"),("expired","Expired"),("pending","Pending")))
    paging = " ".join('<a href="/?' + esc(urlencode(dict(base,status=status,page=n))) + '#trades">' + label + '</a>' for n,label in ((max(1,page-1),"Previous"),(page+1,"Next")))
    rows = "".join("<tr>" + "".join(f"<td>{esc(v)}</td>" for v in (status,t.get("kind"),t.get("fiat_code"),t.get("fiat_amount"),t.get("amount"),t.get("payment_method"))) + "</tr>" for status,t in trades)
    scale = max(1, *(abs(p[k]) for k in KEYS))
    bars = "".join(f'<tr><th>{label}</th><td><meter min="0" max="{scale}" value="{abs(p[key])}"></meter></td><td>{sats(p[key])} sats</td></tr>' for label,key in zip(("Gross","Developer","Routing","Net"),KEYS))
    coverage = f'{data["reconciled"]}/{data["completed"]}'
    freshness = "STALE" if age > 180 else "RECENT"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Mostro Operator Console</title><link rel="stylesheet" href="/style.css"></head><body><header><b>MOSTRO<span> / </span>OPERATOR</b><small>PRIVATE CONSOLE · READ ONLY</small></header><aside><b>OPERATOR CONSOLE</b><a href="#overview">Overview</a><a href="#accounting">Accounting</a><a href="#trades">Trades</a><a href="#lightning">Lightning</a></aside><main id="overview"><div id="accounting" class="eyebrow">01 / ACCOUNTING</div><h1>Node economics</h1><nav>{links}</nav><form method="get"><input type="hidden" name="period" value="custom"><label>From <input type="date" name="start" required></label> <label>To <input type="date" name="end" required></label> <button>Apply</button></form><p>Verified trades in period: {esc(p.get("trades"))}</p><div class="metrics">{metrics}</div><p class="note">Lifetime reconciliation: {coverage} · {freshness} · {esc(data["generated_at"])} · {esc(data.get("timezone") or "UTC (legacy default)")}</p><p>Current EUR value: {esc(p.get("eur_current"))} · Net revenue excludes infrastructure costs and taxes.</p><table class="balance">{bars}</table><div id="trades" class="eyebrow">02 / TRADE HISTORY</div><h2>Latest observed trades</h2><p>Observed history · independent of accounting period · page {page} · {esc(status)}</p><nav>{filters}</nav><div class="scroll"><table><thead><tr><th>Status</th><th>Side</th><th>Currency</th><th>Fiat</th><th>Sats</th><th>Method</th></tr></thead><tbody>{rows}</tbody></table></div><nav>{paging}</nav><div id="lightning" class="eyebrow">03 / LIGHTNING</div><p>Channel attribution unavailable in this prototype.</p></main></body></html>"""

CSS = """*{box-sizing:border-box}body{margin:0;background:#111612;color:#e1e9df;font:15px system-ui,sans-serif}header{border-bottom:1px solid #344538;padding:22px 5%;display:flex;justify-content:space-between;flex-wrap:wrap;gap:12px}header b{letter-spacing:2px}header span,.eyebrow{color:#9edb73}small,.note,p{color:#aab9a9}main{max-width:1200px;margin:auto;padding:32px 5%}h1{font-size:36px;margin:8px 0 24px}h2{margin:8px 0}.eyebrow{font:12px monospace;letter-spacing:2px;margin-top:32px}nav{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:18px}a{color:#c4d6bd;text-decoration:none;padding:8px 12px;border:1px solid #344538}a.selected{background:#9edb73;color:#111612}.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));border:1px solid #344538}.metric{padding:18px;border:1px solid #344538;display:grid;gap:8px}.metric strong{font: bold 25px monospace;color:#f4a64a}.metric:last-child strong{color:#9edb73}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px}td,th{text-align:left;padding:12px;border-bottom:1px solid #344538}th{color:#9edb73;font:12px monospace}meter{width:100%;accent-color:#9edb73}.balance td:last-child{text-align:right;font-family:monospace}.balance th{width:100px}aside{position:fixed;top:85px;left:0;bottom:0;width:210px;padding:24px 16px;border-right:1px solid #344538;display:flex;flex-direction:column;gap:12px}aside b{font:11px monospace;color:#9edb73}aside a{border:0}main{margin-left:210px;max-width:none;padding:24px 4%}input,button{background:#202b22;color:#e1e9df;border:1px solid #52664d;padding:9px;border-radius:3px;color-scheme:dark}button{cursor:pointer}form{display:flex;flex-wrap:wrap;gap:10px;align-items:center}meter{min-width:180px;height:18px}.balance td:nth-child(2){width:65%}tbody tr:hover{background:#202b22}@media(max-width:800px){aside{position:static;width:auto;flex-direction:row;flex-wrap:wrap;border-right:0}main{margin:0}aside b{display:none}}"""

def handler(summary, history, port):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Host") not in {f"localhost:{port}", f"127.0.0.1:{port}"}:
                self.send_error(403)
                return
            url = urlsplit(self.path)
            if url.path == "/style.css":
                body, mime, status = CSS, "text/css", 200
            elif url.path == "/":
                period = parse_qs(url.query).get("period", ["month"])[0]
                if period not in (*PERIODS, "custom"):
                    self.send_error(400)
                    return
                try:
                    data, age = load_summary(summary)
                    if period == "custom":
                        q = parse_qs(url.query)
                        data["periods"]["custom"] = custom_period(data, q["start"][0], q["end"][0])
                    q = parse_qs(url.query)
                    status = q.get("status", ["completed"])[0]
                    page = int(q.get("page", ["1"])[0])
                    if status not in ("all","completed","canceled","expired","pending") or not 1 <= page <= 10000:
                        self.send_error(400)
                        return
                    base = {k:q[k][0] for k in ("period","start","end") if k in q}
                    body = render(data, age, load_trades(history,status,page), period,status,page,base)
                    mime, status = "text/html", 200
                except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, ZoneInfoNotFoundError, OverflowError):
                    body, mime, status = "Dashboard data unavailable", "text/plain", 503
            else:
                self.send_error(404)
                return
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(raw)
    return Handler

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", required=True)
    parser.add_argument("--history", required=True)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    with HTTPServer(("127.0.0.1", args.port), handler(args.summary, args.history, args.port)) as server:
        server.serve_forever()

if __name__ == "__main__":
    main()
