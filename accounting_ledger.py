"""Private append-only payout references. Never publish this ledger to Telegram."""
import hashlib,hmac,json,re,time,uuid
from pathlib import Path
from mostro_log_parser import HEADER
ANSI=re.compile(r'\x1b\[[0-9;]*m')
PAY=re.compile(r'Order Id ([0-9a-fA-F-]{36}): Invoice with hash: ([0-9a-fA-F]{64}) (paid!|has failed:)')

def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS accounting_references (
        event_id TEXT PRIMARY KEY, ref TEXT NOT NULL, payment_hash TEXT NOT NULL,
        claimed_status TEXT NOT NULL, timestamp_us INTEGER NOT NULL,
        source TEXT NOT NULL CHECK(source='mostro_journal'))''')
    db.execute('CREATE INDEX IF NOT EXISTS accounting_ref_order ON accounting_references(ref)')

def ingest_line(db,line,key):
    r=json.loads(line)
    if r.get('_SYSTEMD_UNIT')!='mostro.service':return False
    msg=r.get('MESSAGE','')
    if isinstance(msg,list):
        if not all(type(x) is int and 0<=x<=255 for x in msg):return False
        msg=bytes(msg).decode('utf8',errors='replace')
    if not isinstance(msg,str) or not r.get('__CURSOR'):return False
    header=HEADER.search(ANSI.sub('',msg))
    if not header or header['module']!='mostrod::app::release':return False
    match=PAY.match(header['message'])
    if not match:return False
    try:
        oid=uuid.UUID(match[1]);stamp=int(r['__REALTIME_TIMESTAMP'])
    except (ValueError,TypeError,KeyError):return False
    if stamp<=0:return False
    ref=hmac.new(key,b'order:'+oid.bytes,hashlib.sha256).hexdigest()[:24].upper()
    event=hashlib.sha256(r['__CURSOR'].encode()).hexdigest()
    inserted=db.execute('INSERT OR IGNORE INTO accounting_references VALUES(?,?,?,?,?,?)',
        (event,ref,match[2].lower(),'SUCCEEDED' if match[3]=='paid!' else 'FAILED',stamp,'mostro_journal')).rowcount
    return bool(inserted)

def publish(db,path):
    rows=db.execute('SELECT ref,payment_hash,claimed_status,timestamp_us FROM accounting_references ORDER BY timestamp_us,event_id').fetchall()
    value={'schema':1,'generated_at':time.time(),'references':[dict(zip(('ref','payment_hash','claimed_status','timestamp_us'),r)) for r in rows]}
    from accounting import atomic_json
    atomic_json(Path(path),value,0o640)
    return len(rows)
