"""Sealed result carrier; separate from resumable backup chain."""
import argparse,zipfile,hashlib,tempfile,os,json,platform,sys
from pathlib import Path
from a11v09.core import digest,sha,save,read,rel,IntegrityError,atomic
from a11v09.s2.report import work_files,export_campaign
from a11v09.s2.evaluation import rank_l2,selection_roles
from a11v09.s2.config import is_v095,derive_requirements,completion_missing,validate

def lock_roles(c):
    seal=read(c.work/'sealed/selection.json'); raw=dict(seal); h=raw.pop('seal_hash')
    if digest(raw)!=h:raise IntegrityError('seal checksum')
    for v in c.evals.values():c.service.verify_receipt(v)
    winner,child=selection_roles(list(c.evals.values()),c.spec)
    if is_v095(c.spec):c.service.seal_selection()
    if seal.get('winner_id')!=(winner['version_id'] if winner else None) or seal.get('best_child_id')!=(child['version_id'] if child else None):raise IntegrityError('selection mismatch')
    return {'baseline':'V000','winner':seal['winner_id'],'best_child':seal['best_child_id'],'last_child':c.state['slots'][-1] if c.state['slots'] else None}

def result_path(dest,task_id,mode,run_id):
    return Path(dest)/f'{task_id}_{mode}_{run_id}_results.zip'

def ensure_export_available(dest,task_id,mode,run_id):
    p=result_path(dest,task_id,mode,run_id)
    if p.exists() or p.with_suffix(".zip.sha256").exists(): raise IntegrityError("result already exists; use separate export directory")
    return p

def export_result(c,dest):
    dest=Path(dest);p=ensure_export_available(dest,c.spec["task_id"],c.spec["preset"],c.state["campaign_id"]);dest.mkdir(parents=True,exist_ok=True)
    if c.state['status']=='sealed':roles=lock_roles(c);export_campaign(c)
    else:roles={};export_campaign(c)
    files=work_files(c); files.pop('work/paths.json',None)
    # Keep publicly auditable evidence; no engine, dataset or private grader inputs.
    roles_hash=digest(roles); meta={'schema':'9.3-result-1','run_id':c.state['campaign_id'],'campaign_id':c.state['campaign_id'],'task_id':c.spec['task_id'],'mode':c.spec['preset'],'source':c.source,'status':'COMPLETE' if c.state['status']=='sealed' and len(c.state['slots'])==c.spec['evolution']['max_l1_children'] and c.valid_children()>=2 and c.evals.get('V000-L2',{}).get('status')=='done' else 'PARTIAL','stop_reason':c.state['stop_reason'],'identity':c.state['identity'],'release_hash':sha(Path(__file__).resolve().parents[2]/'RELEASE_MANIFEST.json') if (Path(__file__).resolve().parents[2]/'RELEASE_MANIFEST.json').exists() else None,'platform':{'system':platform.system(),'machine':platform.machine(),'python':sys.version},'split_hash':c.adapter.verify(),'bank_hash':c.memory['bank_hash'],'seed':c.spec['seed'],'repeat':c.spec['repeat'],'roles':roles,'roles_hash':roles_hash,'budget':c.budget.snapshot(),'start_seconds':c.state['deadline']-c.spec['limits']['campaign_seconds'],'end_seconds':c.state['last_clock'],'resumable':False,'files':{k:{'size':len(b),'sha256':hashlib.sha256(b).hexdigest()} for k,b in files.items()}}
    seal=read(c.work/"sealed/selection.json") if (c.work/"sealed/selection.json").exists() else {}
    missing=completion_missing(c.spec,c.state,seal)
    from a11v09.s2.reflection import load_summary
    for ref in c.state.get("reflections",{}).values():load_summary(c,ref)
    if is_v095(c.spec):
        meta.update(schema="9.5-result-1",requirements=derive_requirements(c.spec),selection_tier=derive_requirements(c.spec)["selection_tier"])
    meta["harness_protocol"]="9.4"
    meta["behavior_protocol"]="9.4-rc02"
    meta.update(status="PARTIAL" if missing else "COMPLETE",missing_requirements=missing)
    name=p.name
    fd,tmp=tempfile.mkstemp(dir=dest,suffix='.tmp');os.close(fd)
    try:
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
            for k,b in files.items():z.writestr(k,b)
            z.writestr('manifest.json',json.dumps(meta,sort_keys=True,ensure_ascii=False))
        verify_result(tmp)
        if p.exists():raise IntegrityError('result already exists; use separate export directory')
        os.replace(tmp,p);atomic(p.with_suffix('.zip.sha256'),(sha(p)+'  '+p.name+'\n').encode());return p
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def verify_result(p,extract=None):
    with zipfile.ZipFile(p) as z:
        m=json.loads(z.read('manifest.json')); names=z.namelist()
        if m['schema'] not in ('9.3-result-1','9.5-result-1') or digest(m['roles'])!=m['roles_hash'] or len(names)!=len(m['files'])+1 or set(names)!=set(m['files'])|{'manifest.json'}:raise IntegrityError('result manifest')
        for k,v in m['files'].items():
            rel(k)
            if not k.startswith('work/') or (z.getinfo(k).external_attr>>16)&0o170000==0o120000:raise IntegrityError('result member path')
            b=z.read(k)
            if len(b)!=v['size'] or hashlib.sha256(b).hexdigest()!=v['sha256']:raise IntegrityError('result member checksum')
            if extract is not None:atomic(Path(extract)/k,b)
        cp=json.loads(z.read("work/campaign/checkpoint.json")); protocol=json.loads(z.read("work/protocol.json"))
        state=cp["state"]
        if protocol.get("harness_protocol")=="9.4":
            if m.get("harness_protocol")!="9.4":raise IntegrityError("missing harness protocol")
            for name in ("behavior_checks.csv","inheritance.csv","interventions.csv"):
                if "work/reports/"+name not in m["files"]:raise IntegrityError("missing behavior export")
            for row in state["evaluations"].values():
                if row["tier"]!="L1":continue
                ref="work/"+row.get("behavior_summary_ref","")
                if ref not in m["files"] or m["files"][ref]["sha256"]!=row.get("behavior_summary_sha256"):raise IntegrityError("missing behavior summary")
                if protocol.get("behavior_protocol")=="9.4-rc02" or m.get("behavior_protocol")=="9.4-rc02":
                    if m.get("behavior_protocol")!="9.4-rc02" or protocol.get("behavior_protocol")!="9.4-rc02":raise IntegrityError("RC02 protocol mismatch")
                    summary=json.loads(z.read(ref))
                    if not {"fact_counts","planned_counts","checks"}<=summary.keys() or any(not {"row_type","check_id"}<=x.keys() for x in summary["checks"]):raise IntegrityError("missing RC02 behavior facts")
        if is_v095(protocol):
            validate(protocol)
            req=derive_requirements(protocol)
            if m["schema"]!="9.5-result-1" or m.get("requirements")!=req or m.get("selection_tier")!=req["selection_tier"] or m["mode"]!=protocol["preset"]:raise IntegrityError("9.5 result protocol mismatch")
            if m["identity"]!=state["identity"] or m["source"]!=("offline_fixture" if protocol["execution"]=="offline_fixture" else "real"):raise IntegrityError("result identity mismatch")
            for row in state["evaluations"].values():
                path="work/evaluations/"+row["version_id"]+"/"+row["evaluation_id"]+"/evaluation.json"
                if path not in m["files"] or json.loads(z.read(path))!=row:raise IntegrityError("evaluation receipt missing or altered")
                if row["status"]=="done":
                    for key in ("policy_receipt","frozen"):
                        ref="work/"+row.get(key+"_ref","")
                        if ref not in m["files"] or m["files"][ref]["sha256"]!=row.get(key+"_sha256"):raise IntegrityError("missing "+key+" receipt")
                    policy=json.loads(z.read("work/"+row["policy_receipt_ref"]))
                    frozen=json.loads(z.read("work/"+row["frozen_ref"]))
                    if policy["identity"]!=digest([state["identity"],row["version_id"],row["tier"],frozen["code_sha256"]]) or policy["policy_score"]!=row["policy_score"]:raise IntegrityError("policy receipt identity")
                    if row["common_hash"]!=digest([state["identity"],row["tier"]]):raise IntegrityError("incomparable receipt")
                    for ref,expected in [(frozen["code_ref"],frozen["code_sha256"])]+([(row["submission_ref"],row["submission_sha256"])] if row.get("submission_ref") else []):
                        if m["files"].get("work/"+ref,{}).get("sha256")!=expected:raise IntegrityError("missing frozen artifact")
            if "work/reports/run_summary.json" not in m["files"]:raise IntegrityError("missing mode report")
        elif m["schema"]!="9.3-result-1":raise IntegrityError("legacy result protocol mismatch")
        seal=json.loads(z.read("work/sealed/selection.json")) if "work/sealed/selection.json" in m["files"] else {}
        missing=completion_missing(protocol,state,seal)
        for subject,ref in state.get("reflections",{}).items():
            member="work/"+ref["ref"]
            if member not in m["files"] or m["files"][member]["sha256"]!=ref["sha256"]:raise IntegrityError("reflection result hash")
            record=json.loads(z.read(member))
            if record["subject_id"]!=subject or record["status"]!=ref["status"]:raise IntegrityError("reflection result identity")
        if m.get("missing_requirements")!=missing or m["status"]!=("PARTIAL" if missing else "COMPLETE"): raise IntegrityError("result completion mismatch")
        if is_v095(protocol) and state["status"]=="sealed":
            if not m["roles"] or seal.get("selection_tier")!=req["selection_tier"] or seal.get("allow_postseal_hidden")!=req["allow_postseal_hidden"]:raise IntegrityError("missing mode seal")
            winner,child=selection_roles(list(state["evaluations"].values()),protocol)
            if seal.get("winner_id")!=(winner["version_id"] if winner else None) or seal.get("best_child_id")!=(child["version_id"] if child else None):raise IntegrityError("selection mismatch")
            expected=[{"evaluation_id":row["evaluation_id"],"status":row["status"],"receipt_sha256":m["files"]["work/evaluations/"+row["version_id"]+"/"+row["evaluation_id"]+"/evaluation.json"]["sha256"],"policy_receipt_sha256":row.get("policy_receipt_sha256")} for row in state["evaluations"].values() if row["tier"]==req["selection_tier"]]
            if sorted(seal.get("selection_evaluations",[]),key=lambda x:x["evaluation_id"])!=sorted(expected,key=lambda x:x["evaluation_id"]):raise IntegrityError("selection receipt mismatch")
        if m['roles']:
            seal=json.loads(z.read('work/sealed/selection.json'));h=seal.pop('seal_hash')
            if digest(seal)!=h or seal['campaign_id']!=m['campaign_id'] or seal['task_id']!=m['task_id'] or seal['source']!=m['source']:raise IntegrityError('seal identity')
            for r in seal['submissions']:
                path='work/sealed/'+r['path'];rel(path)
                if m['files'][path]['sha256']!=r['sha256']:raise IntegrityError('submission checksum')
            for role in ('baseline','winner','best_child','last_child'):
                if m['roles'][role]!=seal.get(role+'_id'):raise IntegrityError('role mismatch')
        return m
if __name__=='__main__':
    from a11v09.s2.campaign import CampaignController
    p=argparse.ArgumentParser();p.add_argument('--work',type=Path);p.add_argument('--out',type=Path);p.add_argument('--verify',type=Path);a=p.parse_args()
    print(verify_result(a.verify) if a.verify else export_result(CampaignController(a.work),a.out))
