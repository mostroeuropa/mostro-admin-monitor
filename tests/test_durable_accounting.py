"""Synthetic regression cases for durable references and accounting delivery."""
import sys,unittest,sqlite3,tempfile,json,time,pathlib,uuid
from unittest.mock import patch
from datetime import datetime,timezone
import accounting as a
import accounting_ledger as l
import accounting_events as ae
import notifications as n

class FixtureCollector:
 """Adapt synthetic fixtures to the RC's strict LND response contract."""
 @staticmethod
 def run(feed,db,rpc,refs,observations,now):
  class Node:
   remaining=40
   def __call__(self,op,*args):
    if self.remaining<=0:raise a.Unverified("Synthetic budget exhausted")
    self.remaining-=1
    value=rpc(op,*args)
    if value is None:raise a.Unverified("Synthetic unavailable record")
    value=dict(value)
    if op=='trackpayment':value.setdefault('payment_hash',args[-1])
    if op=='lookupinvoice':value.setdefault('r_hash',args[-1])
    if op=='decodepayreq':value.setdefault('num_msat','1000000')
    return value
  orders=[]
  for o in feed['orders']:
   escrow=o['expected_escrow_msat'];payout=o['expected_payout_msat']
   value={k:v for k,v in o.items() if not k.startswith('expected_')}
   value.update(amount=(escrow+payout)//2000,fee=(escrow-payout)//2000)
   orders.append(value)
  refs=[dict(value,claimed_status=value.get('claimed_status','SUCCEEDED'),timestamp_us=value.get('timestamp_us',(now-1)*1000000)) for value in refs]
  return a.collect(db,orders,Node(),now,journal_refs=refs,observations=observations)
e=FixtureCollector
REF='AB'*12; OTHER='CD'*12;ESC='1'*64;PAY='2'*64;FAIL='3'*64;DEV='4'*64
class Tests(unittest.TestCase):
 def setUp(self):
  self.db=sqlite3.connect(':memory:');self.calls=[];self.clock=1800000000
  self.o=dict(ref=REF,escrow=ESC,payout=None,invoice=None,developer=DEV,dev_fee=10,dev_paid=1,completed=True,expected_payout_msat=1000000,expected_escrow_msat=1100000)
 def rpc(self,*a):
  self.calls.append(a)
  if a[0]=='decodepayreq':return {'payment_hash':PAY}
  if a[0]=='lookupinvoice':return dict(state='SETTLED',amt_paid_msat='1100000',settle_date='100')
  if a[-1]==FAIL:return dict(status='FAILED',value_msat='1000000',fee_msat='0')
  if a[-1]==DEV:return dict(status='SUCCEEDED',value_msat='10000',fee_msat='100')
  return dict(status='SUCCEEDED',value_msat='1000000',fee_msat='400')
 def run_engine(self,obs=(),refs=(),rpc=None,orders=None):
  self.clock+=60
  return e.run({'orders':orders or [self.o]},self.db,rpc or self.rpc,refs,obs,now=self.clock)
 def test_lightning_address_marker_observation(self):
  out,c=self.run_engine(obs=[(REF,PAY)]);self.assertEqual(out[REF]['net_msat'],89500);self.assertFalse(any(c[0]=='decodepayreq' for c in self.calls))
 def test_bolt11(self):
  self.o['invoice']='lnbc1synthetic';out,_=self.run_engine();self.assertIn(REF,out)
 def test_marker_deleted_then_restart(self):
  self.o['payout']=PAY;self.run_engine();self.o['payout']=None;out,_=self.run_engine();self.assertIn(REF,out)
 def test_journal_recovery(self):
  out,_=self.run_engine(refs=[dict(ref=REF,payment_hash=PAY)]);self.assertIn(REF,out)
 def test_failed_then_success_retry(self):
  state=['FAILED']
  def rpc(*a):
   if a[0]=='trackpayment' and a[-1]==PAY:return dict(status=state[0],value_msat='1000000',fee_msat='400')
   return self.rpc(*a)
  self.assertFalse(self.run_engine(obs=[(REF,PAY)],rpc=rpc)[0]);state[0]='SUCCEEDED';self.assertIn(REF,self.run_engine(rpc=rpc)[0])
 def test_failed_not_counted_with_success(self):
  out,_=self.run_engine(obs=[(REF,FAIL),(REF,PAY)]);self.assertEqual(out[REF]['net_msat'],89500)
 def test_ambiguous_successes_rejected(self):
  out,c=self.run_engine(obs=[(REF,PAY),(REF,'5'*64)]);self.assertFalse(out);self.assertEqual(c['unverified'],1)
 def test_shared_payment_hash_rejected(self):
  other={**self.o,'ref':OTHER,'escrow':'6'*64,'developer':'7'*64};out,c=self.run_engine(obs=[(REF,PAY),(OTHER,PAY)],orders=[self.o,other]);self.assertFalse(out);self.assertEqual(c['duplicate'],2)
 def test_inflight_never_reconciles(self):
  def rpc(*a):return {'status':'IN_FLIGHT'} if a[-1]==PAY else self.rpc(*a)
  self.assertFalse(self.run_engine(obs=[(REF,PAY)],rpc=rpc)[0])
 def test_wrong_amount_rejected(self):
  self.o['expected_payout_msat']=999000;self.assertFalse(self.run_engine(obs=[(REF,PAY)])[0])
 def test_same_hash_different_roles_rejected(self):
  self.o['developer']=PAY;self.assertFalse(self.run_engine(obs=[(REF,PAY)])[0])
 def test_candidate_permanence_across_connection_restart(self):
  with tempfile.TemporaryDirectory() as d:
   p=pathlib.Path(d)/'db';self.db=sqlite3.connect(p);self.run_engine(obs=[(REF,PAY)]);self.db.close();self.db=sqlite3.connect(p);self.assertIn(REF,self.run_engine()[0])
 def test_active_capture_no_accounting(self):
  self.o['completed']=False;self.o['payout']=PAY;self.assertFalse(self.run_engine()[0]);self.o['completed']=True;self.o['payout']=None;self.assertIn(REF,self.run_engine()[0])
 def test_ledger_dedup_and_exact_source(self):
  l.initialize(self.db);oid=uuid.UUID(int=1);r={'_SYSTEMD_UNIT':'mostro.service','__CURSOR':'one','__REALTIME_TIMESTAMP':'1000000','MESSAGE':f'2030-01-02T03:04:05Z INFO mostrod::app::release: Order Id {oid}: Invoice with hash: {PAY} paid!'}
  self.assertTrue(l.ingest_line(self.db,json.dumps(r),b'a'*32));self.assertFalse(l.ingest_line(self.db,json.dumps(r),b'a'*32));r['_SYSTEMD_UNIT']='other.service';r['__CURSOR']='two';self.assertFalse(l.ingest_line(self.db,json.dumps(r),b'a'*32))
 def test_ledger_failed_and_success_evidence(self):
  l.initialize(self.db)
  for cursor,terminal in [('failed','has failed: timeout'),('success','paid!')]:
   r=dict(_SYSTEMD_UNIT='mostro.service',__CURSOR=cursor,__REALTIME_TIMESTAMP='1000000',MESSAGE=f'2030-01-02T03:04:05Z INFO mostrod::app::release: Order Id {uuid.UUID(int=1)}: Invoice with hash: {PAY} {terminal}')
   l.ingest_line(self.db,json.dumps(r),b'a'*32)
  self.assertEqual(self.db.execute('select count(*) from accounting_references').fetchone()[0],2)
 def notification_db(self):
  self.db.row_factory=sqlite3.Row;self.db.execute('CREATE TABLE notifications(id INTEGER PRIMARY KEY,payload TEXT,created_at TEXT,delivered_at TEXT)');ae.initialize_accounting_events(self.db)
  event=dict(event='accounting_reconciled',ref=REF,accounting=dict(gross_msat=100000,developer_msat=10000,routing_msat=500,net_msat=89500))
  self.db.execute('INSERT INTO notifications VALUES(1,?,?,NULL)',(json.dumps(event),'2030-01-02T03:04:05+00:00'));self.db.commit()
 def test_corrupt_cached_total_is_reverified(self):
  self.run_engine(obs=[(REF,PAY)]);r=json.loads(self.db.execute('select payload from verified_v2 where ref=?',(REF,)).fetchone()[0]);r['net_msat']=999999
  self.db.execute('update verified_v2 set payload=? where ref=?',(json.dumps(r),REF));self.db.commit()
  with self.assertRaisesRegex(a.Unverified,'Corrupt verification cache'):self.run_engine()
 def test_collector_duplicate_event_and_cursor_transaction(self):
  import journal_store
  with tempfile.TemporaryDirectory() as d:
   db=journal_store.connect(pathlib.Path(d)/'journal.db');record=dict(_SYSTEMD_UNIT='mostro.service',__CURSOR='a',__REALTIME_TIMESTAMP='1000000',MESSAGE=f'2030-01-02T03:04:05Z INFO mostrod::app::release: Order Id {uuid.UUID(int=1)}: Invoice with hash: {PAY} paid!')
   journal_store.ingest(db,[json.dumps(record)],b'a'*32);journal_store.ingest(db,[json.dumps(record)],b'a'*32)
   self.assertEqual(db.execute('select count(*) from accounting_references').fetchone()[0],1)
   self.assertEqual(journal_store.checkpoint(db)['cursor'],'a')
   with self.assertRaises(ValueError):journal_store.ingest(db,['invalid'],b'a'*32)
   self.assertEqual(journal_store.checkpoint(db)['cursor'],'a');db.close()
 def test_notification_one_send_and_receipt(self):
  self.notification_db()
  with patch.object(n,'PrivateTelegram') as cls,patch.object(n,'render_notification',return_value='accounting'):
   cls.return_value.mode='detailed';cls.return_value.send.return_value={'message_id':123}
   self.assertEqual(n.deliver_pending(self.db),1);self.assertEqual(n.deliver_pending(self.db),0);self.assertEqual(cls.return_value.send.call_count,1)
  self.assertEqual(self.db.execute('select telegram_message_id from accounting_deliveries').fetchone()[0],123)
 def test_notification_uncertain_restart_no_duplicate(self):
  self.notification_db();self.db.execute("insert into accounting_deliveries values(1,?,'sending',NULL,'now')",(REF,));self.db.commit()
  with patch.object(n,'PrivateTelegram') as cls,patch.object(n,'render_notification',return_value='accounting'):
   self.assertEqual(n.deliver_pending(self.db),0);cls.return_value.send.assert_not_called()
 def test_unknown_send_failure_is_not_retried(self):
  self.notification_db()
  with patch.object(n,'PrivateTelegram') as cls,patch.object(n,'render_notification',return_value='accounting'):
   cls.return_value.mode='detailed';cls.return_value.send.side_effect=TimeoutError()
   with self.assertRaises(TimeoutError):n.deliver_pending(self.db)
   self.assertEqual(n.deliver_pending(self.db),0);self.assertEqual(cls.return_value.send.call_count,1)
 def test_uncertain_deliveries_do_not_starve_other_alerts(self):
  self.notification_db()
  for i in range(2,22):self.db.execute('insert into notifications values(?,?,?,NULL)',(i,'{}','now'))
  for i in range(1,21):self.db.execute("insert into accounting_deliveries values(?,?,'uncertain',NULL,'now')",(i,f'{i:024X}'))
  self.db.commit();self.assertEqual([r['id'] for r in n.pending(self.db)],[21])
 def test_historical_suppression_and_event_dedup(self):
  ae.initialize_accounting_events(self.db);self.db.execute('INSERT INTO accounting_initialized VALUES(1)');self.db.execute('INSERT INTO accounting_suppressed VALUES(?,?,?)',(OTHER,'synthetic historical baseline','2030-01-02T03:04:05Z'));self.db.commit()
  with tempfile.TemporaryDirectory() as d:
   p=pathlib.Path(d)/'summary';result=dict(gross_msat=100000,developer_msat=10000,routing_msat=500,net_msat=89500)
   p.write_text(json.dumps(dict(schema=2,generated_at=datetime.now(timezone.utc).isoformat(),trades={REF:result,OTHER:result},reconciled=2)))
   snap=dict(tracked_orders={REF:dict(status='success'),OTHER:dict(status='success')})
   self.assertEqual([x['ref'] for x in ae.ingest_accounting_events(self.db,snap,p)],[REF]);self.db.commit();self.assertEqual(ae.ingest_accounting_events(self.db,snap,p),[])
 def test_render_has_no_private_payment_data(self):
  text=ae.render_accounting_event(dict(accounting=dict(gross_msat=100000,developer_msat=10000,routing_msat=500,net_msat=89500)))
  self.assertIn('89.500',text);self.assertNotIn(PAY,text)
if __name__=='__main__':unittest.main(verbosity=2)
