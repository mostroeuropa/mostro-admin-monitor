"""Synthetic backfill boundaries and input-shape tests."""
import json,sqlite3,unittest,uuid
from tools.backfill_accounting import apply
import accounting as a
from tests.test_accounting import order,MockNode,NOW

class BackfillTests(unittest.TestCase):
 def databases(self):
  journal=sqlite3.connect(':memory:');queue=sqlite3.connect(':memory:')
  self.addCleanup(journal.close);self.addCleanup(queue.close)
  journal.executescript("CREATE TABLE journal_events(id); CREATE TABLE journal_checkpoint(cursor); INSERT INTO journal_checkpoint VALUES('original');")
  queue.executescript("CREATE TABLE notifications(id); CREATE TABLE accounting_seen(ref); CREATE TABLE accounting_suppressed(ref TEXT PRIMARY KEY,reason,created_at);")
  return journal,queue
 def record(self,terminal):
  return json.dumps(dict(_SYSTEMD_UNIT='mostro.service',__CURSOR='synthetic',__REALTIME_TIMESTAMP='1000000',MESSAGE=f'2030-01-02T03:04:05Z INFO mostrod::app::release: Order Id {uuid.UUID(int=1)}: Invoice with hash: {2:064x} {terminal}'))
 def test_backfill_suppresses_history_without_resetting_cursor(self):
  j,q=self.databases();apply(j,q,[self.record('paid!')],b'x'*32);apply(j,q,[self.record('paid!')],b'x'*32)
  self.assertEqual(j.execute('select cursor from journal_checkpoint').fetchone()[0],'original')
  self.assertEqual(j.execute('select count(*) from accounting_references').fetchone()[0],1)
  self.assertEqual(q.execute('select count(*) from accounting_suppressed').fetchone()[0],1)
 def test_unrelated_database_is_refused_before_mutation(self):
  j,q=self.databases();j.execute('drop table journal_events')
  with self.assertRaises(ValueError):apply(j,q,[],b'x'*32)
  self.assertFalse(j.execute("select name from sqlite_master where name='accounting_references'").fetchone())
  self.assertEqual(q.execute('select count(*) from accounting_suppressed').fetchone()[0],0)
 def test_failed_only_is_not_a_completed_historical_trade(self):
  j,q=self.databases();apply(j,q,[self.record('has failed: timeout')],b'x'*32)
  self.assertEqual(q.execute('select count(*) from accounting_suppressed').fetchone()[0],0)
 def test_completed_flag_requires_boolean(self):
  o=order(1);o['completed']='false'
  with sqlite3.connect(':memory:') as db:
   with self.assertRaises(a.Unverified):a.collect(db,[o],MockNode([o]),NOW)
