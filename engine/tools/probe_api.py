"""Single local API probe budget; no default network access."""
import argparse,os,ast,json,tempfile,time
from pathlib import Path
from a11v09.core import read,save,lock,digest,BudgetExhausted,RestoreConflict
from a11v09.s2.model_gateway import OfficialTransport,normalize_usage
from a11v09.s2.config import ROOT,BASE
from a11v09.s2.campaign import CampaignController
from a11v09.s2.meta import MetaAgent
LEDGER=ROOT.parent/'V093_LOCAL_PROBE_LEDGER.json'
def reserve_probe_call(path,limit=5):
    rows=read(path) if path.exists() else []
    if any(r.get("status")!="received" for r in rows):raise RestoreConflict("unresolved probe; review ledger before any further call")
    if len(rows)>=min(5,limit):raise BudgetExhausted('global probe limit')
    row={'number':len(rows)+1,'status':'sending','time':time.time()};rows.append(row);save(path,rows);return rows,row
class ProbeTransport:
    real=True
    def __init__(self,upstream,path=LEDGER,limit=5):self.upstream=upstream;self.path=path;self.limit=limit;self.calls=0
    def __call__(self,role,model,payload,timeout):
        if not self.path.parent.is_dir():raise RestoreConflict('missing probe ledger root')
        with lock(self.path.with_suffix('.lock')):
            rows,row=reserve_probe_call(self.path,self.limit);row.update(role=role,requested_model=model,payload_hash=digest(payload));save(self.path,rows)
            self.calls+=1;started=time.monotonic()
            try:
                result=self.upstream(role,model,payload,timeout)
                row.update(status='received' if result.get('returned_model')==model else 'blocked_identity',returned_model=result.get('returned_model'),profile=BASE['models'][role]['profile'],route_provider=result.get('route_provider'),finish_reason=result.get('finish_reason'),usage=normalize_usage(result.get('usage'),BASE['models'][role]['profile']),elapsed_seconds=time.monotonic()-started)
                return result
            except Exception as e:row.update(status='unknown_or_failed',error=getattr(e,'category',type(e).__name__));raise
            finally:save(self.path,rows)
def run_probe(work,allow_api,max_calls,ledger=None):
    work=Path(work);work.mkdir(parents=True,exist_ok=False); report={'source':'real_probe','status':'BLOCKED','actual_requests':0,'checks':{}}
    if not allow_api or ledger is None or any(not os.environ.get(cfg["credential_env"]) for cfg in BASE["models"].values()):
        report['reason']='explicit API authorization, shared persistent --ledger and both role credentials required';save(work/'probe_report.json',report);return report
    ledger=Path(ledger).resolve()
    if not ledger.is_file():
        report['reason']='shared probe ledger must already exist; preserve earlier probe records';save(work/'probe_report.json',report);return report
    transport=ProbeTransport(OfficialTransport(BASE['models']),path=ledger,limit=max_calls)
    try:
        c=CampaignController.init(work/'fixture',ROOT/'configs/s2/spooky.offline.json');c.root(); c.gateway.transport=transport
        state=c.context.build([],['create_child']);state.update(decision_id='DPROBE',eligible_parents=['V000'],allowed_artifacts=['V000'],legal_memory=[],legal_memory_ids=[],task_summary='Synthetic short text task; only prompts/generate.md may change.');state['state_hash']=digest({k:v for k,v in state.items() if k!='state_hash'})
        plan=c.meta.analyze_and_plan(state);report['checks']['analysis']='PASS'
        if plan['target_files']!=['prompts/generate.md']:raise ValueError('probe only permits prompt file')
        parent=c.vm.get('V000');change=c.meta.implement(plan,parent);c.changes.validate_scope(plan,change,parent);report['checks']['implementation_scope']='PASS'
        if len(change['writes'])!=1 or change['writes'][0]['path']!='prompts/generate.md' or change['deletes'] or change['extension_cases'] or change['policy_update'] is not None:raise ValueError('probe scope')
        save(work/'validated_change.json',change)
        response=c.gateway.call('task','generate',{'prompt':'Return one Python script accepting --data-dir and --output-dir, writing dev_predictions.csv and submission.csv for a synthetic binary task; no execution.'},'PROBE-TASK','PROBE-L1')
        from a11v09.s2.model_gateway import legacy_path
        legacy_path();from a11v08.group import parse_code
        status,code=parse_code(response)
        if code is None:raise ValueError('unparseable probe code')
        ast.parse(code);report['checks']['task_static_parse']='PASS';report['status']='PASS'
    except Exception as e:report.update(status='PARTIAL',reason=type(e).__name__+': '+str(e))
    report['actual_requests']=transport.calls;save(work/'probe_report.json',report);return report
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--work',type=Path,required=True);p.add_argument('--allow-api',action='store_true');p.add_argument('--ledger',type=Path);p.add_argument('--max-calls',type=int,choices=range(1,6),default=5);a=p.parse_args();print(json.dumps(run_probe(a.work,a.allow_api,a.max_calls,a.ledger),indent=2))
