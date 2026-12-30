"""Single entrypoint for preflight, smoke, formal, status, and recovery."""
import argparse,os,sys,uuid,json,getpass,shutil
from pathlib import Path
from a11v09.core import save,read,digest,sha,IntegrityError,RestoreConflict,lock
from a11v09.s2.config import ROOT,load_spec,engine_hash,resolve_run_spec,is_v095,is_offline,derive_requirements,validate,resolve_assets
from a11v09.s2.adapters.registry import get_spec
from a11v09.s2.campaign import CampaignController
from a11v09.s2.persistence import scan,restore_latest
from a11v09.s2.smoke_receipts import verify_smoke
from tools.preflight import check_host,check_task,check_reference
from tools.export_result import export_result,verify_result,ensure_export_available
PACK=ROOT.parent

def release_hash():return sha(PACK/'RELEASE_MANIFEST.json') if (PACK/'RELEASE_MANIFEST.json').exists() else engine_hash()
def paths_for(task,qualification):
    data=PACK/'data'/task.alias
    if not (data/'inputs.manifest.json').is_file():raise RestoreConflict('task data blocked/missing: '+task.alias+'; see README.md')
    return {'week1':str(data),'public':str(data/'agent_task'),'qualification':str(qualification),'bank':(os.environ.get('A11_MEMORY_BANK') or str(ROOT/'configs/s2/empty_memory.json'))}
def gate(c):
    if c.spec['preset']!='smoke':raise RestoreConflict('only dedicated smoke can issue a gate')
    audit=verify_smoke(c)
    if audit['status']!='passed' or c.spec['preset']!='smoke':raise RestoreConflict('smoke not qualified')
    chain=scan(c.paths['backup']);r={'schema':'9.4-smoke-2','status':'passed','engine_hash':engine_hash(),'release_hash':release_hash(),'model_contract':digest(c.spec['models']),'campaign_id':c.state['campaign_id'],'seal_hash':read(c.work/'sealed/selection.json')['seal_hash'],'backup_sha256':chain['sha256'],'audit':audit,'observed_provider_identity':c.state.get('provider_identity',{})}
    if 'net03_transition' in c.state:r['net03_transition']=c.state['net03_transition']
    r['receipt_hash']=digest(r);return r
def verify_gate(path,spec):
    if not path:raise RestoreConflict('formal blocked: provide verified PC01 smoke receipt with --smoke-receipt')
    r=read(path);h=r.pop('receipt_hash',None)
    if h!=digest(r) or r['schema']!='9.4-smoke-2' or r['status']!='passed' or r['audit']['status']!='passed' or r['model_contract']!=digest(spec['models']):raise RestoreConflict('smoke gate mismatch')
    observed=r.get("observed_provider_identity",{})
    if any(observed.get(role,{}).get("returned_model")!=cfg["model"] for role,cfg in spec["models"].items()):raise RestoreConflict("smoke role model identity missing/mismatch")
    confirm_release(r,spec,h)
    return r

def confirm_release(r,spec,receipt_id):
    current=release_hash()
    eng=engine_hash()
    if r['release_hash']==current and r['engine_hash']==eng:return
    if is_v095(spec):raise RestoreConflict('9.5 requires new smoke on the exact release and engine')
    raise RestoreConflict('new smoke required on this public release')

def authorize_models(spec,allow_api,interactive=None):
    interactive=sys.stdin.isatty() if interactive is None else interactive
    models=spec["models"];limits=spec["limits"]["calls"]
    message=f'Authorize {limits["meta"]} Meta ({models["meta"]["model"]}, high, OpenRouter) + {limits["task"]} Task ({models["task"]["model"]}, DeepSeek official), total {limits["total"]}, {spec["limits"]["campaign_seconds"]/3600:g} hours, this run only? Type YES: '
    from a11v09.s2.config import bucket_limits
    if bucket_limits(spec):message="Four non-transferable buckets: "+str(bucket_limits(spec))+". "+message
    if not allow_api and (not interactive or input(message)!="YES"):raise RestoreConflict("API not authorized")
    for role,cfg in models.items():
        name=cfg["credential_env"]
        if not os.environ.get(name):
            if not interactive:raise RestoreConflict("missing "+name)
            value=getpass.getpass(f'{role} {name} (hidden; not saved): ')
            if not value:raise RestoreConflict("empty role credential")
            os.environ[name]=value

def task_dir(p,task,mode,runid):return Path(p).absolute()/task.task_id/mode/runid

def main():
    p=argparse.ArgumentParser();p.add_argument('command',choices=['check','launch','status','backup','export']);p.add_argument('--task',required=True);p.add_argument('--mode',choices=['pilot','formal','smoke','offline']);p.add_argument('--smoke-only',action='store_true');p.add_argument('--smoke-receipt',type=Path);p.add_argument('--backup-dir',type=Path);p.add_argument('--resume-from',type=Path);p.add_argument('--work',type=Path);p.add_argument('--allow-api',action='store_true');p.add_argument('--accept-local-backup',action='store_true');p.add_argument('--mount',type=Path);p.add_argument('--out',type=Path)
    p.add_argument('--config',type=Path);p.add_argument('--max-children',type=int);p.add_argument('--max-candidates',type=int);p.add_argument('--dry-run',action='store_true')
    p.add_argument("--initial-strategy",choices=("greedy","independent"))
    a=p.parse_args();task=get_spec(a.task)
    if a.smoke_only and a.mode not in (None,"smoke"):raise RestoreConflict("conflicting smoke mode")
    explicit_mode="smoke" if a.smoke_only else a.mode
    overrides={k:v for k,v in {"initial_strategy":a.initial_strategy,"max_children":a.max_children,"max_candidates":a.max_candidates}.items() if v is not None}
    mode=explicit_mode or ('smoke' if task.alias=='spooky' and a.command=='launch' and not a.smoke_receipt else 'formal')
    old=None;prior_state=None
    if a.resume_from:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            old=scan(a.resume_from,Path(tmp));spec=validate(read(Path(tmp)/"work/protocol.json"))
            prior_state=read(Path(tmp)/"work/campaign/checkpoint.json")["state"]
        if prior_state["identity"]["engine_hash"]!=engine_hash() and not ("planfix01_transition" in prior_state or "net03_transition" in prior_state):
            raise RestoreConflict("checkpoint engine differs; use the original release")
        if spec["task_id"]!=task.task_id or explicit_mode and explicit_mode!=spec["preset"]:raise RestoreConflict("resume task/mode mismatch")
        if a.config:
            candidate=resolve_run_spec(task.task_id,spec["preset"],a.config,overrides) if is_v095(spec) else load_spec(a.config)
            if candidate!=spec:raise RestoreConflict("resume config mismatch")
        for key,expected in (("initial_strategy",spec["initial"]["strategy"]),("max_children",spec["evolution"]["max_l1_children"]),("max_candidates",spec["limits"]["L1"]["max_calls"])):
            if key in overrides and overrides[key]!=expected:raise RestoreConflict("resume override conflict")
        mode=spec["preset"]
    elif a.config or explicit_mode in ("pilot","formal") or overrides:
        if a.config and read(a.config).get("schema_version")=="9.3":
            spec=load_spec(a.config)
            if spec["task_id"]!=task.task_id or explicit_mode and explicit_mode!=spec["preset"] or overrides:raise RestoreConflict("legacy config conflict")
        else:spec=resolve_run_spec(task.task_id,explicit_mode,a.config,overrides)
        mode=spec["preset"]
    else:
        spec=load_spec(ROOT/'configs/s2'/f'{task.alias}.{mode}.json')
    offline=is_offline(spec)
    if a.dry_run:
        if a.command not in ("check","launch"):raise RestoreConflict("dry-run requires check or launch")
        if offline:
            from a11v09.s2.adapters.registry import build_adapter
            split={"split_hash":build_adapter(spec,{}).verify(),"source":"offline_fixture"}
        else:
            manifest=PACK/"data"/task.alias/"inputs.manifest.json"
            card=manifest.parent/"split_card.json"
            split={"manifest":str(manifest),"manifest_sha256":sha(manifest) if manifest.is_file() else None,"split_hash":digest(read(card)) if card.is_file() else None,"status":"available" if manifest.is_file() else "missing"}
        from a11v09.s2.config import bucket_limits
        print(json.dumps({"dry_run":True,"task":task.task_id,"mode":mode,"source":"offline_fixture" if offline else "real",
            "effective_config":spec,"config_sha256":digest(spec),"engine_hash":engine_hash(),"release_hash":release_hash(),
            "requirements":derive_requirements(spec),"split":split,"request_buckets":bucket_limits(spec),
            "paths":{k:str(v.resolve()) if v else None for k,v in {"config":a.config,"work":a.work,"backup":a.backup_dir,"resume":a.resume_from,"results":a.out}.items()},
            "real_api_requests":0,"real_training_runs":0},ensure_ascii=False,indent=2));return
    if mode=='smoke' and task.alias!='spooky':raise RestoreConflict('Spooky-only smoke')
    if a.command in ('status','backup','export'):
        if not a.work:raise RestoreConflict('specify exact --work directory; candidates: '+', '.join(str(x.parent) for x in (PACK/'outputs'/task.alias).rglob('protocol.json')))
        c=CampaignController(a.work)
        if c.spec['task_id']!=task.task_id or explicit_mode and c.spec["preset"]!=explicit_mode:raise RestoreConflict('task/mode mismatch')
        if a.command=='backup':print(c.persist(full=True));return
        if a.command=='export':print(export_result(c,a.out or PACK/'results'));return
        print(json.dumps(c.status(),ensure_ascii=False,indent=2));return
    qual=PACK/'qualification'/('Q'+uuid.uuid4().hex[:12])/'qualification/receipt.json';paths={} if offline else paths_for(task,qual)
    if not offline:
        result=check_task(task.task_id,paths); print(json.dumps(result),flush=True); print(check_host(qual),flush=True); print(check_reference(task.task_id,paths),flush=True)
    if a.command=='check':return
    if not offline and mode in ('pilot','formal'):verify_gate(a.smoke_receipt,spec)
    if a.backup_dir is None:
        if not sys.stdin.isatty():raise RestoreConflict('explicit --backup-dir required')
        a.backup_dir=Path(input('Backup parent (external recommended; Downloads is lost if HOME resets): ').strip())
    base=a.backup_dir.resolve();
    if base.is_relative_to(PACK) or PACK.is_relative_to(base):raise RestoreConflict("backup must be separate from release tree")
    print('Backup parent:',base,flush=True)
    if not a.mount and not a.accept_local_backup:
        if not sys.stdin.isatty() or input('Local backup may be lost on reset. Type LOCAL to accept: ')!='LOCAL':raise RestoreConflict('explicit local backup acceptance required')
    print(json.dumps({'effective_config':spec,'config_sha256':digest(spec),'engine_hash':engine_hash(),'requirements':derive_requirements(spec),'resume_from':str(a.resume_from) if a.resume_from else None},indent=2),flush=True)
    if not offline:
        authorize_models(spec,a.allow_api)
    rid=old['run_id'] if old else 'C'+uuid.uuid4().hex[:16]
    stage='S'+uuid.uuid4().hex[:12]
    work=(a.work or PACK/'outputs'/task.alias/mode/(rid+'-resume-'+stage if old else rid)).resolve()
    dest=task_dir(base,task,mode,rid)
    out=(a.out or PACK/'results'/task.alias/mode/rid/stage).resolve()
    if work.exists():raise RestoreConflict('work destination already exists; use a fresh --work')
    ensure_export_available(out,task.task_id,mode,rid)
    if out.is_relative_to(work) or work.is_relative_to(out) or out.is_relative_to(dest) or dest.is_relative_to(out):raise RestoreConflict('result, work, backup must be separate')
    if dest.exists():raise RestoreConflict('new backup destination must not exist; use distinct backup parent for resume')
    if a.mount:
        from a11v09.backup_media import enroll,mount_identity
        mount=a.mount.resolve(strict=True);mount_identity(mount)
        if not dest.is_relative_to(mount):raise RestoreConflict('backup path outside enrolled mount')
        enrollment=PACK/'enrollments'/(uuid.uuid4().hex+'.json');enroll(mount,enrollment);paths['backup_enrollment']=str(enrollment)
    dest.mkdir(parents=True,exist_ok=False);paths['backup']=str(dest)
    # No credentials in path file or work directory.
    if old:
        head=old
        if mode=="formal" and a.smoke_receipt:paths["planfix_gate"]=str(a.smoke_receipt.resolve())
        if "planfix01_transition" in prior_state:
            from a11v09.s2.planfix_transition import claim_resume
            claim_resume(a.resume_from,head,work,dest)
        c=restore_latest(a.resume_from,work,paths)
        if c.spec!=spec:raise RestoreConflict('resume protocol or mode mismatch')
    else:
        settings=PACK/'launch_settings'/(rid+'.json');save(settings,paths)
        c=CampaignController.init(work,spec,settings,campaign_id=rid)
    print('WORK:',c.work,'BACKUP:',dest,flush=True);print(json.dumps(c.status(),ensure_ascii=False,indent=2),flush=True)
    result=c.run();print(json.dumps(result,ensure_ascii=False,indent=2))
    gate_error=None
    if mode=='smoke' and result['status']=='sealed':
        try:
            receipt=gate(c);p=PACK/'results'/task.alias/mode/rid/stage/f'{rid}_SMOKE_GATE.json';save(p,receipt);print('SMOKE GATE:',p,flush=True)
        except (ValueError,OSError,KeyError,RuntimeError) as exc:
            gate_error=str(exc);print('SMOKE GATE BLOCKED:',gate_error,flush=True)
    result_zip=export_result(c,out);manifest=verify_result(result_zip)
    print('RESULT:',result_zip,'STATUS:',manifest['status'],'MISSING:',manifest['missing_requirements'],flush=True)
    if gate_error or manifest['status']!='COMPLETE' or result['status']!='sealed':raise SystemExit(3)
if __name__=='__main__':
    try:main()
    except (ValueError,OSError,KeyError,RuntimeError) as e:print('BLOCKED:',str(e),file=sys.stderr);raise SystemExit(2)

