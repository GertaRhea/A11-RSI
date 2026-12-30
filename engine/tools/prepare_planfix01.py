"""Read-only preflight by default. Never calls a model or executes historical code."""
import argparse,json,tempfile,time,zipfile,os,copy
from pathlib import Path
from types import SimpleNamespace
from a11v09.core import CheckpointStore,read,save,sha,digest,lock,rel,RestoreConflict
from a11v09.archive import nonoverlap
from a11v09.s2 import planfix_transition as t
from a11v09.s2.config import ROOT,freeze_spec,check_resume_identity,validate
from a11v09.s2.persistence import scan,sync_boundary
from a11v09.s2.adapters.registry import build_adapter
from a11v09.s2.context import legal_memory_view,ContextBuilder
from a11v09.s2.changes import S2VersionManager
from a11v09.s2.evaluation import EvaluationService
from a11v09.s2.budget import BudgetLedger
from a11v09.s2.campaign_clock import CampaignClock
from a11v09.s2.campaign import CampaignController
from tools.export_result import verify_result
from tools.launch import paths_for,release_hash
from a11v09.s2.adapters.registry import get_spec

def anchored_result(path):
    t.require(sha(path)==t.RESULT_SHA,"old result ZIP hash mismatch")
    m=verify_result(path)
    t.require(m["status"]=="PARTIAL" and m["release_hash"]==t.OLD_RELEASE,"old release/result mismatch")
    with zipfile.ZipFile(path) as z:
        cp=json.loads(z.read("work/campaign/checkpoint.json"))
        spec=json.loads(z.read("work/protocol.json"))
    t.source_scope(cp["state"],spec)
    t.require(cp["seq"]==t.SOURCE_SEQ and cp["sha256"]==t.SOURCE_STATE==digest(cp["state"]),"old checkpoint anchor")
    protected={k[5:]:v["sha256"] for k,v in m["files"].items() if k.startswith(("work/requests/","work/decisions/D0001/","work/versions/V000/","work/evaluations/V000/","work/behavior/V000-","work/executions/","work/execution_index/","work/execution_intents/"))}
    t.require(digest(protected)==t.PROTECTED_HASH,"historical inventory anchor")
    return cp,spec,protected

def time_check(now):
    t.require(now<t.DEADLINE,"expired: original deadline passed")
    t.require(t.DEADLINE-now>13560,"insufficient original time for L1 and two L2; no launch")

def check_source(source,source_work,old_result,stage,now):
    time_check(now)
    cp,spec,protected=anchored_result(old_result)
    head=scan(source,stage);work=stage/"work"
    t.require(head["run_id"]==t.RUN and head["checkpoint_seq"]==t.SOURCE_SEQ,"source chain advanced or wrong campaign")
    t.require(CheckpointStore(work/"campaign/checkpoint.json").restore()==cp,"chain checkpoint differs from anchored result")
    t.require(CheckpointStore(source_work/"campaign/checkpoint.json").restore()==cp,"live old work advanced or differs; stop old process")
    t.require(read(work/"campaign/request_ledger.json")==cp["state"]["requests"],"ledger mismatch")
    t.require(not (work/"decisions/D0001/plan.json").exists() and not (work/"decisions/D0002").exists() and not (work/"sealed").exists() and [p.name for p in (work/"versions").iterdir() if p.is_dir()]==["V000"],"unexpected plan/version/seal")
    for name,h in protected.items():
        p=work/rel(name); q=source_work/rel(name)
        t.require(p.is_file() and sha(p)==h and q.is_file() and sha(q)==h,"source evidence differs: "+name)
    t.require(set(p.name for p in (work/"requests").glob("*.json"))=={k+suffix for k in t.RECEIPTS for suffix in (".json","-payload.json")},"unexpected request files")
    t.require(set(p.name for p in (source_work/"requests").glob("*.json"))=={k+suffix for k in t.RECEIPTS for suffix in (".json","-payload.json")},"live work has extra request files")
    return head,cp,spec,protected,work

def offline_view(work,cp,spec,paths,now):
    # Only read/validate historical artifacts; no ModelGateway or transport exists.
    c=SimpleNamespace(work=work,state=copy.deepcopy(cp["state"]),spec=validate(spec),paths=paths,offline=False,source="real",seq=cp["seq"])
    c.evals=c.state["evaluations"];c.clock=CampaignClock(c.state["last_clock"],lambda:now)
    c.adapter=build_adapter(spec,paths)
    c.memory=legal_memory_view(paths["bank"],spec["memory"]["mode"],spec["task_id"])
    identity=freeze_spec(spec,{"split":c.adapter.verify(),"memory":c.memory["bank_hash"]})
    check_resume_identity(c.state["identity"],dict(identity,engine_hash=t.OLD))
    c.vm=S2VersionManager(c);c.budget=BudgetLedger(c);c.service=EvaluationService(c)
    for r in c.evals.values():c.service.verify_receipt(r)
    from a11v09.s2.inheritance import eligible_sources
    refs,_=eligible_sources(c,["V000"]);t.require(len(refs)==1,"V000 source qualification")
    c.eligible=lambda vid:vid=="V000" and c.vm.admission(vid)["status"]=="passed" and c.service.verify_receipt(c.evals["V000-L1"])["status"]=="done"
    c.context=ContextBuilder(c)
    return c,identity

def prepare(source,source_work,old_result,dest,new_backup,execute=False,now=None):
    now=time.time() if now is None else now
    source,source_work,old_result,dest,new_backup=map(lambda p:Path(p).resolve(),(source,source_work,old_result,dest,new_backup))
    time_check(now)
    for left,right in ((source,dest),(source,new_backup),(source_work,dest),(source_work,new_backup),(dest,new_backup),(ROOT.parent,dest),(ROOT.parent,new_backup)):nonoverlap(left,right)
    manifest=read(ROOT.parent/"RELEASE_MANIFEST.json")
    t.require(manifest.get("release")=="V09.4_RC02_PlanFix01" and manifest.get("baseline_engine_hash")==t.OLD,"wrong target release")
    # Fixed registry next to the source chain; the source chain and original work are never written.
    marker=source.parent/(".planfix01-"+t.RUN+".json")
    guard=source.parent/(".planfix01-"+t.RUN+".lock")
    def inspect_and_prepare():
        with tempfile.TemporaryDirectory(prefix="planfix01-",dir=dest.parent if dest.parent.exists() else None) as tmp:
            stage=Path(tmp);head,cp,spec,protected,work=check_source(source,source_work,old_result,stage,now)
            paths=paths_for(get_spec(spec["task_id"]),stage/"unused-qualification")
            c,identity=offline_view(work,cp,spec,paths,now)
            t.verify_target_release(identity)
            report={"status":"preflight_passed","run":t.RUN,"source_head":head["sha256"],"source_seq":cp["seq"],"deadline":t.DEADLINE,"remaining_seconds":t.DEADLINE-now,"budget":c.budget.snapshot(),"next_request":"R00008 D0002-analysis (Meta)","gate":"not authorized; new gate required","api_requests":0}
            if not execute:return report
            t.require(not marker.exists(),"migration already started; inspect registry, no duplicate branch")
            t.require(not dest.exists() and not new_backup.exists(),"fresh destinations required")
            t.require(dest.parent.exists() and new_backup.parent.exists(),"create destination parent first")
            # Check source immediately before reserving migration key; a crash after this
            # reservation fails closed rather than publishing a second paid branch.
            t.require(scan(source)==head and CheckpointStore(source_work/"campaign/checkpoint.json").restore()==cp,"source changed during preflight")
            save(marker,{"status":"reserved","source_head":head["sha256"],"dest":str(dest),"backup":str(new_backup),"target":identity["engine_hash"]})
            old=read(work/"decisions/D0001/context.json")
            t.require(sha(work/"decisions/D0001/context.json")==t.CONTEXT_HASH,"context anchor")
            state=c.context.build(old["trigger_ids"],old["allowed_actions"])
            state["decision_id"]="D0002";state["state_hash"]=digest({k:v for k,v in state.items() if k!="state_hash"})
            save(work/"decisions/D0002/context.json",state)
            transition={"run":t.RUN,"from_engine":t.OLD,"from_release":t.OLD_RELEASE,"to_engine":identity["engine_hash"],"to_release":release_hash(),"old_result":t.RESULT_SHA,"source_head":head["sha256"],"source_seq":cp["seq"],"source_state":t.SOURCE_STATE,"deadline":t.DEADLINE,"supersedes":{"D0002":"D0001"},"protected":protected,"new_context_hash":digest(state),"budget_at_import":report["budget"],"reason":"format-only correction exhausted"}
            save(work/"planfix01_transition.json",transition)
            c.state.update(planfix01_transition=digest(transition),pending_decision="D0002",decision_counter=2,status="paused",stop_reason="PlanFix01 prepared; new gate required")
            save(work/"paths.json",dict(paths,backup=str(new_backup)))
            CheckpointStore(work/"campaign/checkpoint.json").commit(cp["seq"],c.state)
            c2=CampaignController(work)
            for row in c2.evals.values():c2.service.verify_receipt(row)
            # Stage backup under the target backup parent. Verify the complete chain before publish.
            with tempfile.TemporaryDirectory(prefix="planfix01-chain-",dir=new_backup.parent) as btmp:
                bstage=Path(btmp)/"chain";bstage.mkdir()
                c2.paths["backup"]=str(bstage);sync_boundary(c2,full=True);scan(bstage)
                t.require(scan(source)==head and CheckpointStore(source_work/"campaign/checkpoint.json").restore()==cp,"source advanced before publish")
                time_check(time.time())
                os.rename(bstage,new_backup);os.rename(work,dest)
            save(marker,{"status":"prepared","source_head":head["sha256"],"dest":str(dest),"backup":str(new_backup),"target":identity["engine_hash"]})
            report.update(status="prepared",dest=str(dest),backup=str(new_backup),registry=str(marker))
            return report
    if not execute:return inspect_and_prepare()
    with lock(guard):return inspect_and_prepare()

def main():
    import subprocess,sys
    p=argparse.ArgumentParser()
    for opt in ("source-chain","source-work","old-result","dest","new-backup"):p.add_argument("--"+opt,type=Path,required=True)
    p.add_argument("--report",type=Path);p.add_argument("--prepare",action="store_true")
    a=p.parse_args()
    try:
        subprocess.run([sys.executable,str(ROOT.parent/"verify_release.py")],check=True)
        result=prepare(a.source_chain,a.source_work,a.old_result,a.dest,a.new_backup,a.prepare)
    except (ValueError,OSError,KeyError,TypeError,zipfile.BadZipFile,subprocess.CalledProcessError) as exc:
        result={"status":"blocked","reason":str(exc),"api_requests":0}
    print(json.dumps(result,ensure_ascii=False,indent=2))
    if a.report:
        t.require(not a.report.exists(),"report destination already exists")
        for source in (a.source_chain,a.source_work,ROOT.parent):
            t.require(not a.report.resolve().is_relative_to(source.resolve()),"report must be outside source/release")
        save(a.report,result)
    return 2 if result["status"]=="blocked" else 0
if __name__=="__main__":raise SystemExit(main())

