"""Evaluation lifecycle and immutable selection."""
import os, sys, subprocess, tempfile, json, shutil
from ..core import IntegrityError, AdmissionError, BudgetExhausted, RestoreConflict, digest, sha, save, read, atomic, event
from .task import TaskRunner
from .metrics import row_utility, gain
from .config import derive_requirements,is_v095

def compare(a,b):
    if a["common_hash"]!=b["common_hash"] or a["status"]!="done" or b["status"]!="done": return {"comparable":False,"gain":None}
    return {"comparable":True,"gain":gain(a["policy_score"],b["policy_score"],a.get("task","spooky"))}

def rank_l2(rows,epsilon=1e-8):
    rows=[r for r in rows if r["tier"]=="L2" and r["status"]=="done" and r.get("submission_ref")]
    if not rows:return None
    if len({r["common_hash"] for r in rows})!=1: raise IntegrityError("incomparable L2 receipts")
    best=max(row_utility(x) for x in rows)
    return min((x for x in rows if row_utility(x)>=best-epsilon),key=lambda x:(x["version_id"]!="V000",x["version_id"]))

def rank_rows(rows,tier,epsilon=1e-8):
    """Rank only successful, same-tier, receipt-backed Policy evaluations."""
    import math
    if tier not in ("L1","L2"):raise IntegrityError("selection tier")
    rows=[r for r in rows if r["tier"]==tier and r["status"]=="done" and
          r.get("policy_receipt_ref") and r.get("policy_receipt_sha256") and
          (tier=="L1" or r.get("submission_ref") and r.get("submission_sha256")) and
          type(r.get("policy_score")) in (int,float) and math.isfinite(r["policy_score"])]
    if not rows:return None
    if any(not r.get("common_hash") for r in rows) or len({(r["common_hash"],r.get("task")) for r in rows})!=1:
        raise IntegrityError("incomparable "+tier+" receipts")
    best=max(row_utility(x) for x in rows)
    return min((x for x in rows if row_utility(x)>=best-epsilon),key=lambda x:(x["version_id"]!="V000",x["version_id"]))

def selection_roles(rows,spec):
    tier=derive_requirements(spec)["selection_tier"]
    rank=lambda xs:rank_rows(xs,tier,spec["policy"]["tie_epsilon"]) if is_v095(spec) else rank_l2(xs)
    return rank(rows),rank([r for r in rows if r["version_id"]!="V000"])

class EvaluationService:
    def __init__(self,c): self.c=c; self.task=TaskRunner(c)
    def path(self,vid,tier): return self.c.work/"evaluations"/vid/(vid+"-"+tier)
    def authorize_replay(self,vid):
        if not derive_requirements(self.c.spec)["enable_l2"]:raise AdmissionError("Pilot cannot replay L2")
        row=self.c.evals.get(vid+"-L1")
        if not row or row["status"]!="done" or row["tier"]!="L1" or row["ratio"]!=.3 or row["mode"]!="fresh_search" or row["protocol_hash"]!=self.c.state["identity"]["protocol_hash"]: raise AdmissionError("L2 requires eligible L1")
        self.verify_receipt(row)
        return row
    def verify_receipt(self,row):
        folder=self.path(row["version_id"],row["tier"])
        if read(folder/"evaluation.json")!=row: raise IntegrityError("evaluation receipt changed")
        version=self.c.vm.get(row["version_id"])
        if row["behavior_hash"]!=version["behavior_hash"] or row["protocol_hash"]!=self.c.state["identity"]["protocol_hash"] or row["common_hash"]!=digest([self.c.state["identity"],row["tier"]]): raise IntegrityError("evaluation identity changed")
        if row["evaluation_id"]!=row["version_id"]+"-"+row["tier"] or row["task"]!=self.c.spec["task_id"] or row["repeat"]!=self.c.spec["repeat"]: raise IntegrityError("evaluation key changed")
        if row.get("control_failure_sha256"):
            if sha(folder/"policy_failure.json")!=row["control_failure_sha256"]:raise IntegrityError("control failure altered")
        if row["tier"]=="L1":
            summary=self.c.work/row["behavior_summary_ref"]
            if sha(summary)!=row["behavior_summary_sha256"]:raise IntegrityError("behavior summary changed")
        if row["status"]=="done":
            frozen=read(self.c.work/row["frozen_ref"])
            if sha(self.c.work/row["frozen_ref"])!=row["frozen_sha256"]: raise IntegrityError("frozen receipt changed")
            if sha(self.c.work/frozen["code_ref"])!=frozen["code_sha256"]: raise IntegrityError("frozen code changed")
            if sha(self.c.work/row["policy_receipt_ref"])!=row["policy_receipt_sha256"]: raise IntegrityError("policy receipt changed")
            policy=read(self.c.work/row["policy_receipt_ref"])
            if policy["identity"]!=digest([self.c.state["identity"],row["version_id"],row["tier"],frozen["code_sha256"]]) or policy["policy_score"]!=row["policy_score"]: raise IntegrityError("policy mismatch")
            if row.get("submission_ref") and sha(self.c.work/row["submission_ref"])!=row["submission_sha256"]: raise IntegrityError("submission changed")
        return row
    def score_policy_once(self,vid,tier,folder,frozen,deadline):
        receipt=folder/"policy_receipt.json"; claim=folder/"policy_claim.json"
        identity=digest([self.c.state["identity"],vid,tier,frozen["code_sha256"]])
        if receipt.exists():
            r=read(receipt)
            if r["identity"]!=identity: raise IntegrityError("policy identity conflict")
            return r
        if claim.exists():
            if read(claim)["identity"]!=identity: raise IntegrityError("policy claim conflict")
            if read(claim).get("scoring_started"):
                execution_key=digest([vid+"-"+tier,tier,"policy",frozen["code_sha256"],"frozen"])
                idx=self.c.work/"execution_index"/(execution_key+".json")
                if not idx.exists(): raise RestoreConflict("policy outcome unknown; manual reconciliation")
        else: save(claim,{"identity":identity,"scoring_started":False}); self.c.persist()
        run=self.task.execute(vid+"-"+tier,tier,"policy",frozen["code_ref"],deadline,"frozen")
        if run["status"]!="executed" or run["policy_score"] is None: return None
        r={"identity":identity,"policy_score":run["policy_score"],"source":self.c.source,"execution_id":run["execution_id"],"prediction_hash":run["prediction_hash"]}
        save(receipt,r); self.c.persist()
        return r
    def evaluate(self,vid,tier):
        c=self.c; eid=vid+"-"+tier
        if tier not in ("L1","L2") or tier=="L2" and not derive_requirements(c.spec)["enable_l2"]:raise AdmissionError("evaluation tier forbidden")
        if eid in c.evals: return self.verify_receipt(c.evals[eid])
        if c.vm.admission(vid)["status"]!="passed": raise AdmissionError("not admitted")
        source=self.authorize_replay(vid) if tier=="L2" else None
        folder=self.path(vid,tier); folder.mkdir(parents=True,exist_ok=True)
        if (folder/"evaluation.json").is_file():
            row=self.verify_receipt(read(folder/"evaluation.json"))
            c.evals[eid]=row; c.commit(); return row
        cp=folder/"checkpoint.json"
        if cp.exists(): deadline=read(cp)["deadline"]
        else:
            deadline=min(c.state["deadline"],c.clock()+c.spec["limits"][tier]["seconds"])
            save(cp,{"deadline":deadline,"version_id":vid,"tier":tier})
        frozen_path=folder/"frozen.json"
        v=c.vm.get(vid)
        row={"evaluation_id":eid,"version_id":vid,"tier":tier,"ratio":.3 if tier=="L1" else 1.,"mode":"fresh_search" if tier=="L1" else "replay",
             "repeat":c.spec["repeat"],"task":c.spec["task_id"],"protocol_hash":c.state["identity"]["protocol_hash"],"common_hash":digest([c.state["identity"],tier]),
             "source_evaluation":source["evaluation_id"] if source else None,"behavior_hash":v["behavior_hash"],"source":c.source,
             "status":"failed","policy_score":None,"dev_best":None,"submission_ref":None,"weights":{"status":"unavailable"},"stop_reasons":[]}
        history=[]
        if frozen_path.exists(): frozen=read(frozen_path)
        elif tier=="L1":
            from .config import stage1
            if stage1(c.spec,"recording"):
                try:history,best,reasons=self.task.run_l1(vid,eid,deadline,folder)
                except (AdmissionError,BudgetExhausted) as exc:
                    # A known search interruption is terminal only with recorded
                    # traces. Integrity/isolation/unknown-send faults still pause.
                    history=[read(p) for p in sorted((folder/"attempts").glob("A*.json"))]
                    if not history and not any(r.get("evaluation_id")==eid and r["purpose"]=="generate" and r["status"]!="released" for r in c.state["requests"].values()):raise
                    best=None;reasons=["search_interrupted:"+type(exc).__name__]
            else:history,best,reasons=self.task.run_l1(vid,eid,deadline,folder)
            row["stop_reasons"]=reasons
            frozen=None
            if best:
                frozen={"code_ref":best["code_ref"],"code_sha256":best["code_sha256"],"attempt_id":best["attempt_id"],"dev_best":best["dev_score"],"strategy":best["strategy"]}
                save(frozen_path,frozen)
            else: row["status"]="failed" if "policy_runtime_failure" in reasons else "no_valid"
        else:
            frozen=dict(read(c.work/source["frozen_ref"]))
            save(frozen_path,frozen)
        if tier=="L1" and (folder/"policy_failure.json").is_file():
            from .campaign import read_decision_artifact
            row["control_failure"]=read_decision_artifact(folder/"policy_failure.json");row["control_failure_sha256"]=sha(folder/"policy_failure.json")
        attempt_paths=sorted((folder/"attempts").glob("A*.json"))
        if attempt_paths: history=[read(p) for p in attempt_paths]
        row.update(valid_candidates=sum(bool(x["valid"]) for x in history),total_candidates=len(history))
        if history:
            row.update(first_attempt=history[0]["attempt_id"],final_attempt=history[-1]["attempt_id"],
                       best_attempt=frozen["attempt_id"] if frozen else None)
        if frozen is not None:
            if sha(c.work/frozen["code_ref"])!=frozen["code_sha256"]: raise IntegrityError("frozen script hash")
            row.update(frozen_ref=frozen_path.relative_to(c.work).as_posix(),frozen_code_sha256=frozen["code_sha256"],frozen_sha256=sha(frozen_path))
            try:
                if tier=="L2":
                    test=self.task.execute(eid,tier,"test_export",frozen["code_ref"],deadline,"frozen")
                    if test["status"]!="executed": raise AdmissionError("L2 test export failed")
                    out=c.work/test["output_ref"]
                    row["dev_best"]=c.adapter.score_dev(out/"dev_predictions.csv")
                    row["submission_ref"]=(out/"submission.csv").relative_to(c.work).as_posix()
                    row["submission_sha256"]=sha(c.work/row["submission_ref"])
                else: row["dev_best"]=frozen["dev_best"]
                p=self.score_policy_once(vid,tier,folder,frozen,deadline)
                if p:
                    row.update(status="done",policy_score=p["policy_score"],policy_receipt_ref=(folder/"policy_receipt.json").relative_to(c.work).as_posix(),policy_receipt_sha256=sha(folder/"policy_receipt.json"),
                               dev_policy_gap=gain(row["dev_best"],p["policy_score"],c.spec["task_id"]))
            except (BudgetExhausted,AdmissionError) as e: row["stop_reasons"].append(str(e))
        if tier=="L1" and (folder/"search_end.json").is_file():
            row["stop_reasons"]=read(folder/"search_end.json")["stop_reasons"]
        if not row["stop_reasons"]: row["stop_reasons"]=["completed" if row["status"]=="done" else row["status"]]
        if row["status"]!="done":
            row["submission_ref"]=None; row.pop("submission_sha256",None)
        if tier=="L1":
            from .behavior import summarize
            summary=c.work/"behavior"/eid/"summary.json"
            save(summary,summarize(c,eid,history)); row.update(behavior_summary_ref=summary.relative_to(c.work).as_posix(),behavior_summary_sha256=sha(summary))
        save(folder/"evaluation.json",row)
        c.evals[eid]=row; c.commit()
        event(c.work,"evaluation",eid,version=vid,evaluation=eid,status=row["status"],source=c.source,policy_score=row["policy_score"],dev_score=row["dev_best"])
        return row

    def fill_candidates(self):
        return sorted((r for r in self.c.evals.values() if r["tier"]=="L1" and r["version_id"]!="V000" and r["status"]=="done" and r["version_id"]+"-L2" not in self.c.evals),key=lambda r:(-row_utility(r),r["version_id"]))

    def seal_selection(self):
        c=self.c; path=c.work/"sealed/selection.json"
        tier=derive_requirements(c.spec)["selection_tier"]
        if path.exists():
            seal=read(path)
            if is_v095(c.spec):
                if seal.get("seal_hash")!=digest({k:v for k,v in seal.items() if k!="seal_hash"}) or seal.get("selection_tier")!=tier:raise IntegrityError("seal changed")
                for row in c.evals.values():self.verify_receipt(row)
                best,child=selection_roles(list(c.evals.values()),c.spec)
                if seal.get("winner_id")!=(best["version_id"] if best else None) or seal.get("best_child_id")!=(child["version_id"] if child else None):raise IntegrityError("seal selection changed")
            return seal
        rows=[r for r in c.evals.values() if r["tier"]==tier]
        for r in rows: self.verify_receipt(r)
        best,child=selection_roles(rows,c.spec)
        files=[]
        for row in rows:
            if tier!="L2" or row["status"]!="done": continue
            dest=path.parent/"submissions"/(row["version_id"]+".csv")
            atomic(dest,(c.work/row["submission_ref"]).read_bytes())
            files.append({"version_id":row["version_id"],"path":"submissions/"+dest.name,"sha256":sha(dest),"role":"test_export"})
        out={"sealed":True,"campaign_id":c.state["campaign_id"],"protocol_hash":c.state["identity"]["protocol_hash"],"source":c.source,
             "task_id":c.spec["task_id"],"repeat":c.spec["repeat"],"baseline_id":"V000","winner_id":best["version_id"] if best else None,
             "best_child_id":child["version_id"] if child else None,"last_child_id":c.state["slots"][-1] if c.state["slots"] else None,"last_created_id":c.vm.list()[-1] if c.vm.list() else None,"L2":[{"version_id":r["version_id"],"status":r["status"]} for r in rows if r["tier"]=="L2"],"submissions":files}
        if is_v095(c.spec):
            out.update(selection_tier=tier,mode=c.spec["preset"],allow_postseal_hidden=derive_requirements(c.spec)["allow_postseal_hidden"],
                selection_evaluations=[{"evaluation_id":r["evaluation_id"],"status":r["status"],"receipt_sha256":sha(self.path(r["version_id"],tier)/"evaluation.json"),"policy_receipt_sha256":r.get("policy_receipt_sha256")} for r in rows],
                selection_reason="ranked_policy" if best else "no_valid_selection")
        out["seal_hash"]=digest(out); save(path,out); return out
