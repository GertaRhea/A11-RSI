import unittest,tempfile,json,shutil
from pathlib import Path
from a11v09.core import save,read,sha,IntegrityError,RestoreConflict,digest
from a11v09.s2.config import ROOT,BASE,load_spec
from a11v09.s2.adapters.registry import SPECS,build_adapter,get_spec
from a11v09.s2.metrics import gain
from a11v09.s2.evaluation import rank_l2,compare
from a11v09.s2.task import EarlyStopState,next_action
from a11v09.s2.campaign import CampaignController
from a11v09.s2.persistence import scan,restore_latest
class V093(unittest.TestCase):
 def test_protocol(self):
  for task in SPECS:
   for mode in ('offline','formal'):
    s=load_spec(ROOT/'configs/s2'/f'{task.alias}.{mode}.json'); self.assertEqual(s['task_id'],task.task_id);self.assertEqual(s['schema_version'],'9.3')
  with self.assertRaises(ValueError):get_spec('unknown')
 def test_adapters(self):
  for task in SPECS:
   adapter=build_adapter(dict(BASE,task_id=task.task_id,preset='offline'),{})
   with tempfile.TemporaryDirectory() as d:
    p=Path(d);adapter.materialize(p/'view','L1','search')
    headers=(p/'view/dev.csv').read_text().splitlines()[0].split(',');assert not set(adapter.labels)&set(headers)
    if task.alias!='spooky':
     adapter.fixture_predictions(p/'prediction.csv',adapter.dev,3); self.assertTrue(adapter.score_dev(p/'prediction.csv')>=0)
     with (p/'prediction.csv').open('a') as f:f.write('fake,NaN\n')
     with self.assertRaises(ValueError):adapter.score_dev(p/'prediction.csv')
 def test_direction(self):
  for t in SPECS:
   hi=t.higher_is_better; first=.5;next=.6 if hi else .4
   self.assertGreater(gain(next,first,t.task_id),0)
   stop=EarlyStopState(higher_is_better=hi);stop.update(first);stop.update(next);self.assertEqual(stop.best_raw,next);self.assertEqual(stop.stale_valid,0)
   a=dict(task=t.task_id,common_hash='a',tier='L2',status='done',version_id='V000',submission_ref='1',policy_score=first);b=dict(a,version_id='V001',policy_score=next);self.assertEqual(rank_l2([a,b])['version_id'],'V001');self.assertGreater(compare(b,a)['gain'],0)
   h=[dict(attempt=1,valid=True,dev_score=first,status='valid',parent_attempt=None),dict(attempt=2,valid=True,dev_score=next,status='valid',parent_attempt=1)];self.assertEqual(next_action('greedy',h,hi)['parent_attempt'],2)
 def test_backup_cross_path(self):
  with tempfile.TemporaryDirectory() as d:
   p=Path(d);a=p/'HOME A';b=p/'backup A';card=p/'paths.json';save(card,{'backup':str(b)})
   c=CampaignController.init(a,ROOT/'configs/s2/spooky.offline.json',card);c.root();c.persist();c.budget.reserve('meta','test','x','hash'); c.budget.mark_sent(c.state['requests']['R00001']); head=scan(b);old=c.state['deadline'];shutil.copytree(b,p/'USB copy'); shutil.move(a,p/'unavailable A'); shutil.move(b,p/'unavailable B')
   restored=restore_latest(p/'USB copy',p/'HOME C',{'backup':str(p/'new backup D')}); self.assertEqual(restored.state['deadline'],old);self.assertEqual(restored.vm.list(),['V000']);self.assertEqual(restored.budget.snapshot()['unknown'],['R00001']); self.assertEqual(restored.budget.snapshot()['used']['meta'],1)
   with self.assertRaises(RestoreConflict):restored.budget.reserve('meta','test','different','hash')
   self.assertEqual(scan(p/'new backup D')['run_id'],head['run_id'])
   # No silent rollback on damaged most-recent point.
   f=p/'USB copy'/head['bundle'];f.write_bytes(b'bad')
   with self.assertRaises(Exception):scan(p/'USB copy')
 def test_receive_persist_before_settle(self):
  with tempfile.TemporaryDirectory() as d:
   p=Path(d);save(p/'paths.json',{'backup':str(p/'B')});c=CampaignController.init(p/'A',ROOT/'configs/s2/spooky.offline.json',p/'paths.json')
   original=c.budget.settle
   def fail(*a,**kw):raise RuntimeError('simulated power loss')
   c.budget.settle=fail
   with self.assertRaises(RuntimeError):c.gateway.call('meta','test',{'phase':'plan','state':{'allowed_actions':['record_only'],'decision_id':'D1','eligible_parents':[],'state_hash':'abc','trigger_ids':[]}},'logical')
   c2=restore_latest(p/'B',p/'C',{'backup':str(p/'D')});r=c2.state['requests']['R00001']; self.assertIsNotNone(c2.gateway.recover_response(r));self.assertEqual(r['status'],'received');self.assertEqual(c2.budget.snapshot()['used']['total'],1)
if __name__=='__main__':unittest.main()
