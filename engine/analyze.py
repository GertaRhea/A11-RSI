"""Independent analysis; never executes result code or deserializes weights."""
import argparse,csv,json,tempfile,importlib.metadata
from pathlib import Path
from a11v09.core import read,save,sha,digest,IntegrityError
from a11v09.s2.adapters.registry import SPECS,get_spec
from a11v09.s2.metrics import gain
from a11v09.s2.evaluation import rank_l2
from tools.export_result import verify_result
from a11v09.s2.report import campaign_usage,USAGE_FIELDS
from tools.grade_sealed import verify_seal,resolve_submissions,grade_one

def write_csv(path,rows,fields):
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');w.writeheader();w.writerows(rows)
def analyze(inputs,out,data_dir=None,official=False):
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    seen={}; competitions=[]; evolution=[];versions=[];usage=[];modules=[];other=[];usage_snapshots={}
    for p in sorted(Path(inputs).glob('*.zip')):
        with tempfile.TemporaryDirectory() as d:
            m=verify_result(p,d);rid=m['run_id'];h=sha(p)
            root=Path(d)/'work';cp=read(root/'campaign/checkpoint.json');state=cp['state']
            if digest(state)!=cp['sha256'] or state['campaign_id']!=rid or state['identity']!=m['identity']:raise IntegrityError('checkpoint identity')
            previous=usage_snapshots.get(rid)
            if previous and (previous[1]!=state['identity'] or previous[0]==cp['seq'] and previous[2]!=cp['sha256']):raise IntegrityError('conflicting usage snapshot')
            if not previous or cp['seq']>previous[0]:
                usage_snapshots[rid]=(cp['seq'],state['identity'],cp['sha256'],[dict(u,task=m['task_id'],run_id=rid,source=m['source'],mode=m['mode'],status=m['status']) for u in campaign_usage(root,list(state['requests'].values()))])
            if m['status']!='COMPLETE':
                other.append({'task':m['task_id'],'run_id':rid,'source':m['source'],'mode':m['mode'],'status':m['status']});continue
            if rid in seen:
                if seen[rid]!=h:raise IntegrityError('conflicting run identity')
                continue
            seen[rid]=h;root=Path(d)/'work'; cp=read(root/'campaign/checkpoint.json');state=cp['state']
            if digest(state)!=cp['sha256'] or state['campaign_id']!=rid or state['identity']!=m['identity']:raise IntegrityError('checkpoint identity')
            if m['source']!='real' or m['mode']!='formal':other.append({'task':m['task_id'],'run_id':rid,'source':m['source'],'mode':m['mode'],'status':m['status']});continue
            t=get_spec(m['task_id']);rows=list(state['evaluations'].values()); winner=rank_l2(rows); roles=m['roles']; expected=winner['version_id'] if winner else None
            if roles and roles['winner']!=expected:raise IntegrityError('winner mismatch')
            grades={};grade_error=None
            if official and roles and expected:
                try:
                    seal=verify_seal(root/'sealed/selection.json');files=resolve_submissions(root/'sealed/selection.json',seal)
                    ver=importlib.metadata.version('mlebench'); data=Path(data_dir).resolve(); trusted=data/t.task_id/'prepared'
                    if not trusted.is_dir():raise IntegrityError('trusted prepared competition data missing')
                    identity=digest([ver,t.task_id,{p.relative_to(trusted).as_posix():sha(p) for p in sorted(trusted.rglob('*')) if p.is_file()}]);cache=out/'official_cache';cache.mkdir(exist_ok=True)
                    for vid,file in files.items():
                        key=digest([identity,sha(file)]);dest=cache/(key+'.json')
                        report=read(dest) if dest.exists() else grade_one(t.task_id,file,data)
                        if not all(type(report.get(k)) is bool for k in ('valid_submission','any_medal','above_median')):raise IntegrityError('invalid grader receipt')
                        if not dest.exists():save(dest,report)
                        grades[vid]=report
                except Exception as e:grade_error=type(e).__name__+': '+str(e)
            g=grades.get(expected,{})
            competitions.append(dict(task=t.task_id,run_id=rid,status=m['status'],sealed=bool(roles),winner=expected,metric=t.metric,score=g.get('score'),graded=bool(g),valid_submission=g.get('valid_submission'),any_medal=g.get('any_medal'),above_median=g.get('above_median'),grade_error=grade_error or ('NOT_GRADED' if not g else '')))
            base=grades.get('V000',{});delta=gain(g['score'],base['score'],t.task_id) if g.get('valid_submission') and base.get('valid_submission') and g.get('score') is not None and base.get('score') is not None else None
            slots=state['slots'];valid=sum(state['evaluations'].get(x+'-L1',{}).get('status')=='done' for x in slots)
            evolution.append(dict(task=t.task_id,run_id=rid,**roles,hidden_gain=delta,entered_l1=len(slots),valid_l1=valid,evolution_success_rate=valid/len(slots) if slots else None,**{r+'_hidden':grades.get(v,{}).get('score') for r,v in roles.items()}))
            for v in sorted((root/'versions').glob('V*/version.json')):
                rec=read(v);vid=rec['version_id'];parent=rec['parent_id'];changes=read(v.parent/'changes.json');cats=sorted({x['module'] for x in changes});adm=read(v.parent/'admission.json')['status'];a=state['evaluations'].get(vid+'-L1',{});b=state['evaluations'].get(vid+'-L2',{})
                versions.append(dict(task=t.task_id,run_id=rid,version_id=vid,parent_id=parent,modules='+'.join(cats),admission=adm,L1=a.get('policy_score'),L2=b.get('policy_score'),slot=vid in slots))
                if parent:
                    for tier in ('L1','L2'):
                        child=state['evaluations'].get(vid+'-'+tier,{});pa=state['evaluations'].get(parent+'-'+tier,{})
                        dlt=gain(child['policy_score'],pa['policy_score'],t.task_id) if child.get('status')==pa.get('status')=='done' and child['common_hash']==pa['common_hash'] else None
                        modules.append(dict(task=t.task_id,run_id=rid,version_id=vid,module_combination='+'.join(cats),tier=tier,admission=adm,gain=dlt,outcome='missing' if dlt is None else 'up' if dlt>1e-8 else 'down' if dlt<-1e-8 else 'tie'))
    usage=[u for snapshot in usage_snapshots.values() for u in snapshot[3]]
    write_csv(out/'competition_results.csv',competitions,['task','run_id','status','sealed','winner','metric','score','graded','valid_submission','any_medal','above_median','grade_error'])
    write_csv(out/'evolution_summary.csv',evolution,['task','run_id','baseline','winner','best_child','last_child','baseline_hidden','winner_hidden','best_child_hidden','last_child_hidden','hidden_gain','entered_l1','valid_l1','evolution_success_rate'])
    write_csv(out/'version_history.csv',versions,['task','run_id','version_id','parent_id','modules','admission','L1','L2','slot'])
    write_csv(out/'module_analysis.csv',modules,['task','run_id','version_id','module_combination','tier','admission','gain','outcome'])
    write_csv(out/'resource_usage.csv',usage,['task','run_id','source','mode','status',*USAGE_FIELDS])
    write_csv(out/'nonformal.csv',other,['task','run_id','mode','source','status'])
    if len({r['task'] for r in competitions})!=len(competitions):raise IntegrityError('multiple formal runs for same task; select first intended repeat explicitly')
    n=sum(r['graded'] for r in competitions);lines=['# A11 V09.3 experiment summary',f'Planned: 5; started: {len(competitions)}; sealed: {sum(r["sealed"] for r in competitions)}; graded: {n}.']
    for k in ('valid_submission','any_medal','above_median'):
        count=sum(r[k] is True for r in competitions);lines.append(f'{k}: {count}/5; graded-only {str(count)+"/"+str(n) if n else "NA"}.')
    for t in SPECS:
        if t.task_id not in {r['task'] for r in competitions}:lines.append('Missing: '+t.task_id)
    vals=[r['hidden_gain'] for r in evolution if r['hidden_gain'] is not None];lines.append(f'Hidden improvement / tie / decline: {sum(x>1e-8 for x in vals)} / {sum(abs(x)<=1e-8 for x in vals)} / {sum(x<-1e-8 for x in vals)}; comparable: {len(vals)}. No causal or significance claim.')
    (out/'experiment_summary.md').write_text('\n\n'.join(lines)+'\n',encoding='utf-8');return competitions
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--input',required=True,type=Path);p.add_argument('--out',type=Path,default=Path('analysis_output'));p.add_argument('--data-dir',type=Path);p.add_argument('--official',action='store_true');a=p.parse_args()
    if a.official and not a.data_dir:p.error('--official requires trusted --data-dir')
    analyze(a.input,a.out,a.data_dir,a.official)
