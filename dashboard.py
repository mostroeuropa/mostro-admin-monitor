"""Local-only Mostro operator console. Run behind an SSH tunnel."""
import argparse
import csv
import io
import time
import urllib.request
import html
import json
import sqlite3
from pathlib import Path
from contextlib import closing
from datetime import datetime, timezone, date
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit, parse_qs, urlencode
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from datetime import timedelta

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

def revenue_chart(data, period, query):
    tz = ZoneInfo(data.get("timezone") or "UTC")
    now = datetime.fromisoformat(data["generated_at"]).astimezone(tz).date()
    start = {"today":now, "last_7_days":now-timedelta(days=6), "month":now.replace(day=1)}.get(period)
    end = now
    if period == "custom":
        start, end = date.fromisoformat(query["start"]), date.fromisoformat(query["end"])
    daily = defaultdict(int)
    for t in data.get("trades", {}).values():
        day = datetime.fromtimestamp(t["settled_at"],tz).date()
        if (start is None or day >= start) and day <= end:
            daily[day] += t["net_msat"]
    if not daily:
        return "<p>No verified revenue in this period.</p>"
    points = sorted(daily.items())
    scale = max(1, *(abs(v) for _,v in points))
    width, height = 640, 230
    low = min(0, *(v for _,v in points))
    high = max(1, *(v for _,v in points))
    def y(v):
        return 15 + (high-v)*170/(high-low)
    coords = [(35+(d-points[0][0]).days*570/max(1,(points[-1][0]-points[0][0]).days),y(v)) for d,v in points]
    line = " ".join(f"{x:.2f},{yy:.2f}" for x,yy in coords)
    grid = "".join(f'<line x1="35" x2="605" y1="{y(v):.2f}" y2="{y(v):.2f}" stroke="currentColor" opacity=".15"/>' for v in (low,0,high))
    dots = "".join(f'<circle cx="{x:.2f}" cy="{yy:.2f}" r="4" fill="#94c83f"><title>{d.isoformat()}: {sats(v)} sats</title></circle>' for (x,yy),(d,v) in zip(coords,points))
    return f'<svg class="revenue-svg" viewBox="0 0 {width} {height}" role="img" aria-label="Daily net revenue">{grid}<polyline points="{line}" fill="none" stroke="#94c83f" stroke-width="3"/>{dots}<text x="35" y="210" fill="currentColor" font-size="12">{points[0][0]}</text><text x="605" y="210" text-anchor="end" fill="currentColor" font-size="12">{points[-1][0]}</text></svg><p>Range: {sats(low)} to {sats(high)} sats</p>'

CURRENCIES = ("SATS","EUR","USD","GBP","CHF","BRL","ARS","MXN","JPY","CAD","AUD","INR","CLP","COP","PLN","SEK")
_RATE_CACHE = {}

def display_rate(data, currency, now=None, fetch=False):
    from accounting import rate_price
    now = time.time() if now is None else now
    if currency == "SATS" or currency not in CURRENCIES:
        return None, ""
    if currency == "EUR":
        rate = data.get("rate")
        price = rate_price(rate, now)
        if price is not None:
            return price, "Kraken · " + datetime.fromtimestamp(rate["timestamp"],timezone.utc).isoformat()
    cached = _RATE_CACHE.get(currency)
    if cached and 0 <= now-cached[0] <= 300:
        return cached[1], cached[2]
    if not fetch:
        return None, ""
    try:
        # Only a public currency identifier is transmitted; no trade data.
        with urllib.request.urlopen("https://api.coinbase.com/v2/prices/BTC-"+currency+"/spot",timeout=3) as response:
            quote = json.loads(response.read(32768))["data"]
        price = Decimal(quote["amount"])
        if quote["base"] != "BTC" or quote["currency"] != currency or not price.is_finite() or not 0 < price <= Decimal("1e15"):
            raise ValueError("Invalid quote")
        source = "Coinbase spot · fetched " + datetime.fromtimestamp(now,timezone.utc).isoformat()
        _RATE_CACHE[currency] = (now,price,source)
        return price,source
    except (OSError, ValueError, KeyError, TypeError, InvalidOperation):
        return None,""

def selected_accounting(data, period, query):
    tz = ZoneInfo(data.get("timezone") or "UTC")
    end = datetime.fromisoformat(data["generated_at"]).astimezone(tz).date()
    start = {"today":end,"last_7_days":end-timedelta(days=6),"month":end.replace(day=1)}.get(period)
    if period == "custom":
        start,end = date.fromisoformat(query["start"]),date.fromisoformat(query["end"])
    result = []
    for t in data.get("trades",{}).values():
        if any(type(t[k]) is not int for k in (*KEYS,"settled_at")) or min(t[k] for k in KEYS[:3]) < 0 or t["net_msat"] != t["gross_msat"]-t["developer_msat"]-t["routing_msat"]:
            raise ValueError("Invalid trade accounting")
        day = datetime.fromtimestamp(t["settled_at"],tz).date()
        if (start is None or day >= start) and day <= end:
            result.append((day,t))
    return sorted(result,key=lambda item:item[0],reverse=True)

def accounting_csv(records):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["settlement_date",*KEYS])
    for day,t in records:
        writer.writerow([day.isoformat(),*(t[k] for k in KEYS)])
    return output.getvalue()

def operational_data(path):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri,uri=True,timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        records = [(ref,status,json.loads(payload)) for ref,status,payload in db.execute("SELECT ref,status,payload FROM trade_history")]
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        incident = None
        if "lnd_incident_state" in tables:
            row = db.execute("SELECT payload FROM lnd_incident_state WHERE id=1").fetchone()
            incident = json.loads(row[0]) if row else None
    return records,incident

def operational_panels(records, incident):
    volumes = defaultdict(int)
    disputes = []
    for ref,status,t in records:
        if status in ("success","completed-by-admin") and type(t.get("fiat_amount")) is int and t["fiat_amount"] > 0:
            volumes[str(t.get("fiat_code") or "Unknown")] += t["fiat_amount"]
        if status in ("dispute","in-dispute","disputed"):
            disputes.append((ref,status,t))
    volume = "<article><h2>Observed completed volume · lifetime</h2><table>"+ "".join("<tr><th>"+esc(c)+"</th><td>"+esc(f"{v:,}")+"</td></tr>" for c,v in sorted(volumes.items()))+"</table></article>"
    rows = "".join("<tr>"+"".join("<td>"+esc(v)+"</td>" for v in (ref,status,t.get("fiat_amount"),t.get("fiat_code"),t.get("amount"),t.get("payment_state")))+"</tr>" for ref,status,t in disputes)
    dispute = f'<h2>Disputes</h2><p>{len(disputes)} matching observed records. Historical monitor state is not authoritative; verify in Bosstro. Hold invoice expiry is not available.</p><table><thead><tr><th>Reference</th><th>Status</th><th>Fiat</th><th>Currency</th><th>Sats</th><th>Payment state</th></tr></thead><tbody>{rows}</tbody></table>'
    health = "<p>No persisted incident state available. This does not establish LND health.</p>"
    if incident:
        health = "<p>Latest recorded incident: "+("Closed" if incident.get("closed") else "Open in monitor state")+"</p><p>Skipped cycles: "+esc(incident.get("skipped"))+"</p><p>Observed duration: "+esc(max(0,incident["last"]-incident["first"]))+" seconds</p>"
    return volume,dispute,health

def render(data, age, trades, period, status="all", page=1, query=None, fetch_rates=False, operations=None):
    volume, dispute, health = operational_panels(*operations) if operations is not None else ("","<p>Dispute data unavailable.</p>","<p>Incident data unavailable.</p>")
    p = data["periods"][period]
    query = query or {}
    view = query.get("view","overview")
    theme = query.get("theme","dark")
    chart = revenue_chart(data, period, query)
    currency = query.get("currency","EUR")
    currency_options = "".join(f'<option value="{c}"'+(" selected" if c==currency else "")+f'>{c}</option>' for c in ("SATS","EUR","USD","GBP","CHF","BRL","ARS","MXN","JPY","CAD","AUD","INR","CLP","COP","PLN","SEK"))
    hidden = "".join(f'<input type="hidden" name="{esc(k)}" value="{esc(v)}">' for k,v in query.items() if k!="currency")
    currency_form = '<form method="get">'+hidden+'<label>Display currency <select name="currency">'+currency_options+'</select></label><button>Apply</button></form>'
    conversion = "Satoshi accounting" if currency=="SATS" else ("Current EUR value: "+esc(p.get("eur_current")) if currency=="EUR" else esc(currency)+" exchange rate unavailable")
    menu = "".join('<a class="'+("selected" if view==v else "")+'" href="/?'+esc(urlencode(dict(query,view=v)))+'">'+label+'</a>' for v,label in (("overview","Overview"),("accounting","Accounting"),("trades","Trades"),("lightning","Lightning"),("health","Health"),("disputes","Disputes"),("reports","Reports")))
    theme_link = esc(urlencode(dict(query,theme="light" if theme=="dark" else "dark")))
    links = " ".join(f'<a class="{"selected" if k == period else ""}" href="/?{esc(urlencode(dict(query,period=k)))}">{k.replace("_", " ").title()}</a>' for k in PERIODS)
    price, quote_source = display_rate(data,currency,fetch=fetch_rates)
    records = selected_accounting(data,period,query)
    def fiat(key):
        if currency == "SATS":
            return ""
        if price is None:
            return currency + " rate unavailable"
        return f"≈ {Decimal(p[key])*price/Decimal(100000000000):,.2f} {currency}"
    metrics = "".join(f'<div class="metric"><small>{label}</small><strong>{sats(p[key])} sats</strong><small class="fiat">{esc(fiat(key))}</small></div>' for label,key in zip(("Gross fees","Developer fees","Routing costs","Net revenue"),KEYS))
    detail_rows = "".join("<tr><td>"+day.isoformat()+"</td>"+"".join("<td>"+sats(t[k])+" sats"+(" / "+esc(f"{Decimal(t[k])*price/Decimal(100000000000):,.2f} {currency}") if price is not None else "")+"</td>" for k in KEYS)+"</tr>" for day,t in records)
    losses = sum(t["net_msat"] < 0 for _,t in records)
    report_link = "/accounting.csv?"+esc(urlencode(dict(query,period=period)))
    detail = f'<article class="detail"><h2>Verified settlements</h2><p>{len(records)} records · {losses} negative-net settlements</p><div class="scroll"><table><thead><tr><th>Date</th><th>Gross</th><th>Developer</th><th>Routing</th><th>Net</th></tr></thead><tbody>{detail_rows}</tbody></table></div><a href="{report_link}">Download accounting CSV</a></article>'
    base = dict(query or {})
    filters = " ".join('<a href="/?' + esc(urlencode(dict(base,status=k,page=1,view="trades"))) + '#trades">' + label + '</a>' for k,label in (("completed","Completed"),("all","All"),("canceled","Canceled"),("expired","Expired"),("pending","Pending")))
    paging = " ".join('<a href="/?' + esc(urlencode(dict(base,status=status,page=n,view="trades"))) + '#trades">' + label + '</a>' for n,label in ((max(1,page-1),"Previous"),(page+1,"Next")))
    rows = "".join("<tr>" + "".join(f"<td>{esc(v)}</td>" for v in (status,t.get("kind"),t.get("fiat_code"),t.get("fiat_amount"),t.get("amount"),t.get("payment_method"),t.get("payment_attempts"),(t.get("durations") or {}).get("total_trade"))) + "</tr>" for status,t in trades)
    scale = max(1, *(abs(p[k]) for k in KEYS))
    bars = "".join(f'<tr><th>{label}</th><td><meter min="0" max="{scale}" value="{abs(p[key])}"></meter></td><td>{sats(p[key])} sats</td></tr>' for label,key in zip(("Gross","Developer","Routing","Net"),KEYS))
    gross = p["gross_msat"]
    net = p["net_msat"]
    distribution = ""
    if gross > 0 and net >= 0:
        offset = 0
        segments = []
        for key,color in (("net_msat","#94c83f"),("developer_msat","#f4cf30"),("routing_msat","#e69a42")):
            pct = 100*p[key]/gross
            segments.append(f'<circle cx="60" cy="60" r="44" fill="none" stroke="{color}" stroke-width="17" pathLength="100" stroke-dasharray="{pct:.6f} {100-pct:.6f}" stroke-dashoffset="{-offset:.6f}" transform="rotate(-90 60 60)"/>')
            offset += pct
        distribution = '<svg class="donut" viewBox="0 0 120 120" role="img" aria-label="Fee distribution">'+"".join(segments)+f'<text x="60" y="64" text-anchor="middle" fill="currentColor" font-size="13">{100*net/gross:.1f}%</text></svg>'
    coverage = f'{data["reconciled"]}/{data["completed"]}'
    freshness = "STALE" if age > 180 else "RECENT"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Mostro Operator Console</title><link rel="stylesheet" href="/style.css"></head><body class="{esc(theme)}"><header><b>MOSTRO<span> / </span>OPERATOR</b><small>PRIVATE CONSOLE · READ ONLY &nbsp; <a href="/?{theme_link}">Switch theme</a></small>{currency_form}</header><aside><b>OPERATOR CONSOLE</b>{menu}</aside><main id="overview" class="view-{esc(view)}"><section class="economics"><div id="accounting" class="eyebrow">01 / ACCOUNTING</div><h1>Node economics</h1><nav>{links}</nav><form method="get"><input type="hidden" name="period" value="custom"><input type="hidden" name="view" value="{esc(view)}"><input type="hidden" name="theme" value="{esc(theme)}"><input type="hidden" name="currency" value="{esc(currency)}"><label>From <input type="date" name="start" required></label> <label>To <input type="date" name="end" required></label> <button>Apply</button></form><p>Verified trades in period: {esc(p.get("trades"))}</p><div class="metrics">{metrics}</div><p class="note">Lifetime reconciliation: {coverage} · {freshness} · {esc(data["generated_at"])} · {esc(data.get("timezone") or "UTC (legacy default)")}</p><p>{esc(fiat("net_msat"))} · {esc(quote_source)} · Current market valuation, not historical fiat proceeds. Net revenue excludes infrastructure costs and taxes.</p><div class="panels"><article><h2>Daily verified revenue</h2><p>Escrow settlement date · days with verified trades</p>{chart}</article><article><h2>Fee distribution</h2>{distribution}<table class="balance">{bars}</table></article></div>{volume}{detail}</section><section class="history"><div id="trades" class="eyebrow">02 / TRADE HISTORY</div><h2>Latest observed trades</h2><p>Observed history · independent of accounting period · page {page} · {esc(status)}</p><nav>{filters}</nav><div class="scroll"><table><thead><tr><th>Status</th><th>Side</th><th>Currency</th><th>Fiat</th><th>Sats</th><th>Method</th><th>Payment counter</th><th>Duration (s)</th></tr></thead><tbody>{rows}</tbody></table></div><nav>{paging}</nav></section><section class="lightning"><div id="lightning" class="eyebrow">03 / LIGHTNING</div><p>Channel attribution unavailable in this prototype.</p><p>Verified routing costs: {sats(p["routing_msat"])} sats</p></section><section class="health"><h2>Health</h2><p>Accounting feed: {freshness}</p>{health}</section><section class="disputes">{dispute}</section><section class="reports"><h2>Reports</h2><p>Verified settlement records for selected period.</p><a href="{report_link}">Download accounting CSV</a>{detail}</section></main></body></html>"""

CSS = """*{box-sizing:border-box}body{margin:0;background:#111612;color:#e1e9df;font:15px system-ui,sans-serif}header{border-bottom:1px solid #344538;padding:22px 5%;display:flex;justify-content:space-between;flex-wrap:wrap;gap:12px}header b{letter-spacing:2px}header span,.eyebrow{color:#9edb73}small,.note,p{color:#aab9a9}main{max-width:1200px;margin:auto;padding:32px 5%}h1{font-size:36px;margin:8px 0 24px}h2{margin:8px 0}.eyebrow{font:12px monospace;letter-spacing:2px;margin-top:32px}nav{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:18px}a{color:#c4d6bd;text-decoration:none;padding:8px 12px;border:1px solid #344538}a.selected{background:#9edb73;color:#111612}.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));border:1px solid #344538}.metric{padding:18px;border:1px solid #344538;display:grid;gap:8px}.metric strong{font: bold 25px monospace;color:#f4a64a}.metric:last-child strong{color:#9edb73}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px}td,th{text-align:left;padding:12px;border-bottom:1px solid #344538}th{color:#9edb73;font:12px monospace}meter{width:100%;accent-color:#9edb73}.balance td:last-child{text-align:right;font-family:monospace}.balance th{width:100px}aside{position:fixed;top:85px;left:0;bottom:0;width:210px;padding:24px 16px;border-right:1px solid #344538;display:flex;flex-direction:column;gap:12px}aside b{font:11px monospace;color:#9edb73}aside a{border:0}main{margin-left:210px;max-width:none;padding:24px 4%}input,button{background:#202b22;color:#e1e9df;border:1px solid #52664d;padding:9px;border-radius:3px;color-scheme:dark}button{cursor:pointer}form{display:flex;flex-wrap:wrap;gap:10px;align-items:center}meter{min-width:180px;height:18px}.balance td:nth-child(2){width:65%}tbody tr:hover{background:#202b22}@media(max-width:800px){aside{position:static;width:auto;flex-direction:row;flex-wrap:wrap;border-right:0}main{margin:0}aside b{display:none}}"""

CSS += """
body{background:#101711}header{position:sticky;top:0;z-index:2;background:#19241b;padding:16px 24px}aside{top:65px;background:#19241b}main{padding:24px;max-width:1800px}.metrics{gap:12px;border:0}.metric,article,.history,.lightning,.health,.reports{background:#19241b;border:1px solid #344538;padding:18px;border-radius:4px}.panels{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin:20px 0}.day{display:grid;grid-template-columns:90px 1fr 120px;gap:8px;align-items:center;font:12px monospace}.day meter{min-width:0}.chart{max-height:320px;overflow:auto}.balance meter{min-width:0}.balance td:nth-child(2){width:45%}main section{display:none}.view-overview .economics,.view-accounting .economics,.view-trades .history,.view-lightning .lightning,.view-health .health,.view-reports .reports{display:block}.light{background:#edf0eb;color:#202820}.light main article,.light .metric,.light .history,.light .health,.light .reports,.light .lightning{background:white;color:#202820;border-color:#cbd4c6}.light main p,.light main small{color:#52634d}.light main a{color:#31462b}.light main th,.light main .eyebrow{color:#42652b}.light .metric strong{color:#805317}.light .metric:last-child strong{color:#42652b}.light tbody tr:hover{background:#edf0eb}@media(max-width:1000px){.panels{grid-template-columns:1fr}} 
"""

CSS += ".metric .fiat{font-size:17px;font-weight:600}header select{background:#202b22;color:#e1e9df;padding:8px;border:1px solid #52664d}header form{margin:0}.revenue-svg{width:100%;height:auto;max-height:280px}.donut{display:block;width:150px;margin:0 auto}.balance meter{display:none}.balance td:nth-child(2){width:auto}.metric{border-top:3px solid #94c83f}"

CSS += ".view-overview .detail{display:none}.detail{margin-top:16px}.detail .scroll{max-height:500px;margin-bottom:16px}"

CSS += ".view-disputes .disputes{display:block}.disputes{padding:18px;border:1px solid #344538}.economics>article{margin-top:16px}"

def handler(summary, history, port):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Host") not in {f"localhost:{port}", f"127.0.0.1:{port}"}:
                self.send_error(403)
                return
            url = urlsplit(self.path)
            if url.path == "/style.css":
                body, mime, status = CSS, "text/css", 200
            elif url.path in ("/","/accounting.csv"):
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
                    base = {k:q[k][0] for k in ("period","start","end","view","theme","currency") if k in q}
                    if base.get("view","overview") not in ("overview","accounting","trades","lightning","health","disputes","reports") or base.get("theme","dark") not in ("dark","light"):
                        self.send_error(400)
                        return
                    if base.get("currency","EUR") not in CURRENCIES:
                        self.send_error(400)
                        return
                    if url.path == "/accounting.csv":
                        body = accounting_csv(selected_accounting(data,period,base))
                        mime,status = "text/csv",200
                    else:
                        body = render(data, age, load_trades(history,status,page), period,status,page,base,fetch_rates=True,operations=operational_data(history))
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
            if mime == "text/csv":
                self.send_header("Content-Disposition", "attachment; filename=mostro-accounting.csv")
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
