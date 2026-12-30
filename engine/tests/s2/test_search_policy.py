"""Stage 2 production controller path, exact offline fixture functions only."""
import json,os,sys,unittest
from unittest.mock import patch
from tests.s2.helpers import Case
from tests.s2.test_investigation import controller,evidence,query
from a11v09.core import read,save,AdmissionError,IsolationUnavailable,BudgetExhausted,digest
from a11v09.s2.campaign import CampaignController
from a11v09.s2.model_gateway import DeterministicTransport
from a11v09.s2.meta import fixture_meta
from a11v09.s2.task import fixture_code,next_action
from a11v09.s2.search_policy import (IDS,DEFAULTS,FIXTURE_PARENT,FIXTURE_GUIDE,FIXTURE_FEEDBACK,FIXTURE_TREE,FIXTURE_STOP,FIXTURE_BAD_PARENT,FIXTURE_SELECT_VALID,catalog,simulate,sample_states,choose,combine)

def change_cases(codes):
    out=[]
    for name,code in codes.items():
        item=catalog()['entries'][name]['extension_cases'];
        for case in item['cases'].values():case['expected']=simulate(code,case['input'])
        out.append(item)
    return out

class PolicyTransport(DeterministicTransport):
    def __init__(self,codes,query_first=True,delete=None):self.codes=codes;self.query_first=query_first;self.delete=delete or []
    def __call__(self,role,model,payload,timeout):
        r=super().__call__(role,model,payload,timeout)
        if payload.get('phase')=='plan':
            if self.query_first:
                self.query_first=False;r['content']=json.dumps(query());return r
            p=fixture_meta(payload);p['parent_id']=payload['state']['eligible_parents'][-1];p['goal']='fixture programmable search';p['target_files']=['policy/'+k+'.py' for k in self.codes]+self.delete;p['options'][0].update(primary_module='policy',mechanism=next(iter(self.codes),'select_parent'));p['options'][1].update(primary_module='prompt',mechanism='generate');r['content']=json.dumps(p)
        elif payload.get('phase')=='implement':
            p=payload['plan'];r['content']=json.dumps({'decision_id':p['decision_id'],'parent_id':p['parent_id'],'parent_hash':payload['parent_hash'],'writes':[{'path':'policy/'+k+'.py','reason':'fixture control','content':v} for k,v in self.codes.items()],'deletes':[{'path':p,'reason':'restore builtin'} for p in self.delete],'policy_update':None,'extension_cases':change_cases(self.codes)})
        elif role=='task' and payload.get('attempt_number'):
            r['content']=fixture_code(payload['attempt_number']);r['finish_reason']='stop'
        return r

class SearchPolicy(Case):
    def child(self,c,codes,query_first=True,delete=None):
        c.gateway.transport=PolicyTransport(codes,query_first,delete)
        c.decisions(['create_child'],['V000-L1']);return c.vm.list()[-1]

    def test_II03_query_admit_and_actual_prompt(self):
        c=controller(self,children=2);codes={'choose_strategy':DEFAULTS['choose_strategy'],'select_parent':FIXTURE_PARENT,'decide_next_action':FIXTURE_GUIDE,'build_feedback':FIXTURE_FEEDBACK};vid=self.child(c,codes)
        adm=c.vm.admission(vid);self.assertEqual(adm['status'],'passed',adm);self.assertEqual(len(adm['extensions']),4);self.assertTrue(adm['system_integration']['invocations'])
        self.assertEqual(read(c.work/'decisions/D0001/investigation/completed.json')['rounds'][0]['round'],1)
        c.service.evaluate(vid,'L1');row=read(c.service.path(vid,'L1')/'attempts/A03.json');plan=read(c.service.path(vid,'L1')/'plans/A03.json');payload=read(c.work/'requests'/(row['request_ids'][0]+'-payload.json'))['payload']
        previous=[read(c.service.path(vid,'L1')/'attempts'/f'A{i:02d}.json') for i in (1,2)];default=next_action('greedy',previous,True)
        self.assertNotEqual(row['parent_attempt'],default['parent_attempt']);self.assertIn((c.work/previous[row['parent_attempt']-1]['code_ref']).read_text(encoding='utf8'),payload['prompt']);self.assertIn('fixture programmed feedback',payload['prompt']);self.assertTrue(row['search_policy']['feedback_delivered']);self.assertEqual(len(plan['control']['records']),4)
        evidence('II03_actual_control.json',{'version':vid,'admission':adm,'default':default,'plan':plan,'row':row,'actual_payload':payload,'query':read(c.work/'decisions/D0001/investigation/completed.json')})
        before=len(c.state['requests']);c=CampaignController(c.work);self.assertEqual(c.service.evaluate(vid,'L1')['status'],'done');self.assertEqual(len(c.state['requests']),before)
        # Delete all four optional files; existing strategy.json restores builtin.
        c.gateway.transport=PolicyTransport({},False,['policy/'+k+'.py' for k in codes]);c.decisions(['create_child'],[vid+'-L1']);deleted=c.vm.list()[-1]
        self.assertEqual(c.vm.admission(deleted)['status'],'passed');self.assertFalse(any((c.vm.root/deleted/'harness/policy'/f'{k}.py').exists() for k in codes))
        self.assertEqual(c.vm.admission(deleted)['extensions'],[])

    def test_II04_system_invariant_rejects_self_consistent_and_combination(self):
        c=controller(self);vid=self.child(c,{'select_parent':FIXTURE_BAD_PARENT},False);adm=c.vm.admission(vid);self.assertEqual(adm['status'],'rejected',adm)
        # All three declared cases are valid individually; mixed valid/failed
        # history creates an incompatible default repair + valid custom parent.
        vid=self.child(c,{'select_parent':FIXTURE_SELECT_VALID},False);combined=c.vm.admission(vid);self.assertEqual(combined['status'],'rejected',combined);self.assertIn('combination',combined['error'])
        evidence('II04_rejections.json',{'invalid_parent':adm,'invalid_combination':combined})

    def test_II05_third_runtime_failure_terminal_and_restored(self):
        c=controller(self);vid=self.child(c,{'build_feedback':FIXTURE_FEEDBACK},False);self.assertEqual(c.vm.admission(vid)['status'],'passed')
        from a11v09.s2 import search_policy as sp
        original=sp.simulate
        def fail(code,payload):
            if code==FIXTURE_FEEDBACK and payload['state']['attempt_number']==3:raise AdmissionError('fixture function exception')
            return original(code,payload)
        c.budget.claim_l1_slot(vid)
        with patch.object(sp,'simulate',side_effect=fail):r=c.service.evaluate(vid,'L1')
        self.assertEqual(r['status'],'failed');self.assertEqual(r['total_candidates'],2);self.assertIsNone(r['policy_score']);self.assertIn('policy_runtime_failure',r['stop_reasons']);self.assertFalse(c.eligible(vid))
        requests=[x for x in c.state['requests'].values() if x['evaluation_id']==vid+'-L1' and x['purpose']=='generate'];self.assertEqual(len(requests),2)
        c=CampaignController(c.work);n=len(c.state['requests']);self.assertEqual(c.service.evaluate(vid,'L1'),r);self.assertEqual(len(c.state['requests']),n);self.assertIn(vid,c.state['slots'])
        context=c.context.build([vid+'-L1'],['record_only']);node=next(x for x in context['tree_summary'] if x['version_id']==vid);self.assertIn('control_failure',node['evidence']);self.assertNotEqual(c.next_required_job(),(vid,'L1'))
        c.decisions(['record_only'],[vid+'-L1']); actual=next(read(p)['payload'] for p in sorted((c.work/'requests').glob('*-payload.json'),reverse=True) if read(p)['payload'].get('phase')=='plan');self.assertTrue(any(x['version_id']==vid and 'control_failure' in x['evidence'] for x in actual['state']['tree_summary']))
        evidence('II05_failed_version.json',{'evaluation':r,'requests':requests,'context_node':node,'actual_next_plan':actual})

    def test_II03_each_entry_and_isolation(self):
        from types import SimpleNamespace
        c=SimpleNamespace(evals={},work=self.root,persist=lambda:None);empty,tied,failed,mixed,_=sample_states();
        def invoke(codes):return lambda n,p,d:simulate(codes[n],p) if n in codes else d
        self.assertEqual(choose(c,empty,'greedy',invoke({'choose_strategy':FIXTURE_TREE})),'tree')
        action=combine(c,tied,'greedy',{'action':'improve','parent_attempt':1},invoke({'select_parent':FIXTURE_PARENT}));self.assertEqual(action['parent_attempt'],2)
        self.assertEqual(combine(c,tied,'greedy',{'action':'improve','parent_attempt':1},invoke({'decide_next_action':FIXTURE_STOP}))['action'],'stop')
        self.assertEqual(combine(c,tied,'greedy',{'action':'improve','parent_attempt':1},invoke({'build_feedback':FIXTURE_FEEDBACK}))['feedback'],'fixture programmed feedback')
        self.assertEqual(combine(c,tied,'independent',{'action':'draft','parent_attempt':None},invoke({'build_feedback':FIXTURE_FEEDBACK}))['feedback'],'')
        with self.assertRaises(IsolationUnavailable):simulate('def run(payload):\n    return {}\n',{})

    def test_II04_inherited_tool_changed_with_hook_and_policy(self):
        from a11v09.s2.capabilities import examples
        from a11v09.s2.changes import FIXTURE_BAD_TOOL
        c=controller(self,children=2)
        def stage(parent,decision,writes,cases):
            p={'decision_id':decision,'parent_id':parent,'goal':'fixture dependency','target_files':[x['path'] for x in writes],'memory':{'selected_ids':[],'reason':'fixture'}}
            ch={'decision_id':decision,'parent_id':parent,'parent_hash':c.vm.get(parent)['harness_hash'],'writes':writes,'deletes':[],'policy_update':None,'extension_cases':cases}
            return c.changes.stage(p,ch)['version_id']
        ex=examples()['column_summary'];a=stage('V000','D9101',ex['writes'],ex['extension_cases']);self.assertEqual(c.vm.admission(a)['status'],'passed');c.service.evaluate(a,'L1')
        switch=examples()['switch_second'];tool=ex['extension_cases'][0];
        for case in tool['cases'].values():case['expected']={'columns':0}
        writes=[{'path':'tools/column_summary.py','reason':'fixture changed tool','content':FIXTURE_BAD_TOOL},{'path':'policy/choose_strategy.py','reason':'fixture policy','content':DEFAULTS['choose_strategy']}]+switch['writes']
        b=stage(a,'D9102',writes,[tool]+switch['extension_cases']+change_cases({'choose_strategy':DEFAULTS['choose_strategy']}));adm=c.vm.admission(b);self.assertEqual(adm['status'],'passed',adm)
        calls=adm['system_integration']['invocations'];self.assertTrue(any(x['entry']=='hook/column_diagnostic' for x in calls));self.assertTrue(any(x['entry']=='tool/column_summary' for x in calls));c.service.evaluate(b,'L1');row=read(c.service.path(b,'L1')/'attempts/A02.json');self.assertEqual(row['strategy'],'tree');self.assertEqual(row['search_policy']['control']['requested'],'greedy')
        evidence('II04_dependency_and_switch.json',{'admission':adm,'actual_attempt':row})

    def test_II03_resume_committed_control_plan(self):
        c=controller(self);vid=self.child(c,{'build_feedback':FIXTURE_FEEDBACK},False);original=c.gateway.call
        def cut(role,purpose,payload,key,*args,**kwargs):
            if key==vid+'-L1-A03':raise KeyboardInterrupt()
            return original(role,purpose,payload,key,*args,**kwargs)
        with patch.object(c.gateway,'call',side_effect=cut):
            with self.assertRaises(KeyboardInterrupt):c.service.evaluate(vid,'L1')
        folder=c.service.path(vid,'L1');plan=read(folder/'plans/A03.json');c=CampaignController(c.work);from a11v09.s2 import search_policy as sp
        original=sp.simulate
        def forbid(code,p):
            if p['state']['attempt_number']==3:raise AssertionError('committed controller function rerun')
            return original(code,p)
        with patch.object(sp,'simulate',side_effect=forbid):c.service.evaluate(vid,'L1')
        self.assertEqual(read(folder/'plans/A03.json'),plan)

    @unittest.skipUnless(sys.platform=='linux' and os.environ.get('A11_S2_TEST_QUALIFICATION'),'II-06 requires target Linux T26 qualification')
    def test_II06_real_sandbox_fake_model_and_training(self):
        # Only the extension boundary uses the real runner. All model and
        # candidate execution paths retain the deterministic offline fixture.
        from a11v09.s2.search_policy import Runtime
        c=controller(self);c.paths['qualification']=os.environ['A11_S2_TEST_QUALIFICATION'];admit=c.changes.admit_extensions;invoke=Runtime.invoke
        def real_admit(*args,**kwargs):
            with patch.object(c,'offline',False):return admit(*args,**kwargs)
        def real_invoke(runtime,*args,**kwargs):
            with patch.object(c,'offline',False):return invoke(runtime,*args,**kwargs)
        with patch.object(c.changes,'admit_extensions',side_effect=real_admit),patch.object(Runtime,'invoke',real_invoke):
            vid=self.child(c,{'build_feedback':FIXTURE_FEEDBACK},False);adm=c.vm.admission(vid);self.assertEqual(adm['status'],'passed',adm);self.assertEqual(adm['source'],'real');self.assertTrue(adm['extensions'][0]['identity']);r=c.service.evaluate(vid,'L1');self.assertEqual(r['status'],'done')
            row=read(c.service.path(vid,'L1')/'attempts/A01.json');p=read(c.work/'requests'/(row['request_ids'][0]+'-payload.json'));self.assertIn('fixture programmed feedback',p['payload']['prompt'])
        evidence('II06_real_sandbox.json',{'admission':adm,'evaluation':r,'actual_payload':p,'fixture_model_training':True})

    def test_Patch01_D_metric_direction(self):
        from a11v09.s2.search_policy import admission_integration
        from a11v09.s2 import search_policy as sp
        from a11v09.harness import validate
        from a11v09.s2.adapters.registry import get_spec
        from types import SimpleNamespace
        proofs=[]
        for task,parent in [('jigsaw',2),('spooky',1)]:
            folder=self.root/task;folder.mkdir()
            c=controller(SimpleNamespace(root=folder),task=task)
            # Same production admission code on the actual task adapter.
            v=self.child(c,{'select_parent':DEFAULTS['select_parent']},False)
            receipt=c.vm.admission(v);self.assertEqual(receipt['status'],'passed')
            root=c.vm.root/v/'harness';policy,specs=validate(root)
            with patch.object(sp,'simulate',wraps=sp.simulate) as actual:
                adm=admission_integration(c,root,v,policy,specs,receipt['extensions'])
            payloads=[args[1] for args,_ in actual.call_args_list]
            unequal=next(x for x in payloads if len(x['state']['history'])==2 and x['state']['history'][0]['dev']!=x['state']['history'][1]['dev'] and x['state']['history'][1]['valid'])
            self.assertEqual(unequal['default_parent'],parent);self.assertEqual(unequal['state']['best_attempt'],parent)
            self.assertEqual(unequal['state']['higher_is_better'],get_spec(task).higher_is_better)
            row=next(x for x in adm['scenarios'] if x['scenario']=='unequal')
            self.assertEqual(row['higher_is_better'],get_spec(task).higher_is_better)
            self.assertEqual(row['default']['parent_attempt'],parent);self.assertEqual(row['state_best_attempt'],parent)
            self.assertEqual(row['action']['parent_attempt'],parent)
            self.assertEqual(next(x for x in adm['scenarios'] if x['scenario']=='failed')['action']['action'],'repair')
            proofs.append({'task':task,'scenarios':adm['scenarios'],'actual_unequal_policy_input':unequal,'invocations':adm['invocations']})
        evidence('Patch01_D.json',proofs)
