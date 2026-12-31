"""Explicit private journal backfill; suppress history before exposing evidence."""
import argparse
from datetime import datetime,timezone
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent.parent / "src"))
import accounting_ledger


def require_tables(db,names):
    present={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not set(names)<=present:
        raise ValueError("Destination is not an initialized private monitor database")


def apply(journal,queue,lines,key):
    require_tables(journal,('journal_events','journal_checkpoint'))
    require_tables(queue,('notifications','accounting_seen','accounting_suppressed'))
    with closing(sqlite3.connect(':memory:')) as scratch:
        accounting_ledger.initialize(scratch)
        for line in lines:accounting_ledger.ingest_line(scratch,line,key)
        rows=scratch.execute('SELECT * FROM accounting_references').fetchall()
    historical={r[1] for r in rows if r[3]=='SUCCEEDED'}
    # Commit suppression first: interrupted backfill must never send history.
    with queue:
        queue.executemany("INSERT OR IGNORE INTO accounting_suppressed VALUES(?,?,?)",
                          [(ref,'explicit historical backfill',datetime.now(timezone.utc).isoformat()) for ref in historical])
    with journal:
        accounting_ledger.initialize(journal)
        journal.executemany('INSERT OR IGNORE INTO accounting_references VALUES(?,?,?,?,?,?)',rows)
    return {'candidate_events':len(rows),'historical_notifications_suppressed':len(historical)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ('journal-db','queue-db','reference-key','since','until'):parser.add_argument('--'+arg,required=True)
    parser.add_argument('--suppress-history',action='store_true',required=True)
    args=parser.parse_args()
    key=Path(args.reference_key).read_bytes()
    if len(key)!=32:raise ValueError('Invalid reference key')
    result=subprocess.run(['journalctl','_SYSTEMD_UNIT=mostro.service','--since',args.since,'--until',args.until,
        '--grep=Invoice with hash:','--quiet','--no-pager','-o','json','--output-fields=MESSAGE,_SYSTEMD_UNIT'],
        capture_output=True,text=True,timeout=120,check=True)
    if result.stderr.strip():raise ValueError('Journal warning; backfill refused')
    with closing(sqlite3.connect(Path(args.journal_db).resolve().as_uri()+'?mode=rw',uri=True)) as journal, \
         closing(sqlite3.connect(Path(args.queue_db).resolve().as_uri()+'?mode=rw',uri=True)) as queue:
        print(json.dumps(apply(journal,queue,result.stdout.splitlines(),key)))


if __name__=='__main__':
    try:main()
    except (OSError,ValueError,sqlite3.Error,subprocess.SubprocessError):
        raise SystemExit('Backfill refused; verify private paths, evidence and stopped monitor services') from None
