"""Candidate search and frozen-script replay; no generated code runs on host."""
import ast, json, math, tempfile, time, shutil
from pathlib import Path
from .credentials import non_api_env
from types import SimpleNamespace
from ..core import IntegrityError, AdmissionError, IsolationUnavailable, BudgetExhausted, digest, sha, save, read, atomic, event
from ..data import train_model,predict,write_predictions
from ..harness import validate, EVENTS
from .model_gateway import legacy_path
from .changes import qualification_runner
from .adapters.registry import get_spec
from .metrics import utility

OUTPUT_CONTRACT = (
    " Read train.csv for training. Read dev.csv and test.csv separately."
    " dev.csv -> dev_predictions.csv; test.csv -> submission.csv."
    " For each output preserve exactly the corresponding input IDs, row count and order."
    " The two input sets may coincide or differ. Never substitute training or out-of-fold"
    " predictions for either output. Internal validation is for selection and reporting only."
)


def grading_hint(path, expected, source):
    """Only called for inventoried, size-checked L1 search outputs."""
    import csv
    prefix = f"{path.name} must match {source}: expected {len(expected)} rows."
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            rows = csv.reader(stream, strict=True)
            if next(rows, [])[:1] != ["id"]:
                return prefix + " First column must be id."
            mismatch = False
            count = 0
            for count, row in enumerate(rows, 1):
                if count > len(expected) or not row or row[0] != str(expected[count-1]["id"]):
                    mismatch = True
            if count != len(expected):
                return prefix + f" Received {count}. Predict on {source} directly."
            if mismatch:
                return prefix + " IDs or row order differ."
    except (OSError, ValueError, csv.Error):
        return prefix + " Check UTF-8 CSV formatting."
    return prefix + " Check output columns and values against the task contract."


def candidate_diagnostic(log,status):
    """Bounded tail classification only; never persist candidate stdout/stderr."""
    import re
    allowed={"ModuleNotFoundError","ImportError","SyntaxError","IndentationError","NameError","TypeError","ValueError","KeyError","IndexError","AttributeError","FileNotFoundError","PermissionError","MemoryError","RuntimeError","ZeroDivisionError","AssertionError","OverflowError"}
    if status=="executed" or not log.is_file(): return None
    with log.open("rb") as stream:
        stream.seek(max(0,log.stat().st_size-8192))
        tail=stream.read(8192).decode("utf-8",errors="replace")
    names=[m.group(1) for m in re.finditer(r"(?m)^([A-Za-z][A-Za-z0-9_]*)(?::|$)",tail) if m.group(1) in allowed]
    return {"status":status,"exception_type":names[-1] if names else None,"raw_log_retained":False}

def fixture_code(n):
    return "# deterministic fixture candidate "+str(n)+"\nVARIANT = "+repr(n)+"\n"

class EarlyStopState:
    def __init__(self,patience=3,min_delta=.0001,failure_patience=3,higher_is_better=False,stagnation_enabled=True):
        self.higher=higher_is_better; self.patience=patience; self.delta=min_delta; self.failure_patience=failure_patience
        self.stagnation_enabled=stagnation_enabled; self.best_raw=None; self.anchor=None; self.stale_valid=0; self.consecutive_failures=0
    def update(self,value=None,infrastructure=False):
        if infrastructure: return
        if value is None:
            self.consecutive_failures+=1; return
        self.consecutive_failures=0
        if self.best_raw is None or (value>self.best_raw if self.higher else value<self.best_raw): self.best_raw=value
        if self.anchor is None or (value-self.anchor if self.higher else self.anchor-value)>=self.delta-1e-12 and value!=self.anchor:
            self.anchor=value; self.stale_valid=0
        else: self.stale_valid+=1
    def reasons(self):
        return (["dev_stagnation"] if self.stagnation_enabled and self.stale_valid>=self.patience else [])+(["candidate_failures"] if self.consecutive_failures>=self.failure_patience else [])

def next_action(strategy,history,higher_is_better=False):
    history=[r for r in history if r["status"]!="skipped_duplicate"]
    if strategy in ("oneshot","independent") or not history: return {"action":"draft","parent_attempt":None}
    if strategy=="tree":
        legacy_path()
        from tree_search import TreeSearchPolicy
        rows=[dict(attempt=r["attempt"],parent_attempt=r["parent_attempt"],status=r["status"],dev_score=r["dev_score"],debug_depth=r.get("debug_depth",0)) for r in history]
        return TreeSearchPolicy().select(rows,SimpleNamespace(metric_key="dev_score",settings={"metric":{"lower_is_better":not higher_is_better}}))
    last=history[-1]
    if not last["valid"]: return {"action":"repair","parent_attempt":last["attempt"]}
    valid=[x for x in history if x["valid"]]
    return {"action":"improve","parent_attempt":max(valid,key=lambda x:x["dev_score"] if higher_is_better else -x["dev_score"])["attempt"]}

class TaskRunner:
    def __init__(self,c): self.c=c
    def make_prompt(self,vid,decision,history,n,effects,check_delivery=True,*,strategy=None):
        root=self.c.vm.root/vid/"harness"; prev=next((x for x in history if x["attempt"]==decision["parent_attempt"]),None)
        rationale=read(root.parent/"rationale.json");memory=rationale["memory"]
        parent="" if not prev or not prev.get("code_ref") else (self.c.work/prev["code_ref"]).read_text(encoding="utf-8")
        if len(parent)>64000: parent=parent[:32000]+"\n[previous source clipped]\n"+parent[-32000:]
        ctx={"task":self.c.spec["task_id"],"parent":parent,"dev":"" if not prev else prev.get("dev_score"),
             "error":"" if not prev else prev.get("error_type"),"context":json.dumps({"memory":memory["entries"],"extension_effects":[]})}
        kind="debug" if decision["action"]=="repair" else "generate"
        text="\n".join((root/"prompts"/(x+".md")).read_text(encoding="utf-8-sig").format_map(ctx) for x in ("system",kind))
        text+="\nTRUSTED CONTRACT: return exactly one Python script. Use --data-dir and --output-dir. "+self.c.adapter.task_contract() + OUTPUT_CONTRACT + " No installs, networking, raw row logs or other paths. Seed "+str(self.c.spec["seed"])+"."
        if kind == "debug" and prev and prev.get("error_type") == "grading_failed":
            hint = (prev.get("diagnostic") or {}).get("output_hint")
            if hint:
                text += "\nOUTPUT CHECK: " + hint
        from .config import stage2
        if stage2(self.c.spec,"investigation"):
            from .experiment import CONTRACT
            text+=CONTRACT
        from .search_policy import section
        policy_feedback=section(decision)
        if policy_feedback:text+=policy_feedback
        if effects:
            from .behavior import diagnostic_section
            text+=diagnostic_section(effects)
        isolated = strategy=="independent" and self.c.spec["initial"]["strategy"]=="independent"
        if isolated and (prev or effects or policy_feedback or decision["action"]!="draft"):
            raise IntegrityError("independent feedback")
        if (n==1 or isolated) and decision["action"]=="draft":
            from .inheritance import seed_section,delivered
            ref=rationale["inheritance"]
            text+=seed_section(self.c,ref)
            if ref["mode"]!="fresh" and not delivered(text,ref):raise IntegrityError("seed render mismatch")
        if memory["selected_ids"]: text+=" Include Memory decisions comments for each supplied memory ID; adopted/rejected with reason."
        from .config import stage1
        if check_delivery and stage1(self.c.spec,"recording"):
            from .behavior import assert_task_safe
            # Check Meta-authored prompt/extension text for contextual score leaks.
            # Task-authored source and own Dev feedback may legitimately coincide.
            for x in ("system",kind):
                assert_task_safe(self.c,(root/"prompts"/(x+".md")).read_text(encoding="utf-8-sig"),"template")
            if parent:assert_task_safe(self.c,parent,"parent_source",numeric=False)
            if (n==1 or isolated) and decision["action"]=="draft" and rationale["inheritance"]["mode"]!="fresh":
                from .inheritance import code_bytes
                assert_task_safe(self.c,code_bytes(self.c,rationale["inheritance"]).decode(),"seed_source",numeric=False)
            if effects:assert_task_safe(self.c,diagnostic_section(effects),"hook_feedback")
            if policy_feedback:assert_task_safe(self.c,policy_feedback,"policy_feedback_render")
            assert_task_safe(self.c,memory["entries"],"memory",numeric=False)
            assert_task_safe(self.c,text,"rendered_prompt",numeric=False)
        payload={"prompt":text,"attempt_number":n,"version_id":vid}
        if isolated:payload["independent_draft"]=True
        return payload
    def hooks(self,vid,eid,stage,logical,view):
        root=self.c.vm.root/vid/"harness"; _,specs=validate(root)
        marker=self.c.work/"behavior"/eid/"events"/(stage+"-"+str(logical)+".json")
        if not marker.exists():save(marker,{"event":stage,"attempt":logical});self.c.persist()
        result=[]; tools={s["id"]:s for s in specs if s["kind"]=="tools"}
        receipts={tuple(x["key"]):x for x in self.c.vm.admission(vid).get("extensions",[])}
        for s in sorted((x for x in specs if x["kind"]=="hooks" and x["event"]==stage),key=lambda x:(x.get("priority",0),x["id"])):
            key=digest([self.c.state["campaign_id"],eid,stage,logical,s["id"],"9.4"])[:24]; path=self.c.work/"hook_effects"/(key+".json")
            evidence=self.c.work/"behavior"/eid/(key+".json")
            snapshot=self.c.work/"hook_views"/(key+".json")
            if snapshot.exists(): view=read(snapshot)
            else: save(snapshot,view); self.c.persist()
            if path.exists(): effect=read(path)
            else:
                runner=None if self.c.offline else qualification_runner(self.c)
                def invoke(spec,kind,payload,dest):
                    con=dict(spec["contract"],kind=kind,source_sha256=spec["sha256"])
                    from .observations import project
                    payload=project(payload,con["input"])
                    if self.c.offline:
                        from .changes import simulate_extension
                        from ..manual import check_value
                        check_value(payload,con["input"])
                        result=simulate_extension((root/spec["kind"]/spec["code"]).read_text(encoding="utf-8"),payload)
                        check_value(result,con["output"]); return result
                    from .requalification import ensure_receipt
                    receipt=ensure_receipt(self.c,vid,spec,receipts[(kind,spec["id"])],runner)
                    return runner.invoke(dest,(root/spec["kind"]/spec["code"]).read_bytes(),con,payload,receipt)
                import uuid
                folder=self.c.work/"hook_runs"/key/("attempt-"+uuid.uuid4().hex[:12]); folder.mkdir(parents=True,exist_ok=False)
                from .observations import project
                try: project(view,s["contract"]["input"])
                except AdmissionError:
                    save(evidence,{"id":key,"event":stage,"attempt":logical,"hook":s["id"],"status":"unavailable"}); self.c.persist(); continue
                effect=invoke(s,"hook",view,folder/"hook")
                if set(effect)-{"tool","payload","diagnostic","suggested_strategy","switch_strategy","skip_duplicate"}: raise AdmissionError("hook output capability exceeded")
                if "tool" in effect:
                    name=effect["tool"]
                    if name not in tools or name not in s.get("dependencies",[]): raise AdmissionError("undeclared tool")
                    from .observations import project
                    caller=project(view,s["contract"]["input"])
                    expected=project(caller,tools[name]["contract"]["input"])
                    if "payload" in effect and effect["payload"]!=expected:raise AdmissionError("tool payload exceeds caller observation")
                    effect={"tool":name,"result":invoke(tools[name],"tool",expected,folder/"tool")}
                from ..core import redact
                proof={"id":key,"hook_id":s["id"],"hook_sha256":s["sha256"],"source":self.c.source,"view_hash":digest(view),"contract_hash":digest(s["contract"]),"effect_hash":digest(redact(effect))}
                if "tool" in effect:proof.update(tool_id=effect["tool"],tool_sha256=tools[effect["tool"]]["sha256"])
                save(self.c.work/"hook_receipts"/(key+".json"),proof)
                save(path,effect); self.c.persist()
            from .behavior import effect_entry
            entry=effect_entry(key,stage,logical,s,effect)
            if evidence.exists() and read(evidence)!=entry:raise IntegrityError("hook evidence mismatch")
            save(evidence,entry); self.c.persist()
            result.append(entry)
            event(self.c.work,"tool",key,version=vid,evaluation=eid,status="applied",trigger=stage,effect=effect)
        return result

    def execute(self,eid,tier,role,code_ref,deadline,logical):
        # Persist committed execution mapping; partial executions are never reused.
        identity=digest([eid,tier,role,sha(self.c.work/code_ref),logical])
        ref=self.c.work/"execution_index"/(identity+".json")
        if ref.exists():
            r=read(ref)
            for name,h in r["files"].items():
                if sha(self.c.work/r["output_ref"]/name)!=h: raise IntegrityError("execution output changed")
            return r
        if min(deadline-self.c.clock(),self.c.budget.remaining_time())<=0: raise BudgetExhausted("execution deadline")
        import uuid
        xid="X"+uuid.uuid4().hex[:20]
        intent_ref=self.c.work/"execution_intents"/(identity+".json")
        execution_limit=self.c.spec["limits"]["L1"]["execution_seconds"] if tier=="L1" else self.c.spec["limits"]["L2"]["seconds"]
        previous=read(intent_ref) if intent_ref.exists() else None
        deadline=min(deadline,previous["deadline"] if previous else self.c.clock()+execution_limit)
        if deadline<=self.c.clock(): raise BudgetExhausted("logical execution deadline")
        save(intent_ref,{"deadline":deadline,"execution_id":xid,"retry_of":previous["execution_id"] if previous else None}); self.c.persist()
        directory=self.c.work/"executions"/xid; directory.mkdir(parents=True)
        start=time.monotonic()
        train,target=self.c.adapter.rows(tier,role)
        save(directory/"intent.json",{"execution_id":xid,"role":role,"code_sha256":sha(self.c.work/code_ref),"train_rows":len(train),"source":self.c.source})
        report=None
        files={}; policy_value=None; prediction_hash=None; diagnostic=None
        # Generated output lives only in a private temporary directory until validated.
        with tempfile.TemporaryDirectory(prefix="a11-execution-") as temp:
            temp=Path(temp); out=temp/"output"; out.mkdir()
            if self.c.offline:
                code=(self.c.work/code_ref).read_text(encoding="utf-8")
                n=int(code.splitlines()[1].split("=")[1])
                if code.strip()!=fixture_code(n).strip(): raise IntegrityError("unrecognized fixture script")
                if get_spec(self.c.spec["task_id"]).alias=="spooky":
                    model=train_model(train,"author",self.c.adapter.classes,"text_nb" if n in (3,4) else "centroid")
                    for name,rows in (("dev_predictions.csv",self.c.adapter.dev),("submission.csv",target)):
                        write_predictions(out/name,predict(model,rows),self.c.adapter.classes)
                else:
                    for name,rows in (("dev_predictions.csv",self.c.adapter.dev),("submission.csv",target)):
                        self.c.adapter.fixture_predictions(out/name,rows,n)
                status="executed"
            else:
                legacy_path()
                from .candidate_worker import execute
                inputs=temp/"input"; self.c.adapter.materialize(inputs,tier,role)
                log=temp/"candidate.log"
                timeout=min(deadline-self.c.clock(),self.c.budget.remaining_time(),self.c.spec["limits"]["L1"]["execution_seconds"] if tier=="L1" else self.c.spec["limits"]["L2"]["seconds"])
                if timeout<=0: raise BudgetExhausted("execution deadline")
                run_receipt=execute((self.c.work/code_ref).resolve(),inputs.resolve(),out.resolve(),log,timeout,2)
                status=run_receipt["status"]
                diagnostic=candidate_diagnostic(log,status)
            if status=="executed":
                checking = None
                try:
                    from ..core import inventory
                    from .config import stage2
                    if tier=="L1" and role=="search" and stage2(self.c.spec,"investigation"):
                        from .experiment import read_report
                        report=read_report(out)
                    inv=inventory(out)
                    if not {"dev_predictions.csv","submission.csv"}<=set(inv): raise IntegrityError("missing predictions")
                    if any(v["size"]>128*1024*1024 for v in inv.values()): raise IntegrityError("oversize output")
                    checking = ("dev_predictions.csv", self.c.adapter.dev, "dev.csv")
                    self.c.adapter.score_dev(out/"dev_predictions.csv")
                    checking = ("submission.csv", target, "test.csv")
                    self.c.adapter.validate_submission(out/"submission.csv",role)
                    checking = None
                    prediction_hash=sha(out/"submission.csv")
                    if role=="policy":
                        # Score in a separate trusted child. No raw policy predictions or labels persist.
                        import subprocess,sys
                        truth=temp/"truth.json"
                        save(truth,[{k:r[k] for k in ("id",*self.c.adapter.labels)} for r in target])
                        seconds=min(deadline-self.c.clock(),self.c.budget.remaining_time())
                        if seconds<=0: raise BudgetExhausted("policy deadline")
                        claim=self.c.work/"evaluations"/eid.split("-")[0]/eid/"policy_claim.json"
                        claim_data=read(claim); claim_data["scoring_started"]=True; save(claim,claim_data); self.c.persist()
                        proc=subprocess.run([sys.executable,"-m","a11v09.s2.score_worker",str(out/"submission.csv"),str(truth),json.dumps(self.c.adapter.classes),self.c.spec["task_id"]],capture_output=True,text=True,env=non_api_env(),timeout=seconds)
                        if proc.returncode: raise IntegrityError("policy worker failed")
                        policy_value=json.loads(proc.stdout)["score"]
                    else:
                        for name in ("dev_predictions.csv","submission.csv"):
                            atomic(directory/"output"/name,(out/name).read_bytes())
                            files[name]=sha(directory/"output"/name)
                except (ValueError,OSError):
                    status="grading_failed"
                    if tier == "L1" and role == "search":
                        hint = "Check presence and size of both required CSV files."
                        if checking:
                            name, expected, source = checking
                            hint = grading_hint(out/name, expected, source)
                        diagnostic = {"status": status, "output_hint": hint, "raw_log_retained": False}
        result={"execution_id":xid,"status":status,"role":role,"output_ref":(directory/"output").relative_to(self.c.work).as_posix(),
                "files":files,"train_rows":len(train),"elapsed_seconds":time.monotonic()-start,"code_sha256":sha(self.c.work/code_ref),
                "policy_score":policy_value,"prediction_hash":prediction_hash,"retrained":role!="search",
                "cpu_seconds":None if self.c.offline else run_receipt.get("cpu_seconds"),"gpu_seconds":0,"diagnostic":diagnostic}
        if report is not None: result["experiment"]=report
        save(directory/"receipt.json",result); save(ref,result); self.c.persist()
        event(self.c.work,"experiment",xid,evaluation=eid,status=status,role=role,source=self.c.source,train_rows=len(train))
        return result

    def run_l1(self,vid,eid,deadline,folder):
        policy,specs=validate(self.c.vm.root/vid/"harness")
        from .config import stage2
        custom=any(s['kind']=='policy' for s in specs)
        if custom and not stage2(self.c.spec,'programmable_policy'):raise IntegrityError('disabled policy in admitted version')
        terminal=None
        history=[]
        if custom and (folder/"policy_failure.json").exists():
            from .campaign import read_decision_artifact
            read_decision_artifact(folder/"policy_failure.json")
            history=[read(p) for p in sorted((folder/"attempts").glob("A*.json"))]
            return history,None,["policy_runtime_failure"]
        higher_is_better=get_spec(self.c.spec["task_id"]).higher_is_better
        stop=EarlyStopState(higher_is_better=higher_is_better,**self.c.spec["early_stop"])
        max_calls=self.c.spec["limits"]["L1"]["max_calls"]
        for i in range(1,max_calls+1):
            rec=folder/"attempts"/f"A{i:02d}.json"
            if rec.exists(): row=read(rec)
            else:
                if stop.reasons() or (not (folder/"plans"/f"A{i:02d}.json").exists() and deadline-self.c.clock()<=(1 if self.c.offline else 60)): break
                strategy=(policy.get("actions") or [policy["strategy"]])[min(i-1,len(policy.get("actions") or [policy["strategy"]])-1)]
                if strategy=="oneshot" and i>1: break
                action=next_action(strategy,history,higher_is_better)
                from .observations import build
                plan_path=folder/"plans"/f"A{i:02d}.json"
                if plan_path.exists():
                    plan=read(plan_path)
                    if plan["hash"]!=digest({k:v for k,v in plan.items() if k!="hash"}):raise IntegrityError("attempt plan changed")
                    strategy,action,view,effects=plan["strategy"],plan["action"],plan["view"],plan["effects"]
                    switch=plan.get("switch",[])
                else:
                    view_path=folder/"plans"/f"A{i:02d}-view.json"
                    if view_path.exists():view=read(view_path)
                    else:
                        view=build(self.c,history,i,strategy,action["action"],stop,deadline,parent_attempt=action["parent_attempt"],evaluation_id=eid)
                        save(view_path,view);self.c.persist()
                    from .interventions import strategy_decision
                    configured=strategy
                    runtime=None;requested=configured
                    if custom:
                        from .search_policy import Runtime,state,choose
                        runtime=Runtime(self.c,vid,folder,i,specs,deadline)
                        try:
                            s=runtime.freeze(lambda:state(self.c,history,view))
                            if s['remaining_calls']<=0 or s['remaining_seconds']<=0:break
                            requested=choose(self.c,s,configured,runtime.invoke)
                            action=next_action(requested,history,higher_is_better)
                            view.update(strategy=requested,action=action['action'])
                            parent_view=build(self.c,history,i,requested,action['action'],stop,deadline,parent_attempt=action['parent_attempt'],evaluation_id=eid)
                            view.update(parent_code_hash=parent_view['parent_code_hash'],parent_code_available=parent_view['parent_code_available'])
                        except AdmissionError as exc:
                            terminal='policy_runtime_failure';__import__('a11v09.s2.campaign',fromlist=['save_decision_artifact']).save_decision_artifact(folder/'policy_failure.json',{'attempt':i,'phase':'choose_strategy','reason':str(exc)[:240]});self.c.persist();break
                    # New hooks may request a switch; action-dependent legacy input still gets provisional selection.
                    before=self.hooks(vid,eid,"before_plan",i,view)
                    strategy,switch=strategy_decision(requested,before,requested=="independent" if custom else policy["strategy"]=="independent" or configured=="independent" and bool(policy.get("actions")))
                    action=next_action(strategy,history,higher_is_better)
                    if custom:
                        from .search_policy import combine
                        try:action=combine(self.c,s,strategy,action,runtime.invoke)
                        except AdmissionError as exc:
                            terminal='policy_runtime_failure';__import__('a11v09.s2.campaign',fromlist=['save_decision_artifact']).save_decision_artifact(folder/'policy_failure.json',{'attempt':i,'phase':'combine','reason':str(exc)[:240]});self.c.persist();break
                    parent_view=build(self.c,history,i,strategy,action["action"],stop,deadline,parent_attempt=action["parent_attempt"],evaluation_id=eid)
                    view.update(strategy=strategy,action=action["action"],parent_code_hash=parent_view["parent_code_hash"],parent_code_available=parent_view["parent_code_available"])
                    effects=[] if action['action']=='stop' else (history[-1].get("post_effects",[]) if history and strategy in ("greedy","tree") else [])+before+self.hooks(vid,eid,"before_generate",i,view)
                    if (custom and strategy in ("independent","oneshot")) or (strategy=="independent" and self.c.spec["initial"]["strategy"]=="independent"):effects=[]
                    for record in switch:record.update(action=action["action"],parent_attempt=action["parent_attempt"])
                    plan={"strategy":strategy,"action":action,"view":view,"effects":effects,"switch":switch,"configured_strategy":configured}
                    if custom:plan['control']={'configured':configured,'requested':requested,'effective':strategy,'records':runtime.records}
                    plan["hash"]=digest(plan)
                    save(plan_path,plan); self.c.persist()
                if action['action']=='stop':terminal='programmed_stop';break
                if custom and deadline<=self.c.clock() and not any(x["logical_key"]==eid+f"-A{i:02d}" and x["status"] in ("received","sending") for x in self.c.state["requests"].values()):break
                payload=self.make_prompt(vid,action,history,i,effects,strategy=strategy)
                if payload.get("independent_draft"):
                    for earlier in history:
                        for rid in earlier["request_ids"]:
                            if earlier["strategy"]!="independent":continue
                            expected=dict(payload,attempt_number=earlier["attempt"])
                            if digest(["task",self.c.spec["models"]["task"],"generate",expected])!=self.c.state["requests"][rid]["request_hash"]:
                                raise IntegrityError("independent input mismatch")
                from .config import stage1
                if stage1(self.c.spec,"recording"):
                    from .behavior import record_prompt
                    record_prompt(self.c,vid,eid,i,action,history,effects,payload,folder)
                try: response=self.c.gateway.call("task","generate",payload,eid+f"-A{i:02d}",eid,timeout=max(1,deadline-self.c.clock()))
                except BudgetExhausted: break
                legacy_path()
                from a11v08.group import parse_code
                run=None
                status,code=parse_code(response)
                row={"attempt":i,"attempt_id":f"A{i:02d}","parent_attempt":action["parent_attempt"],"strategy":strategy,"action":action["action"],"valid":False,"dev_score":None,"status":status,"request_ids":[response["request_id"]],"execution_ids":[],"error_type":status}
                from .behavior import diagnostic_check
                if custom:
                    from .search_policy import section
                    row['search_policy']={'control':plan['control'],'feedback_sha256':digest(section(action)),'feedback_delivered':bool(section(action) and section(action) in payload['prompt']),'actual_parent':action['parent_attempt']}
                row["diagnostic_behavior"]=diagnostic_check(self.c,effects,response["request_id"]);row["interventions"]=switch
                from .behavior import prompt_check
                row["prompt_behavior"]=prompt_check(self.c,vid,action,payload,response["request_id"])
                if history and strategy=="independent":
                    row["suppressed_diagnostic_ids"]=[e["id"] for e in history[-1].get("post_effects",[])]
                if i==1:
                    from .behavior import seed_check
                    ref=read(self.c.vm.root/vid/"rationale.json")["inheritance"]
                    row["seed_behavior"]=seed_check(self.c,ref,response["request_id"])
                prev=next((r for r in history if r["attempt"]==action["parent_attempt"]),None)
                row["debug_depth"]=(prev.get("debug_depth",0)+1) if prev and action["action"]=="repair" else 0
                if code is not None:
                    path=folder/"attempts"/f"A{i:02d}.py"; atomic(path,code.encode()); code_ref=path.relative_to(self.c.work).as_posix()
                    row.update(code_ref=code_ref,code_sha256=sha(path))
                    run=None
                    row["post_effects"]=self.hooks(vid,eid,"before_execute",i,build(self.c,history,i,strategy,action["action"],stop,deadline,row,evaluation_id=eid))
                    selected=read(self.c.vm.root/vid/"rationale.json")["memory"]["selected_ids"]
                    row["memory_decisions"]=[]
                    for memory_id in selected:
                        line=next((x.strip() for x in code.splitlines() if x.strip().startswith("# "+memory_id+":")),None)
                        row["memory_decisions"].append({"id":memory_id,"declared":line,"code_evidence":"unverified"})
                    from .interventions import duplicate_decision
                    skip_path=folder/"plans"/f"A{i:02d}-duplicate.json"
                    if skip_path.exists():
                        skip=read(skip_path)
                        if skip!=duplicate_decision(self.c,eid,row,history,row["post_effects"]):raise IntegrityError("duplicate decision changed")

                    else:
                        skip=duplicate_decision(self.c,eid,row,history,row["post_effects"])
                        if skip is not None:save(skip_path,skip);self.c.persist()
                    if skip:row["interventions"].append(skip)
                    if skip and skip.get("verdict")=="verified":
                        row.update(status="skipped_duplicate",error_type=None,matched_attempt=skip["matched_attempt"])
                    else:
                        try: run=self.execute(eid,"L1","search",code_ref,deadline,i)
                        except BudgetExhausted:
                            if not stage1(self.c.spec,"recording"):raise
                            run=None;row.update(status="execution_deadline",error_type="execution_deadline")
                        if run is not None:
                            row["post_effects"]+=self.hooks(vid,eid,"after_execute",i,build(self.c,history,i,strategy,action["action"],stop,deadline,row,run,evaluation_id=eid))
                            row.update(execution_ids=[run["execution_id"]],status=run["status"],error_type=run["status"])
                            if run.get("diagnostic"): row["diagnostic"]=run["diagnostic"]
                            if run["status"]=="executed":
                                row.update(valid=True,status="valid",error_type=None,dev_score=self.c.adapter.score_dev(self.c.work/run["output_ref"]/"dev_predictions.csv"))
                else: row["post_effects"]=[]; run=None
                row["post_effects"]+=self.hooks(vid,eid,"after_evaluate",i,build(self.c,history,i,strategy,action["action"],stop,deadline,row,run,evaluation_id=eid))
                if stage1(self.c.spec,"recording"):
                    from .behavior import enrich_attempt
                    enrich_attempt(self.c,eid,row,run,folder)
                    if run and "experiment" in run:
                        row["experiment"]=run["experiment"]
                save(rec,row); self.c.persist()
            history.append(row)
            if row["status"]=="skipped_duplicate":stop.stale_valid+=1
            else:stop.update(row["dev_score"])
            if stop.reasons() or policy["strategy"]=="oneshot" or custom and row["strategy"]=="oneshot": break
        from .observations import build
        if terminal!="policy_runtime_failure":self.hooks(vid,eid,"on_finish",0,build(self.c,history,len(history)+1,policy["strategy"],"finish",stop,deadline,evaluation_id=eid))
        from .config import stage1
        reasons=[terminal] if terminal else stop.reasons() or ["call_or_time_limit"]
        if stage1(self.c.spec,"recording"):
            save(folder/"search_end.json",{"stop_reasons":reasons,"attempts":len(history)})
            self.c.persist()
        valid=[r for r in history if r["valid"]]
        return history,max(valid,key=lambda x:x["dev_score"] if higher_is_better else -x["dev_score"]) if valid and terminal!="policy_runtime_failure" else None,reasons
