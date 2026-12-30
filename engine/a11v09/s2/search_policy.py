"""Optional Search Policy components, routed through the existing ManualRunner.

All four fixed files define run(payload). No candidate module is imported here.
"""
import time,uuid
from ..core import AdmissionError,IntegrityError,IsolationUnavailable,BudgetExhausted,digest,read,save,sha,redact
from ..manual import check_value
from .behavior import assert_task_safe,attempt_facts,_verified_bytes

IDS=('choose_strategy','select_parent','decide_next_action','build_feedback')
PATHS=tuple('policy/'+x+'.py' for x in IDS)
STRATEGIES=('greedy','tree','independent','oneshot')
def obj(**props):return {'type':'object','properties':{k:({'type':v} if isinstance(v,str) else v) for k,v in props.items()}}
HISTORY=obj(attempt='integer',parent_attempt='integer',action='string',strategy='string',valid='boolean',status='string',dev_available='boolean',dev='number',error='string',elapsed='number',elapsed_available='boolean',source_sha256='string',prompt_sha256='string',dev_sha256='string',source='string',diff='string',diagnostic='string',feedback='string',clipped='boolean')
STATE=obj(task='string',higher_is_better='boolean',attempt_number='integer',remaining_calls='integer',remaining_seconds='number',consecutive_failures='integer',stale_valid='integer',best_attempt='integer',best_dev_available='boolean',best_dev='number',history={'type':'array','items':HISTORY,'max_items':5})
CONTRACTS={
 'choose_strategy':{'input':obj(state=STATE,configured_strategy='string'),'output':obj(strategy='string')},
 'select_parent':{'input':obj(state=STATE,strategy='string',default_action='string',default_parent='integer'),'output':obj(parent_attempt='integer')},
 'decide_next_action':{'input':obj(state=STATE,strategy='string',parent_attempt='integer',default_action='string'),'output':obj(action='string',guidance='string')},
 'build_feedback':{'input':obj(state=STATE,strategy='string',action='string',parent_attempt='integer',guidance='string'),'output':obj(text='string')}}
DEFAULTS={
 'choose_strategy':'def run(payload):\n    return {"strategy": payload["configured_strategy"]}\n',
 'select_parent':'def run(payload):\n    return {"parent_attempt": payload["default_parent"]}\n',
 'decide_next_action':'def run(payload):\n    return {"action": payload["default_action"], "guidance": ""}\n',
 'build_feedback':'def run(payload):\n    return {"text": ""}\n'}
FIXTURE_TREE='def run(payload):\n    return {"strategy": "tree"}\n'
FIXTURE_PARENT='def run(payload):\n    return {"parent_attempt": (2 if payload["default_parent"] == 1 else 1) if payload["state"]["attempt_number"] >= 3 and payload["default_action"] == "improve" and payload["state"]["history"][0]["valid"] and payload["state"]["history"][1]["valid"] else payload["default_parent"]}\n'
FIXTURE_GUIDE='def run(payload):\n    return {"action": payload["default_action"], "guidance": "fixture guidance" if payload["strategy"] == "greedy" else ""}\n'
FIXTURE_FEEDBACK='def run(payload):\n    return {"text": "fixture programmed feedback" if payload["strategy"] == "greedy" else ""}\n'
FIXTURE_BAD_PARENT='def run(payload):\n    return {"parent_attempt": 99}\n'
FIXTURE_BAD_ACTION='def run(payload):\n    return {"action": "improve", "guidance": ""}\n'
FIXTURE_SELECT_VALID='def run(payload):\n    return {"parent_attempt": 1 if payload["state"]["history"] and payload["state"]["history"][0]["valid"] else payload["default_parent"]}\n'
FIXTURE_STOP='def run(payload):\n    return {"action": "stop" if payload["state"]["attempt_number"] > 1 else "draft", "guidance": "fixture stop" if payload["state"]["attempt_number"] > 1 else ""}\n'

def simulate(code,p):
    """Exact trusted fixture bytes only, never evaluate arbitrary model Python."""
    if code==DEFAULTS['choose_strategy']:return {'strategy':p['configured_strategy']}
    if code==DEFAULTS['select_parent']:return {'parent_attempt':p['default_parent']}
    if code==DEFAULTS['decide_next_action']:return {'action':p['default_action'],'guidance':''}
    if code==DEFAULTS['build_feedback']:return {'text':''}
    if code==FIXTURE_TREE:return {'strategy':'tree'}
    if code==FIXTURE_PARENT:return {'parent_attempt':(2 if p['default_parent']==1 else 1) if p['state']['attempt_number']>=3 and p['default_action']=='improve' and p['state']['history'][0]['valid'] and p['state']['history'][1]['valid'] else p['default_parent']}
    if code==FIXTURE_GUIDE:return {'action':p['default_action'],'guidance':'fixture guidance' if p['strategy']=='greedy' else ''}
    if code==FIXTURE_FEEDBACK:return {'text':'fixture programmed feedback' if p['strategy']=='greedy' else ''}
    if code==FIXTURE_SELECT_VALID:return {'parent_attempt':1 if p['state']['history'] and p['state']['history'][0]['valid'] else p['default_parent']}
    if code==FIXTURE_BAD_PARENT:return {'parent_attempt':99}
    if code==FIXTURE_BAD_ACTION:return {'action':'improve','guidance':''}
    if code==FIXTURE_STOP:return {'action':'stop' if p['state']['attempt_number']>1 else 'draft','guidance':'fixture stop' if p['state']['attempt_number']>1 else ''}
    raise IsolationUnavailable('unrecognized policy fixture; qualified Linux required')

def spec_for(path):
    return {'id':path.stem,'kind':'policy','code':path.name,'contract':CONTRACTS[path.stem],'sha256':sha(path),'timeout':2,'max_output':8192,'resources':[]}

def state(c,history,view):
    from .adapters.registry import get_spec
    task=get_spec(c.spec['task_id']);rows=[];first=''
    if len(history)>5:raise AdmissionError('search history exceeds contract')
    import difflib
    for row in history:
        f=attempt_facts(row);b=_verified_bytes(c,row.get('code_ref'),row.get('code_sha256'));source=b.decode() if b else ''
        assert_task_safe(c,source,'policy_local_source',numeric=False)
        if not first:first=source
        diff='\n'.join(difflib.unified_diff(first[:4000].splitlines(),source[:4000].splitlines(),n=1))
        run=f.get('execution') or {};delivery=f.get('delivery') or {};score=row.get('dev_score')
        diagnostic=str(redact(run.get('diagnostic') or row.get('diagnostic') or ''))[:600];feedback=str(redact(delivery.get('feedback') or ''))[:600]
        assert_task_safe(c,[diagnostic,feedback],'policy_local_feedback',numeric=False)
        rows.append(dict(attempt=row['attempt'],parent_attempt=row.get('parent_attempt') or 0,action=row['action'],strategy=row['strategy'],valid=bool(row['valid']),status=row['status'],dev_available=score is not None,dev=score if score is not None else 0,error=row.get('error_type') or '',elapsed=run.get('elapsed_seconds') or 0,elapsed_available=run.get('elapsed_seconds') is not None,source_sha256=f.get('code_sha256') or '',prompt_sha256=f.get('prompt_sha256') or '',dev_sha256=f.get('dev_file_sha256') or '',source=source[:2500],diff=diff[:1200],diagnostic=diagnostic,feedback=feedback,clipped=len(source)>2500 or len(diff)>1200))
    valid=[x for x in rows if x['valid'] and x['dev_available']];best=max(valid,key=lambda x:x['dev'] if task.higher_is_better else -x['dev']) if valid else None
    s=dict(task=task.description,higher_is_better=task.higher_is_better,attempt_number=view['attempt_number'],remaining_calls=view['remaining_calls'],remaining_seconds=view['remaining_seconds'],consecutive_failures=view['consecutive_failures'],stale_valid=view['stale_valid'],best_attempt=best['attempt'] if best else 0,best_dev_available=bool(best),best_dev=best['dev'] if best else 0,history=rows)
    while len(repr(s).encode())>60000:
        longest=max(((len(x[k]),x,k) for x in rows for k in ('source','diff','feedback','diagnostic')),key=lambda x:x[0],default=(0,None,None))
        if not longest[0]:raise AdmissionError('search state index too large')
        _,x,k=longest;x[k]=x[k][:len(x[k])//2];x['clipped']=True
    check_value(s,STATE);return s

def restricted(s,strategy):
    if strategy not in ('independent','oneshot'):return s
    return dict(s,history=[],best_attempt=0,best_dev=0,best_dev_available=False,stale_valid=0,consecutive_failures=0)

def validate_output(c,name,p,out):
    check_value(out,CONTRACTS[name]['output']);s=p['state'];rows=s['history'];strategy=p.get('strategy')
    if name=='choose_strategy':
        if out['strategy'] not in STRATEGIES or (p['configured_strategy']=='oneshot' and out['strategy']!='oneshot') or (out['strategy']=='oneshot' and s['attempt_number']>1):raise AdmissionError('invalid requested strategy')
    elif name=='select_parent':
        parent=out['parent_attempt'];available=[x['attempt'] for x in rows if x['status']!='skipped_duplicate' and (x['source_sha256'] or not x['valid'] and x['error'])]
        if parent and (parent not in available or strategy in ('independent','oneshot')):raise AdmissionError('invalid parent selection')
    elif name=='decide_next_action':
        action=out['action'];guidance=out['guidance'];parent=p['parent_attempt'];row=next((x for x in rows if x['attempt']==parent),None)
        if len(guidance.encode())>2048:raise AdmissionError('guidance too long')
        assert_task_safe(c,guidance,'policy_guidance')
        if strategy in ('independent','oneshot') and (action!='draft' or parent or guidance):raise AdmissionError('isolated strategy must draft without feedback')
        if not rows and action!='draft':raise AdmissionError('first attempt must draft')
        if action=='draft' and parent or action=='improve' and (not row or not row['valid']) or action=='repair' and (not row or row['valid'] or row['status']=='skipped_duplicate' or not (row['source_sha256'] or row['error'])) or action=='stop' and (not rows or not guidance.strip()) or action not in ('draft','improve','repair','stop'):raise AdmissionError('invalid action/parent combination')
    else:
        text=out['text'];
        if len(text.encode())>4096 or strategy in ('independent','oneshot') and text:raise AdmissionError('feedback contract')
        assert_task_safe(c,text,'policy_feedback')
    return out

def choose(c,s,configured,invoke):
    p={'state':s,'configured_strategy':configured};return validate_output(c,'choose_strategy',p,invoke('choose_strategy',p,{'strategy':configured}))['strategy']

def combine(c,s,strategy,default,invoke):
    s=restricted(s,strategy);p={'state':s,'strategy':strategy,'default_action':default['action'],'default_parent':default['parent_attempt'] or 0}
    parent=validate_output(c,'select_parent',p,invoke('select_parent',p,{'parent_attempt':p['default_parent']}))['parent_attempt']
    p={'state':s,'strategy':strategy,'parent_attempt':parent,'default_action':default['action']}
    # Preserve legacy defaults (including repair of a response without source)
    # only when the action and parent entries are both absent.
    out=invoke('decide_next_action',p,{'action':default['action'],'guidance':''});
    validate_output(c,'decide_next_action',p,out)
    action=out['action'];guidance=out['guidance']
    if action=='stop':return {'action':'stop','parent_attempt':parent or None,'guidance':guidance,'feedback':''}
    p={'state':s,'strategy':strategy,'action':action,'parent_attempt':parent,'guidance':guidance}
    text=validate_output(c,'build_feedback',p,invoke('build_feedback',p,{'text':''}))['text']
    return {'action':action,'parent_attempt':parent or None,'guidance':guidance,'feedback':text}

def section(action):
    guidance=action.get('guidance','');text=action.get('feedback','')
    return '\nUNTRUSTED SEARCH POLICY FEEDBACK (advice only): '+__import__('json').dumps({'guidance':guidance,'text':text},ensure_ascii=False) if guidance or text else ''

class Runtime:
    def __init__(self,c,vid,folder,i,specs,deadline=None):
        self.c=c;self.vid=vid;self.deadline=deadline;self.folder=folder/'plans'/f'A{i:02d}-control';self.specs={s['id']:s for s in specs if s['kind']=='policy'};self.root=c.vm.root/vid/'harness';self.records=[]
    def freeze(self,build):
        from .campaign import read_decision_artifact,save_decision_artifact
        p=self.folder/'state.json'
        if p.exists():return read_decision_artifact(p)
        s=build();save_decision_artifact(p,s);self.c.persist();return s
    def invoke(self,name,p,default):
        if name not in self.specs:return default
        from .campaign import read_decision_artifact,save_decision_artifact
        spec=self.specs[name];contract=dict(spec['contract'],kind='policy',source_sha256=spec['sha256']);check_value(p,contract['input']);path=self.folder/(name+'.json')
        identity={'version':self.vid,'entry':name,'source_sha256':spec['sha256'],'input_sha256':digest(p)}
        if path.exists():
            record=read_decision_artifact(path)
            if record['identity']!=identity:raise IntegrityError('policy input changed')
            if record['status']=='failed':raise AdmissionError('recorded policy runtime failure: '+name)
            out=record['output']
        else:
            start=time.monotonic()
            try:
                if p['state']['remaining_seconds']<=0 or p['state']['remaining_calls']<=0 or self.deadline is not None and self.deadline-self.c.clock()<=(0 if self.c.offline else 45):raise BudgetExhausted('policy time or call budget')
                code=(self.root/'policy'/spec['code']).read_bytes()
                if sha(self.root/'policy'/spec['code'])!=spec['sha256']:raise IntegrityError('policy source changed')
                if self.c.offline:out=simulate(code.decode(),p)
                else:
                    from .changes import qualification_runner
                    from .requalification import ensure_receipt
                    runner=qualification_runner(self.c);receipt=next(x for x in self.c.vm.admission(self.vid)['extensions'] if x['key']==['policy',name]);receipt=ensure_receipt(self.c,self.vid,spec,receipt,runner)
                    out=runner.invoke(self.folder/(name+'-'+uuid.uuid4().hex[:10]),code,contract,p,receipt)
                validate_output(self.c,name,p,out)
            except AdmissionError:
                save_decision_artifact(path,{'identity':identity,'status':'failed','error':'policy_contract_or_execution','elapsed_seconds':time.monotonic()-start});self.c.persist();raise AdmissionError('policy runtime failure: '+name) from None
            record={'identity':identity,'status':'passed','output':out,'elapsed_seconds':time.monotonic()-start,'source':self.c.source};save_decision_artifact(path,record);self.c.persist()
        self.records.append(record);return out

def sample_states(higher_is_better=True):
    """Independent host fixtures; exact fields, explicit missing values."""
    base=dict(task='fixture task',higher_is_better=higher_is_better,attempt_number=1,remaining_calls=5,remaining_seconds=60,consecutive_failures=0,stale_valid=0,best_attempt=0,best_dev_available=False,best_dev=0,history=[])
    def row(i,valid):return dict(attempt=i,parent_attempt=max(0,i-1),action='draft' if i==1 else 'improve',strategy='greedy',valid=valid,status='valid' if valid else 'failed',dev_available=valid,dev=.5 if valid else 0,error='' if valid else 'RuntimeError',elapsed=1,elapsed_available=True,source_sha256='fixture',prompt_sha256='fixture',dev_sha256='fixture' if valid else '',source='',diff='',diagnostic='',feedback='',clipped=False)
    good=dict(base,attempt_number=3,remaining_calls=3,best_attempt=1,best_dev_available=True,best_dev=.5,history=[row(1,True),row(2,True)])
    fail=dict(base,attempt_number=2,remaining_calls=4,consecutive_failures=1,history=[row(1,False)])
    mixed=dict(good,history=[row(1,True),row(2,False)],consecutive_failures=1)
    unequal=dict(good,best_attempt=2 if higher_is_better else 1,best_dev=.6 if higher_is_better else .4,history=[dict(row(1,True),dev=.4),dict(row(2,True),dev=.6)])
    return [base,good,fail,mixed,unequal]

def catalog(higher_is_better=True):
    examples={}
    for name in IDS:
        cases={}
        for tag,s,action,parent in zip(('normal','boundary','special'),sample_states(higher_is_better),('draft','improve','repair'),(0,1,1)):
            payloads={'choose_strategy':{'state':s,'configured_strategy':'greedy'},'select_parent':{'state':s,'strategy':'greedy','default_action':action,'default_parent':parent},'decide_next_action':{'state':s,'strategy':'greedy','parent_attempt':parent,'default_action':action},'build_feedback':{'state':s,'strategy':'greedy','action':action,'parent_attempt':parent,'guidance':''}}
            p=payloads[name];cases[tag]={'input':p,'expected':simulate(DEFAULTS[name],p)}
        examples[name]={'path':'policy/'+name+'.py','entry':'run(payload)','contract':CONTRACTS[name],'source':DEFAULTS[name],'extension_cases':{'kind':'policy','id':name,'cases':cases}}
    return {'entries':examples,'rules':'0 means no parent; improve valid local parent; repair failed local source; draft no parent; stop after history with reason. Independent/oneshot draft without feedback. Missing Dev has dev_available=false; never rank placeholder. No scoring, network, filesystem or investigation tools.'}

def admission_integration(c,root,vid,policy,specs,receipts):
    """System-owned scenario matrix. Reuses the admitted bytes and runner.invoke,
    not model-authored expected outputs. No model or training calls or slots.
    """
    from ..harness import render
    from .changes import simulate_extension,qualification_runner
    from .observations import build,project
    from .task import EarlyStopState,next_action
    from .interventions import strategy_decision
    from .behavior import diagnostic_section
    from .config import stage2
    registry={(x['kind'].rstrip('s'),x['id']):x for x in specs}
    proofs={tuple(x['key']):x for x in receipts};trace=[];runner=None if c.offline or not specs else qualification_runner(c)
    def invoke(spec,p,scenario):
        kind=spec['kind'].rstrip('s');name=spec['id'];contract=dict(spec['contract'],kind=kind,source_sha256=spec['sha256']);check_value(p,contract['input']);code=(root/spec['kind']/spec['code']).read_bytes()
        try:
            if c.offline:out=simulate_extension(code.decode(),p)
            else:out=runner.invoke(c.work/'admission'/vid/('system-'+scenario+'-'+kind+'-'+name+'-'+uuid.uuid4().hex[:8]),code,contract,p,proofs[(kind,name)])
            check_value(out,contract['output']);assert_task_safe(c,out,'admission_system_output')
            if kind=='policy':validate_output(c,name,p,out)
        except AdmissionError as exc:raise AdmissionError('system invariant '+scenario+' '+kind+'/'+name+': '+str(exc)[:160]) from None
        trace.append({'scenario':scenario,'entry':kind+'/'+name,'source_sha256':spec['sha256'],'input_sha256':digest(p),'output_sha256':digest(out),'source':c.source});return out
    def hook_effects(stage,view,scenario):
        effects=[]
        for spec in sorted((s for s in specs if s['kind']=='hooks' and s['event']==stage),key=lambda x:(x.get('priority',0),x['id'])):
            try:p=project(view,spec['contract']['input'])
            except AdmissionError:continue # unavailable observation, never synthesize null into exact schema
            out=invoke(spec,p,scenario)
            if set(out)-{'tool','payload','diagnostic','suggested_strategy','switch_strategy','skip_duplicate'}:raise AdmissionError('combined hook output capability exceeded: '+spec['id'])
            if 'switch_strategy' in out and out['switch_strategy'] not in ('','greedy','tree','independent'):raise AdmissionError('invalid hook switch value: '+spec['id'])
            if 'tool' in out:
                tool=registry.get(('tool',out['tool']))
                if not tool or out['tool'] not in spec.get('dependencies',[]):raise AdmissionError('combined undeclared tool: '+spec['id'])
                inp=project(p,tool['contract']['input'])
                if 'payload' in out and out['payload']!=inp:raise AdmissionError('combined tool payload exceeds caller: '+spec['id'])
                out={'tool':out['tool'],'result':invoke(tool,inp,scenario)}
            effects.append({'id':spec['id']+'-'+scenario,'hook':spec['id'],'priority':spec.get('priority',0),'event':stage,'effect':out})
        return effects
    decisions=[]
    from .adapters.registry import get_spec
    higher=get_spec(c.spec['task_id']).higher_is_better
    samples=sample_states(higher)
    for scenario,s in zip(('empty','tied','failed','mixed','unequal'),samples):
        # Candidate history on this synthetic validation path has no disk refs.
        history=[{'attempt':x['attempt'],'action':x['action'],'parent_attempt':x['parent_attempt'] or None,'strategy':x['strategy'],'status':x['status'],'valid':x['valid'],'dev_score':x['dev'] if x['dev_available'] else None} for x in s['history']]
        st=EarlyStopState(higher_is_better=higher,**c.spec["early_stop"])
        for row in history:st.update(row['dev_score'])
        configured=(policy.get('actions') or [policy['strategy']])[min(s['attempt_number']-1,len(policy.get('actions') or [policy['strategy']])-1)]
        if configured=='oneshot' and history:continue
        def call(name,p,default):return invoke(registry[('policy',name)],p,scenario) if ('policy',name) in registry else default
        active=any(k[0]=='policy' for k in registry);requested=choose(c,s,configured,call) if active else configured
        default=next_action(requested,history,higher)
        view=build(c,history,s['attempt_number'],requested,default['action'],st,c.clock()+60)
        for tool in (x for x in specs if x['kind']=='tools'):
            try:inp=project(view,tool['contract']['input'])
            except AdmissionError:continue
            invoke(tool,inp,scenario+'-standalone')
        before=hook_effects('before_plan',view,scenario)
        strategy,switch=strategy_decision(requested,before,requested=='independent')
        default=next_action(strategy,history,higher)
        try:action=combine(c,s,strategy,default,call) if active else default
        except AdmissionError as exc:raise AdmissionError('combined decision '+scenario+': '+str(exc)[:160]) from None
        view.update(strategy=strategy,action=action['action'])
        if action['action']=='stop':decisions.append({'scenario':scenario,'action':action,'strategy':strategy});continue
        effects=before+hook_effects('before_generate',view,scenario)
        selected=next((x for x in history if x['attempt']==action['parent_attempt']),None)
        value=render(root,'debug' if action['action']=='repair' else 'generate',{'task':'fixture','parent':'fixture parent' if action['parent_attempt'] else '', 'dev':selected['dev_score'] if selected and selected['dev_score'] is not None else '', 'error':'RuntimeError','context':'{}'})
        text='\n'.join(m['content'] for m in value['messages'][:-1])+section(action)+diagnostic_section(effects)
        assert_task_safe(c,text,'combined_admission_prompt',numeric=False)
        decisions.append({'scenario':scenario,'strategy':strategy,'action':action,'prompt_sha256':digest(text),'default':default,'higher_is_better':higher,'state_best_attempt':s['best_attempt'],'feedback_delivered':bool(section(action) and section(action) in text),'switch':switch})
        # Other hooks are tested only on schema-available event fields.
        for stage in ('before_execute','after_execute','after_evaluate','on_finish'):
            event_view=dict(view)
            if stage in ('after_execute','after_evaluate'):event_view.update(run_available=True,run_status='executed',run_elapsed_seconds=1,run_timeout=False)
            if stage=='after_evaluate':event_view.update(valid=scenario not in ('failed','mixed'),dev_score=history[-1]['dev_score'] if history else None)
            hook_effects(stage,event_view,scenario)
    return {'source':c.source,'scenarios':decisions,'invocations':trace,'no_model_or_training':True,'tests_sha256':digest(samples)}
