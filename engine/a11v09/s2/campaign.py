"""Serial campaign controller. Each action is checkpointed before side effects."""
import time, uuid, tempfile, shutil
from pathlib import Path
from ..core import CheckpointStore, IntegrityError, AdmissionError, IsolationUnavailable, BudgetExhausted, RestoreConflict, lock, save, read, digest, sha, event
from .config import ROOT, load_spec, resolve_assets, freeze_spec, check_resume_identity, validate, is_offline, is_v095, derive_requirements, reflection_enabled
from .adapters.registry import build_adapter, get_spec
from .context import DEFAULT_BANK,legal_memory_view,freeze_selected_memory,ContextBuilder
from .budget import BudgetLedger
from .campaign_clock import CampaignClock,ClockFault
from .model_gateway import ModelGateway,DeterministicTransport,OfficialTransport,legacy_path
from .changes import S2VersionManager,ChangeApplier,qualification_runner
from .evaluation import EvaluationService
from .meta import MetaAgent, validate_plan
from .contracts import RepairableChangeError

def trusted_json(path):
    try: return read(path)
    except (OSError,ValueError,TypeError) as exc: raise IntegrityError("unreadable trusted decision artifact") from exc

def read_decision_artifact(path):
    data=trusted_json(path)
    marker=trusted_json(path.with_suffix(".hash.json"))
    if marker!={"sha256":digest(data)}: raise IntegrityError("decision artifact checksum mismatch")
    return data

def save_decision_artifact(path,data):
    # Marker first. If interrupted before content, replay the cached response and
    # compare before writing. Never reinterpret a damaged saved change as model error.
    marker=path.with_suffix(".hash.json");expected={"sha256":digest(data)}
    if marker.exists() and trusted_json(marker)!=expected: raise IntegrityError("decision artifact replay mismatch")
    save(marker,expected);save(path,data)

class CampaignController:
    def __init__(self,work,paths=None,transport=None,clock=time.time):
        self.work=Path(work).resolve()
        self.spec=validate(read(self.work/"protocol.json"))
        self.offline=is_offline(self.spec); self.requirements=derive_requirements(self.spec); self.source="offline_fixture" if self.offline else "real"
        self.paths=paths if paths is not None else read(self.work/"paths.json")
        self.store=CheckpointStore(self.work/"campaign/checkpoint.json")
        saved=self.store.restore(); self.seq=saved["seq"]; self.state=saved["state"]
        self.clock=CampaignClock(self.state["last_clock"],clock)
        self.adapter=build_adapter(self.spec,self.paths)
        self.memory=legal_memory_view(self.paths.get("bank",DEFAULT_BANK),self.spec["memory"]["mode"],self.spec["task_id"],self.spec.get("stage1",{}).get("recording",False))
        identity=freeze_spec(self.spec,{"split":self.adapter.verify(),"memory":self.memory["bank_hash"]})
        if "planfix01_transition" in self.state:
            from .planfix_transition import verify_transition
            verify_transition(self,identity)
        elif "net03_transition" in self.state:
            from .clock_transition import verify_transition
            verify_transition(self,identity)
        else:
            check_resume_identity(self.state["identity"],identity)
        self.evals=self.state["evaluations"]
        self.budget=BudgetLedger(self); self.vm=S2VersionManager(self)
        self.gateway=ModelGateway(self,transport or (DeterministicTransport() if self.offline else OfficialTransport(self.spec["models"])))
        if self.gateway.transport.real==self.offline: raise IntegrityError("transport/preset mismatch")
        self.service=EvaluationService(self); self.meta=MetaAgent(self); self.context=ContextBuilder(self); self.changes=ChangeApplier(self)

    @classmethod
    def init(cls,work,config,paths=None,clock=time.time,campaign_id=None):
        spec=validate(config) if isinstance(config,dict) else load_spec(config); work=Path(work).resolve()
        paths=dict(paths) if isinstance(paths,dict) else resolve_assets(paths)
        if work.exists() and any(work.iterdir()): raise RestoreConflict("use a fresh work root")
        adapter=build_adapter(spec,paths); memory=legal_memory_view(paths.get("bank",DEFAULT_BANK),spec["memory"]["mode"],spec["task_id"],spec.get("stage1",{}).get("recording",False))
        identity=freeze_spec(spec,{"split":adapter.verify(),"memory":memory["bank_hash"]})
        work.mkdir(parents=True,exist_ok=True)
        save(work/"protocol.json",spec); save(work/"paths.json",paths)
        save(work/"assets.json",{"split_hash":adapter.verify(),"bank_hash":memory["bank_hash"],"identity":identity})
        save(work/("splits/"+get_spec(spec["task_id"]).alias+".json"),adapter.card)
        now=clock()
        state={"campaign_id":campaign_id or "C"+uuid.uuid4().hex[:16],"identity":identity,"status":"ready","deadline":now+spec["limits"]["campaign_seconds"],"last_clock":now,
               "requests":{},"slots":[],"evaluations":{},"consumed":[],"pending_decision":None,"stop_reason":None,"decision_counter":0}
        CheckpointStore(work/"campaign/checkpoint.json").commit(0,state)
        c=cls(work,clock=clock)
        c.persist(full=True)
        return c

    def commit(self):
        now=self.clock()
        self.state["last_clock"]=now
        self._write_checkpoint()

    def _write_checkpoint(self):
        lag=self.clock.max_gap
        if lag>=0.001:
            self.state["clock_max_lag_seconds"]=max(self.state.get("clock_max_lag_seconds",0),lag)
        self.seq=self.store.commit(self.seq,self.state)["seq"]
        save(self.work/"campaign/request_ledger.json",self.state["requests"])
        self.persist()

    def persist(self,full=False):
        if "backup" in self.paths:
            from .persistence import sync_boundary
            return sync_boundary(self,full)

    def preflight(self):
        result={"status":"ready","source":self.source,"engine_hash":self.state["identity"]["engine_hash"],"split_hash":self.adapter.verify(),"requests":0}
        if not self.offline:
            import os
            try:
                runner=qualification_runner(self)
                from .changes import FIXTURE_GOOD_TOOL
                import hashlib
                contract={"kind":"tool","input":{"type":"object","properties":{"columns":{"type":"integer"}}},"output":{"type":"object","properties":{"columns":{"type":"integer"}}},"source_sha256":hashlib.sha256(FIXTURE_GOOD_TOOL.encode()).hexdigest()}
                cases=[{"input":{"columns":n},"expected":{"columns":n}} for n in (2,0,3)]
                with tempfile.TemporaryDirectory(prefix="a11-extension-preflight-") as temp:
                    folder=Path(temp)
                    receipt=runner.admit(folder/"admission",FIXTURE_GOOD_TOOL.encode(),contract,cases)
                    if runner.invoke(folder/"invocation",FIXTURE_GOOD_TOOL.encode(),contract,{"columns":3},receipt)!={"columns":3}: raise IsolationUnavailable("tool preflight result mismatch")
                from .task_qualification import qualify_task
                result["task_isolation"]=qualify_task()
                from .requalification import requalify_versions
                requalify_versions(self,runner)
                if any(not os.environ.get(m["credential_env"]) for m in self.spec["models"].values()): raise IsolationUnavailable("missing role API credential")
            except (ValueError,RuntimeError,KeyError,OSError) as exc: result.update(status="blocked",reason=str(exc))
        return result

    def eligible(self,vid):
        if vid not in self.vm.list() or self.vm.admission(vid)["status"]!="passed": return False
        r=self.evals.get(vid+"-L1")
        if not r or r["status"]!="done": return False
        self.service.verify_receipt(r); return True

    def status(self):
        return {"campaign_id":self.state["campaign_id"],"status":self.state["status"],"stop_reason":self.state["stop_reason"],"source":self.source,
                "budget":self.budget.snapshot(),"versions":self.vm.list(),"evaluations":list(self.evals.values()),
                "valid_l2_children":self.valid_children(),"requirements":self.requirements,"pending_decision":self.state["pending_decision"],
                "last_backup":self.state.get("last_backup"),"last_backup_error":self.state.get("last_backup_error"),
                "real_requests":0 if self.offline else sum(r["status"]!="released" for r in self.state["requests"].values()),"real_submissions":0}

    def valid_children(self):
        return sum(r["tier"]=="L2" and r["version_id"]!="V000" and r["status"]=="done" for r in self.evals.values())

    def root(self):
        if self.vm.list(): return
        with tempfile.TemporaryDirectory(dir=self.work) as tmp:
            root=Path(tmp)/"harness"; shutil.copytree(ROOT/"templates/s2/v000",root)
            for name in ("tools","hooks"): (root/name).mkdir(exist_ok=True)
            # Normalize JSON / prompts from packaged templates.
            initial=self.spec["initial"]["strategy"]
            save(root/"policy/strategy.json",{"strategy":initial})
            self.changes.publish(root,{"goal":"initial "+initial,"parent_id":None},freeze_selected_memory(self.memory,[],"V000 no Task memory",root=True))

    def next_required_job(self):
        for vid in self.vm.list():
            if self.vm.admission(vid)["status"]=="passed" and vid+"-L1" not in self.evals: return vid,"L1"
        if self.requirements["enable_l2"] and self.eligible("V000") and "V000-L2" not in self.evals: return "V000","L2"
        return None

    def decisions(self,actions,triggers):
        pending=self.state["pending_decision"]
        if pending is None:
            self.state["decision_counter"]+=1
            did=f'D{self.state["decision_counter"]:04d}'
            state=self.context.build(triggers,actions); state["decision_id"]=did
            state["state_hash"]=digest({k:v for k,v in state.items() if k!="state_hash"})
            folder=self.work/"decisions"/did; save(folder/"context.json",state)
            self.state["pending_decision"]=did; self.commit()
        else:
            did=pending; folder=self.work/"decisions"/did; state=trusted_json(folder/"context.json")
            if not isinstance(state,dict) or state.get("decision_id")!=did or state.get("state_hash")!=digest({k:v for k,v in state.items() if k!="state_hash"}): raise IntegrityError("decision context mismatch")
        if not self.requirements["enable_l2"] and ("promote" in state["allowed_actions"] or state.get("promotable")):raise IntegrityError("Pilot decision context cannot promote")
        if (folder/"plan.json").exists():
            plan=read_decision_artifact(folder/"plan.json")
            try: validate_plan(plan,state)
            except (ValueError,KeyError,TypeError) as exc: raise IntegrityError("saved plan invalid") from exc
        else:
            try:plan=self.meta.analyze_and_plan(state)
            except AdmissionError:
                failure_path=folder/"plan-failure.json"
                if not failure_path.exists():raise
                failure=read_decision_artifact(failure_path)
                if failure.get("state_hash")!=state["state_hash"]:raise IntegrityError("failed plan identity changed")
                self.state.update(status="blocked",stop_reason=failure["reason"],pending_decision=None,terminal_plan_failure={"decision_id":did,"sha256":digest(failure)})
                self.commit()
                return "failed"
            save_decision_artifact(folder/"plan.json",plan)
        if not self.requirements["enable_l2"] and plan["action"]=="promote":raise IntegrityError("Pilot cannot promote")
        if plan["action"]=="create_child":
            from .inheritance import resolve_source,code_bytes
            ref=resolve_source(plan["inheritance_mode"],plan["parent_id"],state["seed_sources"],state["higher_is_better"])
            if ref["mode"]!="fresh":code_bytes(self,ref)
            seed_path=folder/"inheritance.json"
            if seed_path.exists():
                if read_decision_artifact(seed_path)!=ref:raise IntegrityError("frozen source changed")
            else:save_decision_artifact(seed_path,ref);self.persist()
            parent=self.vm.get(plan["parent_id"])
            prior=None; original_cases=None
            for count in range(3):
                change_path=folder/f"change-{count}.json"
                result_path=folder/f"result-{count}.json"
                if result_path.exists():
                    result=trusted_json(result_path)
                    if not isinstance(result,dict) or result.get("status") not in ("passed","rejected","blocked") or result.get("receipt_hash")!=digest({k:v for k,v in result.items() if k!="receipt_hash"}): raise IntegrityError("decision result receipt mismatch")
                else:
                    try:
                        if change_path.exists(): change=read_decision_artifact(change_path)
                        else:
                            change=self.meta.implement(plan,parent,None if count==0 else {"count":count,"error":prior,"cases":original_cases}); save_decision_artifact(change_path,change)
                        if not isinstance(change,dict): raise RepairableChangeError("change must be an object")
                        if count==0: original_cases=change.get("extension_cases")
                        elif original_cases is not None and change.get("extension_cases")!=original_cases: raise RepairableChangeError("repair changes test cases")
                        v=self.changes.stage(plan,change,repair_of=prior.get("version_id") if prior and prior.get("status")=="rejected" else None)
                        adm=self.vm.admission(v["version_id"])
                        result={"version_id":v["version_id"],"status":adm["status"],"error":adm.get("error")}
                    except RepairableChangeError as exc:
                        result={"status":"rejected","error":str(exc)}
                    result["receipt_hash"]=digest(result)
                    save(result_path,result); self.persist(full=True)
                if count==0 and change_path.exists():
                    saved_change=read_decision_artifact(change_path)
                    original_cases=saved_change.get("extension_cases") if isinstance(saved_change,dict) else None
                prior=result
                if result["status"] in ("passed","blocked"): break
            if prior and prior["status"]=="blocked": raise IsolationUnavailable(prior.get("error","L0 blocked"))
        elif plan["action"]=="promote":
            if plan["parent_id"]+"-L2" not in self.evals: self.service.evaluate(plan["parent_id"],"L2")
        event(self.work,"decision",did,status="applied",source=self.source,action=plan["action"])
        self.state["consumed"]=sorted(set(self.state["consumed"])|set(state["trigger_ids"]))
        self.state["pending_decision"]=None; self.commit()
        return plan["action"]

    def step(self):
        if self.state["status"] in ("sealed","exported") or self.state.get("terminal_plan_failure"): return False
        if self.state.get("provider_identity_changed"): raise RestoreConflict("provider identity changed; review required")
        if (self.work/"sealed/selection.json").exists():
            from .config import stage1
            if is_v095(self.spec) or stage1(self.spec,"reflection"):self.finalize()
            else:self.state["status"]="sealed"; self.commit()
            return False
        reason=self.budget.stop_reason()
        if reason=="unknown_request" or (self.spec.get("stage1",{}).get("reflection") and self.budget.snapshot()["unknown"]): raise RestoreConflict("unknown_request")
        from .config import stage1
        from .budget import remaining
        if reflection_enabled(self.spec,"version"):
            from .reflection import ensure_reflection
            for eid,r in sorted(self.evals.items()):
                if r["tier"]=="L1":ensure_reflection(self,"version",eid)
        if reason=="deadline": self.state["stop_reason"]=reason; self.finalize(); return False
        self.root()
        self.persist()
        if self.state["pending_decision"]:
            self.decisions([],[]); return True
        job=self.next_required_job()
        if job:
            vid,tier=job
            if tier=="L1": self.budget.claim_l1_slot(vid)
            self.service.evaluate(vid,tier)
            return True
        if not self.eligible("V000"):
            triggers=[eid for eid in self.evals if eid not in self.state["consumed"]]
            budget=self.budget.snapshot()
            if triggers and min(remaining(budget,"meta_base")-int(reflection_enabled(self.spec,"campaign")),budget["remaining"]["total"])>0:
                self.decisions(["record_only"],triggers); return True
            self.state["stop_reason"]="invalid_baseline"; self.finalize(); return False
        triggers=[eid for eid in self.evals if eid not in self.state["consumed"]]
        budget=self.budget.snapshot()
        enough=budget["remaining_seconds"]>self.budget.reserve_finish_capacity(self.valid_children(),"V000-L2" in self.evals)+self.spec["limits"]["L1"]["seconds"]
        can_create=len(self.state["slots"])<self.spec["evolution"]["max_l1_children"] and enough and remaining(budget,"meta_base")>=(5 if stage1(self.spec,"reflection") else 3)+int(reflection_enabled(self.spec,"campaign")) and budget["remaining"]["total"]>=3 and remaining(budget,"task_solve")>0
        # Promotion reuses frozen code: no new L1 slot or Task request.
        # Preserve required L2 fallback time even if the proposed promotion fails.
        l2=self.spec["limits"]["L2"]["seconds"]
        promotion_time=l2+self.budget.reserve_finish_capacity(self.valid_children(),"V000-L2" in self.evals)
        can_plan=min(remaining(budget,"meta_base")-int(reflection_enabled(self.spec,"campaign")),budget["remaining"]["total"])>0
        can_promote=bool(self.requirements["enable_l2"] and triggers and can_plan and budget["remaining_seconds"]>=promotion_time and self.service.fill_candidates())
        if can_create or triggers and can_plan:
            actions=["create_child"] if can_create else ["record_only"]
            if can_promote: actions.append("promote")
            self.decisions(actions,triggers); return True
        if self.requirements["enable_l2"] and self.valid_children()<self.requirements["min_valid_l2_children"] and budget["remaining_seconds"]>60:
            candidates=self.service.fill_candidates()
            if candidates:
                self.state["status"]="filling_l2"; self.commit()
                event(self.work,"evolution","fallback-"+candidates[0]["version_id"],status="controller_fallback")
                self.service.evaluate(candidates[0]["version_id"],"L2")
                return True
        self.state["stop_reason"]="slots_complete" if len(self.state["slots"])>=self.spec["evolution"]["max_l1_children"] else "budget_or_candidates_exhausted"
        self.finalize(); return False

    def finalize(self):
        from .config import stage1
        if reflection_enabled(self.spec,"version"):
            from .reflection import ensure_reflection
            for eid,r in sorted(self.evals.items()):
                if r["tier"]=="L1":ensure_reflection(self,"version",eid)
        self.service.seal_selection(); self.persist()
        if reflection_enabled(self.spec,"campaign"):
            from .reflection import ensure_reflection
            ensure_reflection(self,"campaign","campaign")
        from .report import export_campaign
        if stage1(self.spec,"reflection"):
            export_campaign(self,finalizing=True)
            self.state["status"]="sealed"; self.commit()
        else:
            self.state["status"]="sealed"; self.commit()
            export_campaign(self)
        self.sync_backup(full=True)

    def sync_backup(self,full=False):
        if "backup" in self.paths:
            self.persist(full=full); return
        from .report import backup,incremental
        dest=self.paths.get("backup",self.work.parent/(self.work.name+"_backups"))
        try:
            if full:
                path=backup(self,dest)
                result={"status":"verified","bundle":str(path),"sha256":sha(path),"off_machine_verified":False}
            else:
                r=incremental(self,dest)
                result={"status":"verified","bundle":r["bundle"],"sha256":r["sha256"],"off_machine_verified":False}
            self.state["last_backup"]=dict(result,utc_seconds=self.clock())
        except (OSError,ValueError) as exc:
            self.state["last_backup_error"]=str(exc)
        self.commit()

    def run(self):
        with lock(self.work/"campaign-lock"):
            try:
                return self._run_locked()
            except ClockFault as fault:
                # Do not re-read a rejected clock while recording the pause.
                self.state.update(status="paused",stop_reason=str(fault),
                                  last_clock=max(self.state["last_clock"],self.clock.high))
                self._write_checkpoint()
                raise

    def _run_locked(self):
            saved=self.store.restore()
            if saved["seq"]!=self.seq: raise RestoreConflict("stale writer")
            if self.state["status"] in ("sealed","exported"): return self.status()
            if self.state.get("terminal_plan_failure"):
                failure=self.state["terminal_plan_failure"]
                if digest(read_decision_artifact(self.work/"decisions"/failure["decision_id"]/"plan-failure.json"))!=failure["sha256"]:raise IntegrityError("failed plan receipt changed")
                return self.status()
            if not self.offline and "backup" not in self.paths: raise RestoreConflict("explicit backup directory required")
            if "planfix01_transition" in self.state:
                from .planfix_transition import require_launch
                require_launch(self)
            checks=self.preflight()
            save(self.work/"preflight.json",checks)
            if checks["status"]!="ready":
                self.state.update(status="blocked",stop_reason=checks["reason"]); self.commit(); return self.status()
            # Reconcile already-durable response files without new transport requests.
            try:
                if self.state.get("provider_identity_changed"): raise RestoreConflict("provider identity changed; review required")
                for row in self.state["requests"].values():
                    if row["status"] in ("sending","received"): self.gateway.recover_response(row)
                self.state.update(status="evolving",stop_reason=None); self.commit()
                if not self.state.get("last_backup"): self.sync_backup()
                while True:
                    count=len(self.evals)
                    keep_running=self.step()
                    if not keep_running: break
                    if len(self.evals)!=count or ("backup" not in self.paths and self.clock()-self.state.get("last_backup",{}).get("utc_seconds",0)>=self.spec["backup_interval_seconds"]):
                        self.sync_backup(full=len(self.evals)!=count and "backup" in self.paths)
            except ClockFault: raise
            except (RestoreConflict,IsolationUnavailable,AdmissionError,BudgetExhausted,IntegrityError) as exc:
                self.state.update(status="paused",stop_reason=str(exc)); self.commit()
            except (OSError,ValueError,KeyError,TypeError) as exc:
                self.state.update(status="paused",stop_reason="infrastructure/state failure: "+type(exc).__name__); self.commit()
            except KeyboardInterrupt:
                self.state.update(status="paused",stop_reason="cancelled"); self.commit()
            return self.status()
    resume=run
