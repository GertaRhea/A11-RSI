"""Stage 1 post-search reflections. All calls use the existing durable gateway."""
from pathlib import Path
from ..core import read,save,sha,digest,redact,IntegrityError,AdmissionError,BudgetExhausted,RestoreConflict
from .config import ROOT,stage1
from .behavior import attempt_facts,summarize_search,assert_task_safe,private_marker,_verified_bytes,text_sha
from .adapters.registry import get_spec

MAX_SOURCE_CHARS=64000
MAX_INPUT_CHARS=120000
MAX_SUMMARY=1200

def safe_text(value,limit=2000):
    """Narrative only: withhold explicit sensitive strings, not structured scores."""
    value=redact(str(value or ""))
    import re
    if re.search(r"(?i)\b(?:hidden[_ -]?(?:score|labels?|data|grade|truth)|medal[_ -]?(?:line|threshold)|private[_ -]?(?:marker|path|data)|secret[_ -]?marker)\b|(?:[/\\]|\b)evaluator[/\\]|dev_labels\.csv",value):
        return {"text":"[withheld: private marker]","omitted":True,"sha256":text_sha(value)}
    return {"text":value[:limit],"omitted":len(value)>limit,"sha256":text_sha(value)}

def summary_fields(content):
    # The original (gateway-redacted) response stays in the durable record.
    text=redact(content) if isinstance(content,str) else ""
    return {"summary":text[:MAX_SUMMARY],"summary_truncated":len(text)>MAX_SUMMARY,
            "summary_original_chars":len(text)}

def sanitize_private_tree(value):
    """Public/Meta projection guard for explicit hidden/private markers only.
    Preserve independent Policy metrics in Meta/reporting; never raw private rows."""
    if isinstance(value,dict):
        return {k:sanitize_private_tree(v) for k,v in value.items() if safe_text(k)["text"]!="[withheld: private marker]"}
    if isinstance(value,list):return [sanitize_private_tree(x) for x in value]
    if isinstance(value,str) and safe_text(value,len(value))["text"]=="[withheld: private marker]":
        return "[withheld: private marker]"
    return redact(value)

def attempts_for(c,eid):
    row=c.evals[eid]
    folder=c.service.path(row["version_id"],"L1")
    return [read(p) for p in sorted((folder/"attempts").glob("A*.json"))]

def build_version_input(c,eid):
    row=c.evals[eid]; c.service.verify_receipt(row)
    if row["tier"]!="L1":raise IntegrityError("reflection must be L1")
    rows=attempts_for(c,eid); vid=row["version_id"]; root=c.vm.root/vid/"harness"
    # No parent-version comparison, independent score, remaining global budgets,
    # resource paths or raw prediction files on the Task side.
    summaries=[]
    for r in rows:
        f=attempt_facts(r)
        projected={k:f[k] for k in ("attempt_id","parent_attempt","strategy","action","valid","status","error_type","dev_score","prompt_sha256","code_sha256","ast_sha256","dev_file_sha256","request_ids","execution_ids")}
        delivery=f.get("delivery") or {}
        projected["delivery"]={k:delivery.get(k) for k in ("parent_attempt","history_ids","seed","template_hashes","memory","effect_ids","feedback_omitted","parent_clipped","feedback")}
        run=f.get("execution") or {}
        projected["execution"]={k:run.get(k) for k in ("execution_id","status","elapsed_seconds","timeout","diagnostic","runtime_fallback","source")}
        # No filesystem reference in Task input.
        projected["evidence_ref"]=eid+"/"+r["attempt_id"]
        if "experiment" in r:
            projected["experiment"] = r["experiment"]
        summaries.append(projected)
    task=get_spec(c.spec["task_id"])
    rationale=read(root.parent/"rationale.json")
    payload={"phase":"version_reflection","task":task.description,"metric":task.metric,
             "higher_is_better":task.higher_is_better,"evaluation_id":eid,"attempts":summaries,
             "search":summarize_search([attempt_facts(r) for r in rows]),"stop_reasons":row["stop_reasons"],
             "requests":[{k:r.get(k) for k in ("request_id","logical_key","status","purpose","error_type")} for r in c.state["requests"].values() if r.get("evaluation_id")==eid and r["purpose"]=="generate"],
             "memory":rationale["memory"]["entries"],
             "template":(ROOT/"templates/s2/task/version_reflect.md").read_text(encoding="utf-8"),
             "sources":[],"templates":[],"unknowns":["Model internal reasoning and runtime fallback are not observed."]}
    # Retain every attempt index first; bounded template/code excerpts as data.
    left=MAX_INPUT_CHARS-len(__import__("json").dumps(payload,ensure_ascii=False))
    if left<0:raise AdmissionError("reflection index exceeds input limit")
    for name in ("system","generate","debug"):
        text=(root/"prompts"/(name+".md")).read_text(encoding="utf-8-sig")
        assert_task_safe(c,text,"reflection_template")
        n=max(0,min(8000,left//3))
        payload["templates"].append(dict(name=name+".md",**safe_text(text,n)));left-=min(len(text),n)
    first=None
    for r in rows:
        b=_verified_bytes(c,r.get("code_ref"),r.get("code_sha256"))
        if b is None:continue
        text=b.decode("utf-8");assert_task_safe(c,text,"reflection_source",numeric=False)
        kind="source"
        if first is None:first=text
        else:
            import difflib
            diff="".join(difflib.unified_diff(first.splitlines(keepends=True),text.splitlines(keepends=True),fromfile="A01",tofile=r["attempt_id"]))
            if len(diff)<len(text):text=diff;kind="diff_to_first_available"
        n=max(0,min(MAX_SOURCE_CHARS if kind=="source" and len(payload["sources"])==0 else 12000,left//max(1,len(rows)-len(payload["sources"]))))
        payload["sources"].append(dict(attempt_id=r["attempt_id"],kind=kind,source_sha256=r["code_sha256"],**safe_text(text,n)))
        left-=min(n,len(text))
    # Last gate catches an explicit marker in any untrusted field. The target
    # own Dev scores can coincide numerically with independent evaluation.
    # Account for JSON escaping and all metadata, not only raw character count.
    while len(__import__("json").dumps(payload,ensure_ascii=False))>MAX_INPUT_CHARS:
        candidates=[entry for entry in payload["sources"]+payload["templates"] if entry["text"]]
        if not candidates:raise AdmissionError("reflection index exceeds input limit")
        entry=max(candidates,key=lambda x:len(x["text"]))
        entry["text"]=entry["text"][:len(entry["text"])//2];entry["omitted"]=True
    assert_task_safe(c,payload,"version_reflection",numeric=False)
    return payload

def version_index(c,vid):
    r=c.evals.get(vid+"-L1")
    base={"version_id":vid,"reflection":None,"search":None,"evidence_status":"unknown"}
    rationale=read(c.vm.root/vid/"rationale.json")
    plan=rationale.get("plan",{})
    from ..core import inventory
    parent=c.vm.get(vid)["parent_id"]
    current=inventory(c.vm.root/vid/"harness")
    prior=inventory(c.vm.root/parent/"harness") if parent else {}
    actual_changes=sorted(k for k in set(current)|set(prior) if current.get(k)!=prior.get(k))
    base.update(decision_id=plan.get("decision_id"),motivation=safe_text(plan.get("goal")),
                hypothesis=safe_text(plan.get("reflection",{})),planned_target_files=plan.get("target_files",[]),actual_changed_files=actual_changes,
                expected=plan.get("behavior_checks") or "unknown")
    if r:
        p=c.work/r["behavior_summary_ref"]
        if sha(p)!=r["behavior_summary_sha256"]:raise IntegrityError("behavior summary changed")
        summary=read(p); base.update(search=summary.get("search"),evidence_status="recorded",actual={"status":r["status"],"dev_best":r["dev_best"],"policy_score":r["policy_score"]},
            behavior_ref=vid+"-L1/summary",consumption={"requests":sum(x.get("evaluation_id")==r["evaluation_id"] and x["status"]!="released" for x in c.state["requests"].values())})
        if r.get("control_failure"):base["control_failure"]=safe_text(r["control_failure"])
        ref=c.state.get("reflections",{}).get(r["evaluation_id"])
        if ref:base["reflection"]=load_summary(c,ref)
    return base

def build_campaign_input(c,selection):
    raw=dict(selection);h=raw.pop("seal_hash",None)
    if h!=digest(raw):raise IntegrityError("selection hash mismatch")
    tree=[]
    for row in c.context.overview():
        vid=row["version_id"]
        tree.append({**{k:row[k] for k in ("version_id","parent_id","status")},
            "goal":safe_text(row["goal"]),"L1":{k:row["L1"].get(k) for k in ("status","dev_best","policy_score","stop_reasons")} if row["L1"] else None,
            "L2":{k:row["L2"].get(k) for k in ("status","dev_best","policy_score","stop_reasons")} if row["L2"] else None,
            "evidence":version_index(c,vid)})
    decisions=[]
    from .campaign import read_decision_artifact
    for p in sorted((c.work/"decisions").glob("*/plan.json")):
        plan=read_decision_artifact(p)
        decisions.append({"decision_id":plan["decision_id"],"action":plan["action"],"parent_id":plan["parent_id"],
                          "goal":safe_text(plan["goal"]),"rejected":safe_text(plan.get("rejected")),
                          "results":[{k:read(r).get(k) for k in ("version_id","status","error")} for r in sorted(p.parent.glob("result-*.json"))]})
        from .config import stage2
        if stage2(c.spec,'investigation'):
            ref=p.parent/'investigation/completed.json'
            if ref.is_file():
                rr=read_decision_artifact(ref);decisions[-1]['investigation']={'rounds':len(rr['rounds']),'recent':rr['rounds'][-2:],'uncertainty':rr['uncertainty']}
    return sanitize_private_tree({"phase":"campaign_reflection","task":get_spec(c.spec["task_id"]).description,
            "higher_is_better":get_spec(c.spec["task_id"]).higher_is_better,
            "selection":{k:selection[k] for k in ("winner_id","best_child_id","baseline_id","seal_hash","selection_tier","mode","selection_reason") if k in selection},
            "versions":tree,"decisions":decisions,"budget":c.budget.snapshot(),
            "template":(ROOT/"templates/s2/meta/campaign_reflect.md").read_text(encoding="utf-8"),
            "unknowns":["No Hidden or medal evidence available to either model.","No independent causal attribution."]})

def load_summary(c,ref):
    path=c.work/ref["ref"]
    if not path.resolve().is_relative_to(c.work/"reflections") or sha(path)!=ref["sha256"]:raise IntegrityError("reflection reference changed")
    row=read(path)
    if row["subject_id"]!=ref["subject_id"] or row["status"]!=ref["status"]:raise IntegrityError("reflection reference identity")
    from .campaign import read_decision_artifact
    if read_decision_artifact(path)!=row:raise IntegrityError("reflection record changed")
    inp=path.with_name(path.stem+"-input.json")
    if digest(read_decision_artifact(inp))!=row["input_sha256"]:raise IntegrityError("reflection input changed")
    if row.get("response_sha256"):
        rid=row["request_id"]
        ledger=c.state["requests"].get(rid,{})
        if ledger.get("response_hash")!=row["response_sha256"] or sha(c.work/"requests"/(rid+".json"))!=row["response_sha256"]:raise IntegrityError("reflection response changed")
    if row["scope"]=="campaign" and read(c.work/"sealed/selection.json")["seal_hash"]!=row["selection_sha256"]:raise IntegrityError("reflection selection changed")
    # Reuse the bounded summary; do not take the first paragraph or clip again.
    # Legacy complete records can recover from the already stored full response.
    fields=summary_fields(row.get("content")) if row["status"]=="complete" else summary_fields("")
    if row.get("summary_truncated") is not None and any(row.get(k)!=v for k,v in fields.items()):
        raise IntegrityError("reflection summary metadata mismatch")
    summary=safe_text(fields["summary"],len(fields["summary"]))
    summary["omitted"]=summary["omitted"] or fields["summary_truncated"]
    return {"subject_id":row["subject_id"],"status":row["status"],"reason":row.get("reason"),
            "summary":summary,"summary_truncated":fields["summary_truncated"],
            "summary_original_chars":fields["summary_original_chars"],"source":"model_opinion",
            "request_id":row.get("request_id"),"ref":ref["ref"],"sha256":ref["sha256"]}

def ensure_reflection(c,scope,subject_id):
    from .config import reflection_enabled
    if not reflection_enabled(c.spec,scope):return None
    if scope not in ("version","campaign") or (scope=="campaign")!=(subject_id=="campaign"):raise IntegrityError("reflection scope")
    if scope=="version":
        row=c.evals.get(subject_id)
        if not row or row["tier"]!="L1":raise IntegrityError("reflection requires ended L1")
        if not row.get("total_candidates") and not any(x.get("evaluation_id")==subject_id and x["role"]=="task" and x["status"]!="released" for x in c.state["requests"].values()):return None
    selection=read(c.work/"sealed/selection.json") if scope=="campaign" else None
    role,purpose,key,eid=("task","task_reflection",subject_id+"-reflection",subject_id) if scope=="version" else ("meta","campaign_reflection","campaign-reflection",None)
    refs=c.state.setdefault("reflections",{})
    if subject_id in refs:return load_summary(c,refs[subject_id])
    folder=c.work/"reflections"; path=folder/(subject_id+".json"); inp=folder/(subject_id+"-input.json")
    from .campaign import read_decision_artifact,save_decision_artifact
    if inp.exists():
        payload=read_decision_artifact(inp)
    else:
        try:
            payload=build_version_input(c,subject_id) if scope=="version" else build_campaign_input(c,selection)
        except AdmissionError as exc:
            # Record unavailability without including refused content.
            payload={"phase":"version_reflection" if scope=="version" else "campaign_reflection","unavailable":"unsafe_or_overlong_input"}
        save_decision_artifact(inp,payload);c.persist()
    identity={"scope":scope,"subject_id":subject_id,"source":c.source,
        "input_sha256":digest(payload),"selection_sha256":selection["seal_hash"] if selection else None}
    if path.exists():
        record=read_decision_artifact(path)
        if any(record.get(k)!=v for k,v in identity.items()):raise IntegrityError("reflection identity mismatch")
    else:
        record=dict(identity,status="unavailable",reason=None,request_id=None,**summary_fields(""))
        rows=[x for x in c.state["requests"].values() if x["logical_key"]==key and x["status"]!="released"]
        latest=rows[-1] if rows else None
        if latest and latest["status"] in ("failed","abandoned_unknown"):
            record.update(reason=latest.get("error_type") or latest["status"],request_id=latest["request_id"])
        elif "unavailable" in payload:record.update(reason=payload["unavailable"])
        else:
            try:
                from .config import stage2
                if scope=="campaign" and stage2(c.spec,"investigation"):
                    from .investigation import explore
                    receipt=explore(c,payload,key,purpose,[v["version_id"] for v in payload["versions"]],folder/"investigation")
                else:receipt=c.gateway.call(role,purpose,payload,key,eid)
            except AdmissionError as exc:
                from .investigation import QueryFormatError
                if not isinstance(exc,QueryFormatError):raise
                record.update(reason="investigation_final_answer_required",request_id=exc.receipt["request_id"],response_sha256=sha(c.work/"requests"/(exc.receipt["request_id"]+".json")))
            except BudgetExhausted:
                latest=next((x for x in reversed(list(c.state["requests"].values())) if x["logical_key"]==key),None)
                if latest and latest["status"]=="reserved":c.budget.reconcile(latest["request_id"])
                record.update(reason="budget_or_deadline")
            except RestoreConflict:
                latest=next((x for x in reversed(list(c.state["requests"].values())) if x["logical_key"]==key),None)
                if latest and latest["status"] in ("failed","abandoned_unknown"):
                    record.update(reason=latest.get("error_type") or latest["status"],request_id=latest["request_id"])
                else:raise # unknown sending must be explicitly reconciled
            else:
                content=receipt.get("content")
                text=content.strip() if isinstance(content,str) else ""
                complete=bool(text and receipt["finish_reason"]=="stop")
                record.update(status="complete" if complete else "unavailable",
                    reason=None if complete else "empty_or_incomplete_response",
                    request_id=receipt["request_id"],response_sha256=sha(c.work/"requests"/(receipt["request_id"]+".json")),
                    content=redact(content),**summary_fields(content if complete else ""),
                    elapsed_seconds=receipt.get("elapsed_seconds"),usage=receipt.get("usage"))
        save_decision_artifact(path,record);c.persist()
    if record.get("response_sha256") and sha(c.work/"requests"/(record["request_id"]+".json"))!=record["response_sha256"]:raise IntegrityError("reflection response changed")
    ref={"ref":path.relative_to(c.work).as_posix(),"sha256":sha(path),"subject_id":subject_id,"status":record["status"]}
    refs[subject_id]=ref;c.commit()
    return load_summary(c,ref)

def missing_reflections(state,enabled,campaign_enabled=None):
    if campaign_enabled is None:campaign_enabled=enabled
    if not enabled:return ["campaign"] if campaign_enabled and state.get("reflections",{}).get("campaign",{}).get("status")!="complete" else []
    refs=state.get("reflections",{})
    subjects=[eid for eid,r in state["evaluations"].items() if r["tier"]=="L1" and
        (r.get("total_candidates") or any(x.get("evaluation_id")==eid and x["role"]=="task" and x["status"]!="released" for x in state["requests"].values()))]
    # A deadline or explicit abandon may close the campaign before the
    # evaluation receipt for a paid/received L1 search is committed. Such an
    # incomplete L1 cannot be reflected from a terminal snapshot, but must
    # still make the export PARTIAL rather than disappear from the gate.
    subjects.extend(r["evaluation_id"] for r in state["requests"].values()
        if r.get("purpose")=="generate" and (r.get("evaluation_id") or "").endswith("-L1")
        and r["status"] not in ("released","reserved"))
    if campaign_enabled:subjects.append("campaign")
    return [subject for subject in dict.fromkeys(subjects) if refs.get(subject,{}).get("status")!="complete"]
