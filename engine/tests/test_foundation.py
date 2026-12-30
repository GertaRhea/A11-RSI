import unittest,tempfile,math,zipfile
from pathlib import Path
from a11v09.core import *
from a11v09.harness import *
from a11v09.data import *
from a11v09.runtime import *
from a11v09.archive import *

TASK='spooky-author-identification'
class Cut(Exception): pass
class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name); self.work=self.base/'work'
        self.c=Controller.init(self.work); self.h=self.base/'harness'; create_template(self.h)
    def root(self): return self.c.vm.create(self.h)
    def evaluate(self,**kw):
        return self.c.evaluate('V000',TASK,'L1',.1,**kw)
    def test_T01_offline(self):
        self.assertEqual(self.c.preflight()['real_requests'],0)
        cfg=read(self.work/'protocol.json'); cfg['allow_network']=True; save(self.work/'protocol.json',cfg)
        with self.assertRaises(ConfigError): Controller(self.work)
    def test_T02_versions(self):
        v0=self.root(); atomic(self.h/'prompts/generate.md',b'new {task}'); v1=self.c.vm.create(self.h,'V000')
        fixture_extensions(self.h); v2=self.c.vm.create(self.h,'V000',refs=['V001'])
        self.assertEqual(v2['parent_id'],'V000'); self.assertEqual(v2['generation'],1)
        self.assertEqual(self.c.vm.get('V000'),v0)
        self.assertEqual(self.c.vm.create(self.h,'V000')['version_id'],v2['version_id'])
    def test_T03_paths(self):
        for x in ('../a','C:/a','a/../b','a\\b','CON.txt'):
            with self.assertRaises(IntegrityError): rel(x)
        with self.assertRaises(ConfigError): safe_id('CON')
    def test_T04_hash(self):
        self.root(); self.evaluate(); self.c.vm.activate('V000','test')
        atomic(self.work/'versions/V000/harness/prompts/system.md',b'tampered')
        with self.assertRaises(IntegrityError): self.c.vm.get('V000')
        self.assertEqual(self.c.vm.rebuild()['nodes'][0]['status'],'corrupt')
    def test_T05_prompt(self):
        self.assertEqual(render(self.h,'debug',{'error':'bad'})['messages'][1]['source'],'prompts/debug.md')
        atomic(self.h/'prompts/generate.md',b'{unknown}')
        with self.assertRaises(AdmissionError): validate(self.h)
    def test_T06_extension(self):
        fixture_extensions(self.h); self.assertEqual(len(validate(self.h)[1]),2)
        atomic(self.h/'tools/summary.py',b'import os\ndef run(payload): return {}')
        v=self.root()
        self.assertEqual(read(self.work/'versions'/v['version_id']/'admission.json')['status'],'rejected')
    def test_T07_hook_idempotent(self):
        fixture_extensions(self.h); self.root()
        for stage in EVENTS:
            for _ in range(2): dispatch(self.h,self.work,'V000','E1',stage,stage,{'columns':3})
        rows=[json.loads(x) for x in (self.work/'logs/tool.jsonl').read_text().splitlines()]
        self.assertEqual(len(rows),7); self.assertEqual(sum(x['status']=='simulated_applied' for x in rows),1)
    def test_T08_repair_limit(self):
        self.root()
        parent=None
        for i in range(3):
            atomic(self.h/'prompts/generate.md',('{illegal'+str(i)+'}').encode())
            v=self.c.vm.create(self.h,'V000',repair_of=parent)
            self.assertEqual(read(self.work/'versions'/v['version_id']/'admission.json')['status'],'rejected')
            parent=v['version_id']
        atomic(self.h/'prompts/generate.md',b'fixed')
        with self.assertRaises(AdmissionError): self.c.vm.create(self.h,'V000',repair_of=parent)
    def test_T09_strategies(self):
        hist=[{'attempt_id':'A1','dev_score':.1,'status':'valid'},{'attempt_id':'A2','dev_score':.2,'status':'valid'}]
        self.assertIsNone(route('independent',hist)); self.assertEqual(route('greedy',hist),'A1')
        self.assertIsNone(route('tree',hist)); self.assertEqual(route('tree',hist[:1]),'A1')
        with self.assertRaises(BudgetExhausted): route('oneshot',hist)
    def test_T10_no_policy_python(self):
        atomic(self.h/'policy/evil.py',b'pass')
        with self.assertRaises(AdmissionError): validate(self.h)
    def test_T11_splits(self):
        a=manifest(fixture(TASK)); self.assertEqual(a,manifest(fixture(TASK)))
        self.assertLess(set(a['subset_ids']['0.1']),set(a['subset_ids']['0.3']))
        self.assertLess(set(a['subset_ids']['0.3']),set(a['subset_ids']['1.0']))
        self.assertFalse(set(a['partitions']['dev'])&set(a['partitions']['policy']))
    def test_T12_metric(self):
        classes=['a','b']; rows=[{'id':'1','label':'a'},{'id':'2','label':'b'}]
        preds=[{'id':'2','b':.8,'a':.2},{'id':'1','a':.9,'b':.1}]
        self.assertAlmostEqual(score(preds,rows,'label',classes),-(math.log(.9)+math.log(.8))/2)
        preds[0]['b']=2
        with self.assertRaises(IntegrityError): score(preds,rows,'label',classes)
        self.assertEqual(len(fixture('leaf-classification')['classes']),99)
    def test_T13_visibility(self):
        d=fixture(TASK); v=view(d,.1,'dev')
        self.assertTrue(all('author' not in r for r in v['test']))
        self.assertTrue(set(r['id'] for r in v['test']).isdisjoint(r['id'] for r in d['policy']))
    def test_T14_resume_and_dedup(self):
        self.root(); a=self.evaluate(); b=self.evaluate()
        self.assertEqual(a,b); self.assertEqual(a['usage']['calls'],3)
    def test_T15_expand(self):
        self.root(); a=self.evaluate()
        b=self.c.evaluate('V000',TASK,'L1',.3,'replay',a)
        self.assertEqual(a['frozen']['code_sha256'],b['frozen']['code_sha256'])
        self.assertEqual(b['usage']['calls'],0); self.assertEqual(a['deadline'],b['deadline'])
        self.assertFalse(comparison(a,b)['comparable'])
    def test_T16_first_and_best(self):
        self.root(); a=self.evaluate()
        self.assertEqual(a['first_status'],'truncated'); self.assertIsNotNone(a['dev_best'])
        self.assertEqual(a['dev_best'],min(x['dev_score'] for x in a['attempts'] if x['status']=='valid'))
    def test_T17_compare(self):
        a={'task':TASK,'tier':'L1','ratio':.1,'repeat':1,'mode':'fresh_search','direction':'min','common_hash':'x','status':'done','policy_score':.4}
        b=dict(a,policy_score=.3)
        self.assertEqual(comparison(a,b)['winner'],'right')
        self.assertIsNone(comparison(a,a)['winner'])
        self.assertFalse(comparison(a,dict(b,ratio=.3))['comparable'])
    def fault(self,stage):
        self.root()
        def cut(s):
            if s==stage: raise Cut()
        with self.assertRaises(Cut): Controller(self.work,fault=cut).evaluate('V000',TASK,'L1',.1)
        return self.evaluate()
    def test_T18_reserved_unknown(self):
        a=self.fault('request_reserved')
        self.assertEqual(a['first_status'],'unknown_request'); self.assertEqual(a['usage']['calls'],3)
        self.assertFalse(a['usage']['complete'])
    def test_T19_predictions(self):
        a=self.fault('predictions_saved'); self.assertEqual(a['usage']['calls'],3)
        self.assertEqual(a['status'],'done')
    def test_T19_training(self):
        a=self.fault('executing'); self.assertEqual(a['usage']['calls'],3)
        self.assertTrue(any(x.get('retry_of') for x in a['attempts']))
    def test_T20_data_hash(self):
        self.root(); p=self.work/'splits'/f'{TASK}.json'; s=read(p);s['seed']=99;save(p,s)
        with self.assertRaises(RestoreConflict): self.evaluate()
    def test_T21_redaction(self):
        self.assertNotIn('secretvalue',str(redact({'api_key':'secretvalue','message':'Bearer secretvalue'})))
        self.root(); idx=export(self.work); self.assertIn('SIMULATION',(self.work/'evolution_tree.html').read_text(encoding='utf-8'))
    def test_T22_weight(self):
        self.root(); a=self.evaluate(); f=a['frozen']; p=self.work/f['weight_ref']
        self.assertEqual(sha(p),f['weight_sha256'])
        d=fixture(TASK); preds=predict(read(p),public(d['dev'],d['label']))
        self.assertAlmostEqual(score(preds,d['dev'],d['label'],d['classes']),a['dev_best'])
    def test_T23_archive(self):
        p=self.base/'bad.zip'
        with zipfile.ZipFile(p,'w') as z: z.writestr('../evil','x')
        with self.assertRaises(IntegrityError): verify(p)
    def test_T24_restore(self):
        self.root(); a=self.evaluate(); export(self.work); bundle=pack(self.work,self.base/'backups')
        result=restore(bundle,self.base/'restore'); self.assertTrue(result['restored'])
        c=Controller(self.base/'restore/work'); self.assertEqual(c.evaluate('V000',TASK,'L1',.1),a)
    def test_T26_fail_closed(self): self.assertEqual(probe()['status'],'blocked')
    def test_T28_lock(self):
        with lock(self.work/'l'):
            with self.assertRaises(RestoreConflict):
                with lock(self.work/'l'): pass

if __name__=='__main__': unittest.main()
