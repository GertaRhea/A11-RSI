from pathlib import Path
from ..core import IntegrityError, digest, sha, redact
from .contracts import parse_strict, validate_refs
from .config import ROOT, TASK, derive_requirements, is_v095
from .adapters.registry import get_spec
from .metrics import row_utility

DEFAULT_BANK=ROOT/"configs/s2/empty_memory.json"

def legal_memory_view(bank,mode,task=TASK,recording=False):
    task=get_spec(task).task_id
    bank=Path(bank)
    obj=parse_strict(bank.read_text(encoding="utf-8-sig"))
    allowed=[]; excluded=[]
    for entry in obj["entries"]:
        ref=entry["evidence"]; p=(bank.parent/ref["file"]).resolve()
        if not p.is_relative_to(bank.parent.resolve()) or sha(p)!=ref["sha256"]: raise IntegrityError("memory evidence hash mismatch")
        if task in [get_spec(x).task_id if x in __import__("a11v09.s2.adapters.registry",fromlist=["REGISTRY"]).REGISTRY else x for x in entry["source_competitions"]] or entry.get("evidence_status")!="observed":
            excluded.append(entry["id"]); continue
        entry_view=redact({k:v for k,v in entry.items() if k in ("id","source_competitions","kind","statement","conditions","tags","risk","counterexample","evidence_status","applicability","limitations")})
        if recording:
            from .behavior import private_marker
            if private_marker(entry_view):excluded.append(entry["id"]);continue
        allowed.append(entry_view)
    return {"mode":mode,"bank_hash":sha(bank),"entries":allowed if mode!="OFF" else [],"excluded":excluded}

def freeze_selected_memory(view,ids,reason,root=False):
    available={x["id"]:x for x in view["entries"]}
    validate_refs(ids,available)
    if (root or view["mode"]!="AUTO") and ids: raise IntegrityError("memory injection forbidden")
    rows=[available[i] for i in sorted(ids)]
    return {"selected_ids":sorted(ids),"reason":reason,"entries":rows,"text_hash":digest(rows)}

class ContextBuilder:
    def __init__(self,c): self.c=c
    def overview(self):
        rows=[]
        for vid in self.c.vm.list():
            v=self.c.vm.get(vid); adm=self.c.vm.admission(vid)
            rows.append({"version_id":vid,"parent_id":v["parent_id"],"behavior_hash":v["behavior_hash"],"status":adm["status"],
                         "goal":v["goal"],"L1":self.c.evals.get(vid+"-L1"),"L2":self.c.evals.get(vid+"-L2")})
        return rows
    def build(self,trigger,actions):
        tree=self.overview()
        allowed=[v["version_id"] for v in tree if self.c.eligible(v["version_id"])]
        # Explicit projection rather than arbitrary workspace traversal.
        tree=[{**{k:v[k] for k in ("version_id","parent_id","behavior_hash","status","goal")},
               **{tier:({k:v[tier].get(k) for k in ("status","dev_best","policy_score","valid_candidates","stop_reasons")} if v[tier] else None) for tier in ("L1","L2")}} for v in tree]
        focus=set()
        for eid in trigger:
            r=self.c.evals.get(eid)
            if not r: continue
            vid=r["version_id"]; focus.add(vid)
            parent=self.c.vm.get(vid)["parent_id"]
            if parent: focus.add(parent)
            comparable=[x for x in self.c.evals.values() if x["tier"]==r["tier"] and x["status"]=="done"]
            if comparable: focus.add(max(comparable,key=row_utility)["version_id"])
        details=[]
        from ..core import read
        for v in tree:
            if v["version_id"] not in focus: continue
            vid=v["version_id"]
            detail=dict(v,diff=self.read_allowed_artifact(vid,"changes.diff"))
            detail["attempts"]=[]
            for p in sorted((self.c.work/"evaluations"/vid/(vid+"-L1")/"attempts").glob("*.json")):
                attempt=read(p)
                detail["attempts"].append({k:attempt.get(k) for k in ("attempt_id","strategy","valid","dev_score","error_type","code_sha256")})
            r=self.c.evals.get(vid+"-L1")
            if r and r.get("behavior_summary_ref"):
                p=self.c.work/r["behavior_summary_ref"]
                if sha(p)!=r["behavior_summary_sha256"]:raise IntegrityError("behavior evidence changed")
                summary=read(p); ordered=sorted(summary["checks"],key=lambda x:(x.get("verdict") not in ("contradicted","unknown"),not x.get("planned",False)))
                detail["behavior_summary"]={"counts":summary["counts"],"fact_counts":summary.get("fact_counts"),"planned_counts":summary.get("planned_counts"),"checks":ordered[:32],"omitted":max(0,len(ordered)-32)}
            details.append(detail)
        state={"schema_version":"9.2","campaign_id":self.c.state["campaign_id"],"trigger_ids":trigger,
               "task_summary":get_spec(self.c.spec["task_id"]).description,"tree_summary":tree,"focus_nodes":details,
               "allowed_artifacts":[v["version_id"] for v in tree],"allowed_actions":actions,"eligible_parents":allowed,
               "promotable":[v for v in allowed if derive_requirements(self.c.spec)["enable_l2"] and v+"-L2" not in self.c.evals],
               "budget_remaining":self.c.budget.snapshot(),"legal_memory_ids":[r["id"] for r in self.c.memory["entries"]],
               "legal_memory":self.c.memory["entries"]}
        from .capabilities import build_catalog,VERSION
        from .inheritance import eligible_sources
        sources,unavailable=eligible_sources(self.c,allowed)
        state.update(plan_contract_version=VERSION,capabilities=build_catalog(self.c,allowed),seed_sources=sources,seed_unavailable=unavailable,higher_is_better=get_spec(self.c.spec["task_id"]).higher_is_better)
        from .config import stage1
        if stage1(self.c.spec,"recording"):
            from .reflection import version_index,safe_text,sanitize_private_tree
            from .behavior import attempt_facts
            for node in tree:
                node["goal"]=safe_text(node["goal"])["text"]
                node["evidence"]=version_index(self.c,node["version_id"])
            for detail in details:
                vid=detail["version_id"]
                detail["goal"]=safe_text(detail["goal"])["text"]
                detail["diff"]=safe_text(detail["diff"],2400)
                detail["evidence"]=version_index(self.c,vid)
                detail["attempts"]=[]
                for p in sorted((self.c.work/"evaluations"/vid/(vid+"-L1")/"attempts").glob("A*.json")):
                    f=attempt_facts(read(p))
                    # Explicit fields; no paths, source, raw predictions, or global object.
                    detail["attempts"].append({k:f[k] for k in ("attempt_id","parent_attempt","strategy","action","valid","status","error_type","dev_score","prompt_sha256","code_sha256","ast_sha256","dev_file_sha256","comparison")})
            train,_=self.c.adapter.rows("L1","search")
            task=get_spec(self.c.spec["task_id"])
            state["stage1"]={"task":{"description":task.description,"metric":task.metric,"higher_is_better":task.higher_is_better,
                "train_rows":len(train),"columns":len(train[0]),"dev_rows":len(self.c.adapter.dev)},
                "limits":{"L1":self.c.spec["limits"]["L1"],"L2":self.c.spec["limits"]["L2"] if derive_requirements(self.c.spec)["enable_l2"] else None},
                "environment":{"source":self.c.source,"python":__import__("sys").version.split()[0]},
                "reflection_enabled":stage1(self.c.spec,"reflection"),"investigation_available":False}
            # Fixed capability protocol is hashed independently. Leave it intact.
            for k in ("tree_summary","focus_nodes","legal_memory"):
                state[k]=sanitize_private_tree(state[k])
        from .config import stage2
        if stage2(self.c.spec,"investigation"):
            from .campaign import read_decision_artifact
            previous=[]
            for p in sorted((self.c.work/"decisions").glob("*/investigation/completed.json")):
                if not (p.parent.parent/"plan.json").is_file():continue
                row=read_decision_artifact(p)
                previous.append({"decision_id":p.parent.parent.name,"query_count":len(row["rounds"]),"recent":[{"round":x["round"],"tools":[v["tool"] for v in x["results"]],"reason":x["reason"][:200],"refs":[r for v in x["results"] for r in v["refs"]][:4],"findings":[v.get("finding","") for v in x["results"]][:3]} for x in row["rounds"][-3:]],"uncertainty":row["uncertainty"]})
            state["investigation_history"]=previous
            state["stage1"]["investigation_available"]=True
        if is_v095(self.c.spec):state["run_requirements"]=derive_requirements(self.c.spec)
        state=redact(state); state["state_hash"]=digest(state)
        return state

    def read_allowed_artifact(self,vid,name):
        self.c.vm.get(vid)
        if name not in ("changes.diff","rationale.json","admission.json"): raise IntegrityError("artifact not registered")
        return redact((self.c.vm.root/vid/name).read_text(encoding="utf-8")[:16000])
