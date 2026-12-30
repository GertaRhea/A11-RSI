from tests.s2.helpers import Case
from a11v09.s2.inheritance import resolve_source,eligible_sources,seed_section,delivered,FRESH
from a11v09.s2.meta import fixture_meta,validate_plan
from a11v09.core import AdmissionError,IntegrityError,read

class Inheritance(Case):
    def test_A01_A02_direction_and_ties(self):
        rows=[dict(FRESH,source_version='V001',source_attempt='A02',dev_score=.5),dict(FRESH,source_version='V000',source_attempt='A01',dev_score=.4)]
        self.assertEqual(resolve_source('fresh','V001',rows,False),FRESH)
        self.assertEqual(resolve_source('parent_best','V001',rows,False)['source_version'],'V001')
        self.assertEqual(resolve_source('global_best','V001',rows,False)['source_version'],'V000')
        self.assertEqual(resolve_source('global_best','V001',rows,True)['source_version'],'V001')
        rows[0]['dev_score']=.4;self.assertEqual(resolve_source('global_best','V001',rows,True)['source_version'],'V000')
    def test_A03_V01_source_exact(self):
        c=self.controller();c.root();c.service.evaluate('V000','L1');refs,_=eligible_sources(c,['V000']);r=refs[0]
        text=seed_section(c,r);self.assertTrue(delivered(text,r));self.assertFalse(delivered(text.replace('fixture','different'),r));self.assertFalse(delivered('',r))
        with self.assertRaises(IntegrityError):seed_section(c,dict(r,source_version='../V000'))
        with self.assertRaises(IntegrityError):seed_section(c,dict(r,source_sha256='0'*64))
        with self.assertRaises(AdmissionError):resolve_source('parent_best','V001',refs,False)
    def test_A06_source_injected_first_request(self):
        from a11v09.s2.model_gateway import DeterministicTransport
        import json
        class SeedTransport(DeterministicTransport):
            def __call__(self,role,model,payload,timeout):
                result=super().__call__(role,model,payload,timeout)
                if role=='meta' and payload['phase']=='plan':
                    plan=json.loads(result['content']);plan['inheritance_mode']='parent_best';result['content']=json.dumps(plan)
                return result
        c=self.controller();c.root();c.service.evaluate('V000','L1');c.gateway.transport=SeedTransport();c.decisions(['create_child'],['V000-L1']);vid=c.vm.list()[-1]
        ref=read(c.vm.root/vid/'rationale.json')['inheritance'];self.assertEqual(ref['mode'],'parent_best')
        p=c.service.task.make_prompt(vid,{'action':'draft','parent_attempt':None},[],1,[]);self.assertTrue(delivered(p['prompt'],ref))
        self.assertFalse(delivered(c.service.task.make_prompt(vid,{'action':'draft','parent_attempt':None},[],2,[])['prompt'],ref))
        c.budget.claim_l1_slot(vid);c.service.evaluate(vid,'L1')
        a=read(c.service.path(vid,'L1')/'attempts/A01.json');self.assertEqual(a['seed_behavior']['verdict'],'verified');self.assertIsNone(a['parent_attempt'])
        from a11v09.s2.behavior import seed_check
        self.assertEqual(seed_check(c,ref,'R99999')['verdict'],'unknown')
