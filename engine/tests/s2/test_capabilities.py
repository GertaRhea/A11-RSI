from tests.s2.helpers import Case
from a11v09.s2.meta import fixture_meta,validate_plan
from a11v09.core import AdmissionError,ConfigError

class Catalog(Case):
    def test_A04_A05_catalog_and_plan(self):
        c=self.controller();c.root();s=c.context.build([],['create_child']);s.update(decision_id='D0001',eligible_parents=['V000'])
        p=fixture_meta({'phase':'plan','state':s});self.assertEqual(set(s['capabilities']['modules']),{'prompt','policy','hook','tool'});self.assertEqual(len(s['capabilities']['events']),6);validate_plan(p,s)
        p['options'][1]['primary_module']='prompt';p['options'][1]['mechanism']='generate'
        with self.assertRaises(AdmissionError):validate_plan(p,s)
        p=fixture_meta({'phase':'plan','state':s});p['rejected'][0]['reason']=''
        with self.assertRaises(AdmissionError):validate_plan(p,s)
    def test_A06_non_edit(self):
        c=self.controller();c.root();s=c.context.build([],['record_only']);s['decision_id']='D0001';p=fixture_meta({'phase':'plan','state':s});validate_plan(p,s);self.assertEqual(p['behavior_checks'],[])
