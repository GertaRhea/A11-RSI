"""Versioned read-only guide and strict plan option contract."""
from ..core import AdmissionError,digest,rel
from ..harness import EVENTS,STRATEGIES,validate
from .contracts import exact
from .inheritance import MODES,resolve_source

VERSION='9.4-plan-2'
MODULES={'prompt':['system','generate','debug'],'policy':list(STRATEGIES),'hook':list(EVENTS),'tool':['registered_consumer','paired_hook']}
def mechanism_values(catalog,module):
    return ["inheritance","memory"] if module=="context" else catalog["modules"].get(module,[])
def plan_example():
    return {"history_refs":[],"options":[{"id":"a","primary_module":"prompt","mechanism":"generate","benefit":"Test a feature","risk":"Overfit","effort":"low"},{"id":"b","primary_module":"policy","mechanism":"tree","benefit":"Explore branches","risk":"Few calls","effort":"medium"}],"chosen":"a","rejected":[{"id":"b","reason":"Compare feasible alternatives."}],"retry_difference":"Different feature selection."}

CHECKS={'seed_delivered':('first_draft',MODES),'prompt_rendered':('generate_or_debug',('system','generate','debug')),'strategy_applied':('first_search',STRATEGIES),'hook_invoked':('event',None),'tool_invoked':('event',None),'diagnostic_delivered':('next_request',None),'duplicate_skipped':('before_execute',(True,))}

# The exact sample bytes also drive the offline simulator; arbitrary Python is never executed on host.
COLUMN_TOOL='def run(payload):\n    return {"columns": payload["columns"]}\n'
COLUMN_HOOK='def handle(view):\n    return {"tool": "column_summary"}\n'
SWITCH_HOOK='def handle(view):\n    return {"switch_strategy": "tree" if view["attempt_number"] == 2 else "", "diagnostic": "fixture switch observation"}\n'

def examples():
    import json
    obj=lambda **p:{"type":"object","properties":{k:{"type":v} for k,v in p.items()}}
    def ext(kind,id,code,inputs,outputs,values,expected,event=None,deps=None):
        spec={"id":id,"code":id+".py","timeout":2,"max_output":1024,"resources":["train_summary"],"input_schema":"object","output_schema":"object","contract":{"input":obj(**inputs),"output":obj(**outputs)}}
        if event:spec.update(event=event,priority=10,required=True,dependencies=deps or [])
        paths=[{"path":kind+"s/"+id+".py","content":code,"reason":"bounded example"},{"path":kind+"s/"+id+".json","content":json.dumps(spec,sort_keys=True),"reason":"exact contract"}]
        cases={"kind":kind,"id":id,"cases":{name:{"input":v,"expected":e} for name,v,e in zip(("normal","boundary","special"),values,expected)}}
        return paths,cases
    values=[{"columns":v} for v in (2,0,3)]
    tool,tc=ext("tool","column_summary",COLUMN_TOOL,{"columns":"integer"},{"columns":"integer"},values,values)
    hook,hc=ext("hook","column_diagnostic",COLUMN_HOOK,{"columns":"integer"},{"tool":"string"},values,[{"tool":"column_summary"}]*3,"before_generate",["column_summary"])
    switch,sc=ext("hook","switch_second",SWITCH_HOOK,{"attempt_number":"integer"},{"switch_strategy":"string","diagnostic":"string"},[{"attempt_number":i} for i in (1,2,5)],[{"switch_strategy":"tree" if i==2 else "","diagnostic":"fixture switch observation"} for i in (1,2,5)],"before_plan")
    return {"column_summary":{"writes":tool+hook,"extension_cases":[tc,hc],"behavior_checks":[{"kind":"hook_invoked","when":"event","expected":"column_diagnostic"},{"kind":"tool_invoked","when":"event","expected":"column_summary"},{"kind":"diagnostic_delivered","when":"next_request","expected":"column_diagnostic"}]},"switch_second":{"writes":switch,"extension_cases":[sc],"behavior_checks":[{"kind":"strategy_applied","when":"first_search","expected":"greedy"},{"kind":"hook_invoked","when":"event","expected":"switch_second"}]}}

def build_contract():
    from .observations import FIELDS
    type_groups={"integer":["columns","train_rows","attempt_number","history_count","stale_valid","consecutive_failures","code_bytes","last_input_tokens","last_output_tokens","remaining_calls"],"number":["dev_score","best_dev","run_elapsed_seconds","remaining_seconds"],"boolean":["valid","best_dev_available","code_available","run_available","run_timeout","last_usage_available","exception_available","parent_code_available"],"string":["strategy","action","code_hash","run_status","error_type","last_finish_reason","exception_type","parent_code_hash"],"array":["history"]}
    fields={k:next((t for t,ks in type_groups.items() if k in ks),"unknown") for k in FIELDS}
    events={"before_plan":"before final next_action; strategy/action provisional for legacy only; switch hook cannot read action","before_generate":"final strategy/action; diagnostic delivered current request","before_execute":"candidate code available; no current score or execution","after_execute":"current run receipt; current Dev not graded","after_evaluate":"current row and run; history/best/stale reflect previous attempts","on_finish":"version scope; no new request"}
    return {"version":VERSION,"modules":MODULES,"events":events,"prompt_variables":["task","parent","dev","error","context"],"paths":["prompts/system.md","prompts/generate.md","prompts/debug.md","policy/strategy.json","hooks/<id>.py + .json","tools/<id>.py + .json"],"checks":{k:{"when":v[0],"expected":list(v[1]) if v[1] is not None else "registered ID","type":"boolean" if k=="duplicate_skipped" else "string"} for k,v in CHECKS.items()},"observations":fields,"field_availability":"history, best and stop are prior attempts; values may be null before available; availability flags are booleans. valid/dev_score only after_evaluate. run_* and exception from current receipt, never previous run. parent_code_hash local candidate only.","history_schema":{"attempt":"integer","strategy":"string","action":"string","status":"string","valid":"boolean","dev_score":"number or unavailable","code_sha256":"string or unavailable"},"extensions":{"entry":["handle(view)","run(payload)"],"input":"exact object schema; subset of whitelisted fields","tool":"declared dependencies only; input projection cannot exceed caller fields","output":["tool","payload","diagnostic","suggested_strategy","switch_strategy","skip_duplicate"],"resource":"train_summary","timeout_seconds":[1,2],"max_output":8192,"test_cases":["normal","boundary","special"],"active_actions":{"before_plan":"switch_strategy greedy/tree/independent; empty string abstains; one attempt; no fixed independent/oneshot/L2 override","before_execute":"skip_duplicate true only for proven deterministic offline candidate; real mode denied determinism_unknown","suggested_strategy":"advice only"}},"inheritance":list(MODES),"examples":examples(),"plan_example":plan_example(),"plan_format":{"mechanism":"Exact enum, never prose. Explain in benefit/risk/effort/goal.","enabled_values":dict(MODULES,context=["inheritance","memory"]),"references":"history_refs and reflection.evidence_refs use state.allowed_artifacts version IDs only; empty list allowed. Separate event_ids and memory.selected_ids namespaces.","context":"Only inheritance/memory; compare at least two distinct enabled non-context modules."},"limitations":"No policy or hidden feedback, no arbitrary file access. No changes to scoring, control or budget."}

def build_catalog(c,parents):
    registry={}
    for vid in parents:
        policy,specs=validate(c.vm.root/vid/'harness');registry[vid]={'policy':policy,'registered':[{'kind':s['kind'],'id':s['id'],'event':s.get('event'),'dependencies':s.get('dependencies',[]),'contract':s['contract']} for s in specs]}
    contract=build_contract()
    from .config import stage2
    modules={k:list(v) for k,v in MODULES.items()}
    if stage2(c.spec,'programmable_policy'):
        from .search_policy import catalog,IDS,PATHS
        from .adapters.registry import get_spec
        modules['policy']+=list(IDS);contract['modules']=modules;contract['paths']=contract['paths']+list(PATHS);contract['search_policy']=catalog(get_spec(c.spec['task_id']).higher_is_better);contract['plan_format']['enabled_values']=dict(modules,context=['inheritance','memory'])
    guide={"version":VERSION,"modules":modules,"parents":registry,"events":list(EVENTS),"paths":contract["paths"],"contract":contract,"contract_hash":digest(contract),"offline":c.offline,"active_actions":{"switch_strategy":True,"skip_duplicate":c.offline,"real_duplicate_skip":"disabled: determinism unproven"}}
    guide["catalog_hash"]=digest(guide);return guide

def validate_check_spec(check,plan,registry,offline,final=False):
    import re
    exact(check,("kind","when","expected"))
    k=check["kind"];v=check["expected"]
    if not isinstance(k,str) or k not in CHECKS or check["when"]!=CHECKS[k][0]:raise AdmissionError("behavior kind/when mismatch")
    if k=="duplicate_skipped":
        if type(v) is not bool or v is not True:raise AdmissionError("duplicate_skipped requires JSON true")
        if not offline:raise AdmissionError("real duplicate skip disabled: determinism_unknown")
        if final and not any(x["kind"]=="hooks" and x["event"]=="before_execute" and "skip_duplicate" in x["contract"]["output"]["properties"] for x in registry):raise AdmissionError("no skip hook in final registry")
    elif type(v) is not str:raise AdmissionError("behavior expected must be string")
    elif CHECKS[k][1] is not None:
        if v not in CHECKS[k][1]:raise AdmissionError("invalid behavior expectation")
        if k=="seed_delivered" and v!=plan["inheritance_mode"]:raise AdmissionError("seed mode contradicts plan")
    else:
        if not re.fullmatch(r"[A-Za-z0-9_]{1,64}",v):raise AdmissionError("invalid registered ID")
        kind="tools" if k=="tool_invoked" else "hooks"
        match=next((x for x in registry if x["kind"]==kind and x["id"]==v),None)
        targets=set(plan["target_files"])
        if not match and (final or not {f"{kind}/{v}.py",f"{kind}/{v}.json"}<=targets):raise AdmissionError("unregistered behavior ID: "+v)
        if final and k=="diagnostic_delivered" and not set(match["contract"]["output"]["properties"])&{"diagnostic","tool"}:raise AdmissionError("hook cannot emit diagnostic")
        if final and k=="tool_invoked" and not any(x["kind"]=="hooks" and v in x.get("dependencies",[]) for x in registry):raise AdmissionError("tool has no declared consumer")

def validate_candidate_checks(plan,root,offline):
    _,specs=validate(root)
    for check in plan.get("behavior_checks",[]):validate_check_spec(check,plan,specs,offline,True)

def validate_options(plan,state):
    if plan['plan_contract_version']!=VERSION:raise AdmissionError('plan contract version')
    mode=plan['inheritance_mode'];checks=plan['behavior_checks']
    if plan['action']!='create_child':
        if plan['options'] or plan['target_files'] or plan['rejected'] or plan['chosen'] is not None or checks or mode!='fresh':raise AdmissionError('non-edit plan contains changes')
        return
    options=plan['options']; modules=set();catalog=state['capabilities'];chosen=None
    if not 2<=len(options)<=3:raise AdmissionError('compare 2-3 alternatives')
    for opt in options:
        exact(opt,('id','primary_module','mechanism','benefit','risk','effort'))
        module=opt['primary_module'];mechanism=opt['mechanism']
        if module=='context':
            if mechanism not in mechanism_values(catalog,module):raise AdmissionError('context mechanism')
        elif mechanism not in mechanism_values(catalog,module):raise AdmissionError('disabled or unknown mechanism')
        else:modules.add(module)
        if opt['id']==plan['chosen']:chosen=module
    if len(modules)<2 or chosen is None:raise AdmissionError('compare distinct primary modules')
    if any(not isinstance(x['reason'],str) or not x['reason'].strip() for x in plan['rejected']):raise AdmissionError('missing rejected reason')
    targets=plan['target_files'];prefix={'prompt':'prompts','hook':'hooks','tool':'tools','policy':'policy'}
    for target in targets:
        p=rel(target)
        if len(p.parts)!=2 or p.parts[0] not in prefix.values():raise AdmissionError('illegal plan target')
        if p.parts[0] in ('prompts','policy') and target not in catalog['paths']:raise AdmissionError('illegal fixed target')
        if p.parts[0] in ('hooks','tools') and p.suffix not in ('.py','.json'):raise AdmissionError('extension target')
    if chosen=='context':
        if targets or (mode=='fresh' and not plan['memory']['selected_ids']):raise AdmissionError('empty context choice')
    elif not any(t.startswith(prefix[chosen]+'/') for t in targets):raise AdmissionError('chosen module not declared')
    resolve_source(mode,plan['parent_id'],state['seed_sources'],state['higher_is_better'])
    if not isinstance(checks,list) or len(checks)>16:raise AdmissionError('bounded behavior checks')
    if len({digest(x) for x in checks})!=len(checks):raise AdmissionError("duplicate behavior check")
    registry=catalog["parents"].get(plan["parent_id"],{}).get("registered",[])
    for check in checks:validate_check_spec(check,plan,registry,catalog["offline"])
