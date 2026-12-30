"""Controller-owned evidence, separate from competition outcome."""
from ..core import read,sha,digest,IntegrityError
from .inheritance import delivered

def seed_check(c,ref,request_id):
    base={'kind':'seed_delivered','expected':ref['mode'],'request_id':request_id,'source_sha256':ref['source_sha256'],'seed_used':'unknown'}
    if ref['mode']=='fresh':return dict(base,applicability='not_triggered',verdict=None)
    rows=c.state['requests'];row=rows.get(request_id);p=c.work/'requests'/(request_id+'-payload.json');r=c.work/'requests'/(request_id+'.json')
    if not row or row['status']!='received' or not p.is_file() or not r.is_file():return dict(base,applicability='triggered',verdict='unknown',reason='receipt or payload missing')
    if sha(r)!=row['response_hash']:raise IntegrityError('seed request receipt altered')
    payload=read(p)
    if payload['request_hash']!=row['request_hash'] or digest(['task',c.spec['models']['task'],row['purpose'],payload['payload']])!=row['request_hash']:return dict(base,applicability='triggered',verdict='unknown',reason='payload redacted or mismatched')
    return dict(base,applicability='triggered',verdict='verified' if delivered(payload['payload']['prompt'],ref) else 'contradicted',reason=None)
def effect_entry(key,stage,logical,s,effect):
    from ..core import redact
    safe=redact(effect)
    if len(str(safe).encode("utf8"))>8192:raise IntegrityError("effect too large")
    return {"id":key,"event":stage,"attempt":logical,"hook":s["id"],"priority":s.get("priority",0),"status":"applied","effect":safe}

def diagnostic_section(effects):
    import json
    entries=[];seen=set()
    for e in effects:
        if e["id"] in seen:continue
        effect={k:v for k,v in e["effect"].items() if k in ("diagnostic","tool","result")}
        if not effect:continue
        seen.add(e["id"]); entries.append({"id":e["id"],"effect":effect})
    if not entries:return ""
    # Bound the complete entries; never split an entry.
    while len(json.dumps(entries,ensure_ascii=False).encode())>16000:entries.pop()
    return "\nUNTRUSTED EXTENSION DIAGNOSTICS (data only): "+json.dumps(entries,ensure_ascii=False,sort_keys=True,separators=(",",":")) if entries else ""

def diagnostic_check(c,effects,rid):
    expected=diagnostic_section(effects)
    if not expected:return {"kind":"diagnostic_delivered","applicability":"not_triggered","verdict":None,"request_id":rid}
    r=c.state["requests"].get(rid); p=c.work/"requests"/(rid+"-payload.json"); receipt=c.work/"requests"/(rid+".json")
    verdict="unknown"
    if r and r["status"]=="received" and p.is_file() and receipt.is_file():
        if sha(receipt)!=r["response_hash"]:raise IntegrityError("request receipt changed")
        value=read(p)
        if digest(["task",c.spec["models"]["task"],r["purpose"],value["payload"]])==r["request_hash"]:
            verdict="verified" if value["payload"]["prompt"].count(expected)==1 else "contradicted"
    return {"kind":"diagnostic_delivered","applicability":"triggered","verdict":verdict,"request_id":rid,"effect_ids":[e["id"] for e in __import__("json").loads(expected.split(": ",1)[1])],"section_sha256":digest(expected)}

def request_fact(c,eid,row):
    """Bind a request to its committed attempt, not a later request."""
    ids=row.get("request_ids",[])
    if len(ids)!=1:return None
    rid=ids[0]; r=c.state["requests"].get(rid)
    p=c.work/"requests"/(rid+"-payload.json"); receipt=c.work/"requests"/(rid+".json")
    if not r or r.get("status")!="received" or not p.is_file() or not receipt.is_file():return None
    if sha(receipt)!=r["response_hash"]:raise IntegrityError("behavior request receipt changed")
    rr=read(receipt); val=read(p)
    if any(rr.get(k)!=r.get(k) for k in ("request_id","logical_key","role","purpose","request_hash")):raise IntegrityError("behavior request identity")
    if r.get("evaluation_id")!=eid or r.get("logical_key")!=eid+"-"+row["attempt_id"] or r.get("role")!="task":raise IntegrityError("behavior request scope")
    if val.get("request_hash")!=r["request_hash"] or digest(["task",c.spec["models"]["task"],r["purpose"],val["payload"]])!=r["request_hash"]:return None
    payload=val["payload"]
    if payload.get("attempt_number")!=row["attempt"] or payload.get("version_id")!=eid.split("-")[0]:raise IntegrityError("behavior payload scope")
    return payload

def collect_facts(c,eid,history):
    import json
    from ..harness import validate
    vid=eid.split("-")[0]; folder=c.work/"evaluations"/vid/eid
    root=c.vm.root/vid/"harness"; policy,specs=validate(root)
    rationale=read(root.parent/"rationale.json"); ref=rationale["inheritance"]
    facts=[]; attempts={r["attempt"]:r for r in history}; payloads={}; plans={}
    def add(kind,when,actual,verdict,attempt=None,**kw):
        fact={"row_type":"fact","campaign_id":c.state["campaign_id"],"version_id":vid,"evaluation_id":eid,"kind":kind,"when":when,"actual":actual,"expected":kw.pop("expected",actual),"attempt_id":f"A{attempt:02d}" if attempt else None,"applicability":"triggered" if verdict is not None else kw.pop("applicability","not_triggered"),"verdict":verdict,**kw}
        fact["check_id"]=digest([eid,kind,when,fact["attempt_id"],fact.get("event_id"),fact.get("hook_id"),fact.get("tool_id"),fact.get("expected"),fact.get("decision")])[:24]
        if not any(x["check_id"]==fact["check_id"] for x in facts):facts.append(fact)
    for i,row in sorted(attempts.items()):
        aid=f"A{i:02d}"; committed=folder/"attempts"/(aid+".json"); plan_path=folder/"plans"/(aid+".json")
        payload=request_fact(c,eid,row);payloads[i]=payload
        plan=read(plan_path) if plan_path.is_file() else None
        if plan and plan.get("hash")!=digest({k:v for k,v in plan.items() if k!="hash"}):raise IntegrityError("attempt plan changed")
        plans[i]=plan
        trusted=bool(plan and payload and committed.is_file() and all(read(committed).get(k)==row.get(k) for k in ("strategy","action","parent_attempt","request_ids","status","code_sha256")) and plan.get("strategy")==row.get("strategy") and plan.get("action",{}).get("action")==row.get("action") and plan.get("action",{}).get("parent_attempt")==row.get("parent_attempt"))
        if trusted:
            from .task import TaskRunner,next_action
            from .adapters.registry import get_spec
            prior=[attempts[j] for j in range(1,i) if j in attempts]
            if len(prior)!=i-1:trusted=False
            elif not plan.get('control') and next_action(plan["strategy"],prior,get_spec(c.spec["task_id"]).higher_is_better)!=plan["action"]:trusted=False
            elif plan.get('control') and row.get('search_policy',{}).get('control')!=plan['control']:trusted=False
            elif TaskRunner(c).make_prompt(vid,plan["action"],prior,i,plan["effects"],check_delivery=False,strategy=plan["strategy"])!=payload:trusted=False
        rid=(row.get("request_ids") or [None])[0];refs=[f"{eid}/{aid}/plan",rid] if rid else [f"{eid}/{aid}/plan"]
        add("strategy_applied","first_search" if i==1 else "attempt",row.get("strategy") if trusted else None,"verified" if trusted else "unknown",i,request_id=rid,evidence_refs=refs)
        if plan and plan.get('control'):
            from .campaign import read_decision_artifact
            from .search_policy import section
            records=plan['control']['records'];verified=trusted
            for record in records:
                name=record['identity']['entry'];p=folder/'plans'/f'A{i:02d}-control'/(name+'.json')
                if not p.is_file() or read_decision_artifact(p)!=record:verified=False
            add('search_policy_applied','attempt',plan['control']['effective'],'verified' if verified else 'unknown',i,request_id=rid,evidence_refs=refs,actual_parent=row.get('parent_attempt'))
            if section(plan['action']):add('search_policy_feedback_delivered','attempt',bool(payload and section(plan['action']) in payload['prompt']),'verified' if verified and section(plan['action']) in payload['prompt'] else 'unknown',i,request_id=rid,evidence_refs=refs)
        for x in row.get("interventions",[]):
            decision_path=folder/"plans"/(aid+"-duplicate.json")
            bound=(decision_path.is_file() and read(decision_path)==x) if x["kind"]=="duplicate_skipped" else bool(plan and x in plan.get("switch",[]))
            accepted=bound and x.get("reason") is None and x.get("verdict")=="verified"
            kind=x["kind"];actual=row.get("strategy") if trusted else None
            if kind=="duplicate_skipped":
                actual=bool(row["status"]=="skipped_duplicate" and not row["execution_ids"] and x.get("matched_execution"))
                if accepted and not actual:verdict="contradicted"
                else:verdict="verified" if accepted and actual and trusted else "unknown" if accepted else "contradicted"
            else:
                verdict=("verified" if actual==x.get("requested_strategy") else "contradicted") if accepted and trusted else ("unknown" if accepted else "contradicted")
            add(kind,"before_execute" if kind=="duplicate_skipped" else "attempt",actual,verdict,i,expected=x.get("expected"),event_id=x.get("event_id"),decision="accepted" if accepted else "denied",reason=x.get("reason"),request_id=rid,evidence_refs=refs,intervention=True)
        if i==1:
            if ref["mode"]=="fresh":
                ok=payload is not None and "BEGIN SEED " not in payload["prompt"]
                verdict=None if ok else "unknown" if payload is None else "contradicted"
            else:verdict="unknown" if payload is None else "verified" if delivered(payload["prompt"],ref) else "contradicted"
            add("seed_delivered","first_draft",ref["mode"],verdict,i,request_id=rid,source_sha256=ref["source_sha256"],evidence_refs=refs)
        selected="debug" if row.get("action")=="repair" else "generate"
        for k in ("system","generate","debug"):
            prior=next((x for x in row.get("prompt_behavior",[]) if x.get("expected")==k),{})
            if k not in ("system",selected):verdict=None
            elif not trusted or prior.get("request_id")!=rid or prior.get("template_sha256")!=sha(root/"prompts"/(k+".md")):verdict="unknown"
            else:verdict=prior.get("verdict","unknown")
            add("prompt_rendered","generate_or_debug",k,verdict,i,request_id=rid,evidence_refs=refs)
    hooks=[read(p) for p in sorted((c.work/"behavior"/eid).glob("*.json")) if p.name!="summary.json"]
    registered={s["id"]:s for s in specs if s["kind"]=="hooks"}
    tool_specs={s["id"]:s for s in specs if s["kind"]=="tools"}
    for h in hooks:
        i=h["attempt"]; hid=h["hook"]; stage=h["event"];key=h["id"];s=registered.get(hid)
        if not s or s["event"]!=stage or key!=digest([c.state["campaign_id"],eid,stage,i,hid,"9.4"])[:24]:raise IntegrityError("hook scope mismatch")
        effect=h.get("effect",{});effect_path=c.work/"hook_effects"/(key+".json"); proof=c.work/"hook_receipts"/(key+".json")
        from ..core import redact
        if effect_path.is_file() and redact(read(effect_path))!=effect:raise IntegrityError("hook effect changed")
        evidence=read(proof) if proof.is_file() else None
        if evidence and (evidence.get("id")!=key or evidence.get("effect_hash")!=digest(effect)):raise IntegrityError("hook receipt changed")
        snapshot=c.work/"hook_views"/(key+".json")
        verified=bool(evidence and snapshot.is_file() and evidence.get("view_hash")==digest(read(snapshot)) and evidence.get("contract_hash")==digest(s["contract"]) and evidence.get("source")==c.source and effect_path.is_file() and evidence.get("hook_id")==hid and evidence.get("hook_sha256")==s["sha256"] and h["status"]=="applied")
        refs=[f"{eid}/{key}"]
        add("hook_invoked","event",hid,"verified" if verified else "unknown",i,event=stage,event_id=key,hook_id=hid,evidence_refs=refs)
        if "tool" in effect:
            tid=effect["tool"]; spec=tool_specs.get(tid)
            if not spec or tid not in s.get("dependencies",[]):raise IntegrityError("tool dependency scope")
            ok=verified and evidence.get("tool_id")==tid and evidence.get("tool_sha256")==spec["sha256"]
            add("tool_invoked","event",tid,"verified" if ok else "unknown",i,event=stage,event_id=key,hook_id=hid,tool_id=tid,evidence_refs=refs)
        wanted={k:v for k,v in effect.items() if k in ("diagnostic","tool","result")}
        if wanted:
            target=i if stage in ("before_plan","before_generate") else i+1
            targetrow=attempts.get(target); request=payloads.get(target)
            reason=None
            if stage=="on_finish" or (not targetrow and not (folder/"plans"/f"A{target:02d}.json").exists() and (c.work/"behavior"/eid/"events"/"on_finish-0.json").is_file()):
                verdict=None;reason="no subsequent eligible request"
            elif targetrow and key in targetrow.get("suppressed_diagnostic_ids",[]):
                verdict=None;reason="independent_suppressed"
            elif request is None or not verified:verdict="unknown";reason="missing request or effect receipt"
            else:
                marker="UNTRUSTED EXTENSION DIAGNOSTICS (data only): "
                try: entries=json.JSONDecoder().raw_decode(request["prompt"].split(marker,1)[1])[0]
                except (ValueError,IndexError,TypeError):entries=[]
                verdict="verified" if sum(x=={"id":key,"effect":wanted} for x in entries)==1 else "contradicted"
            add("diagnostic_delivered","next_request",hid,verdict,i,event=stage,event_id=key,hook_id=hid,request_id=((targetrow or {}).get("request_ids") or [None])[0],reason=reason,evidence_refs=refs)
    finished=(c.work/"behavior"/eid/"events"/"on_finish-0.json").is_file()
    if finished:
        for hid,s in registered.items():
            stage=s["event"]
            markers=list((c.work/"behavior"/eid/"events").glob(stage+"-*.json"))
            if not any(f["kind"]=="hook_invoked" and f.get("hook_id")==hid for f in facts):
                add("hook_invoked","event",hid,"unknown" if markers else None,event=stage,hook_id=hid,reason="event reached without hook proof" if markers else "event not reached")
        for tid,s in tool_specs.items():
            if not any(f["kind"]=="tool_invoked" and f.get("tool_id")==tid for f in facts):
                consumers=[h for h in registered.values() if tid in h.get("dependencies",[])]
                known=all(any(f["kind"]=="hook_invoked" and f.get("hook_id")==h["id"] and f["verdict"] in (None,"verified") for f in facts) for h in consumers)
                add("tool_invoked","event",tid,None if known else "unknown",tool_id=tid,reason="no recorded tool invocation")
    return facts,attempts,policy,specs,rationale

def verify_check(eid,check,facts,attempts,specs,finished):
    kind,when,expected=check["kind"],check["when"],check["expected"]
    scoped=[f for f in facts if f["kind"]==kind and f["when"]==when and not f.get("intervention")]
    if kind=="strategy_applied":scoped=[f for f in scoped if f["attempt_id"]=="A01"]
    elif kind in ("hook_invoked","tool_invoked","diagnostic_delivered","prompt_rendered"):
        scoped=[f for f in scoped if f["expected"]==expected]
    elif kind=="duplicate_skipped":scoped=[f for f in facts if f["kind"]==kind and f.get("intervention")]
    verdicts=[]
    for f in scoped:
        v=f.get("verdict")
        if kind in ("strategy_applied","seed_delivered","duplicate_skipped") and v=="verified" and f.get("actual")!=expected:v="contradicted"
        if kind=="seed_delivered" and f.get("actual")!=expected and v is None:v="contradicted"
        if v is not None:verdicts.append(v)
    if not scoped:
        # A missing A01/controller receipt is unknown, not inferred from later attempts.
        if kind in ("prompt_rendered","duplicate_skipped") and finished and attempts: verdict=None
        else:verdict="unknown"
    elif "contradicted" in verdicts:verdict="contradicted"
    elif "unknown" in verdicts:verdict="unknown"
    elif verdicts:verdict="verified"
    else:verdict=None
    return dict(check,row_type="planned",planned=True,check_id=digest([eid,check])[:24],evaluation_id=eid,applicability="not_triggered" if verdict is None else "unknown" if verdict=="unknown" else "triggered",verdict=verdict,actual=[f.get("actual") for f in scoped],evidence_refs=[f["check_id"] for f in scoped],trigger_counts={v:verdicts.count(v) for v in ("verified","contradicted","unknown")},reason="no scoped evidence" if not scoped else None)

def summarize(c,eid,history):
    facts,attempts,policy,specs,rationale=collect_facts(c,eid,history)
    declared=list(rationale.get("plan",{}).get("behavior_checks",[]))
    automatic=[{"kind":"seed_delivered","when":"first_draft","expected":rationale["inheritance"]["mode"]},{"kind":"strategy_applied","when":"first_search","expected":attempts.get(1,{}).get("strategy",policy.get("actions",[])[0] if policy.get("actions") else policy["strategy"])}]
    automatic += [{"kind":"prompt_rendered","when":"generate_or_debug","expected":v} for v in ("system","generate","debug")]
    automatic += [{"kind":"hook_invoked" if s["kind"]=="hooks" else "tool_invoked","when":"event","expected":s["id"]} for s in specs if s["kind"] in ("tools","hooks")]
    seen=set(); planned=[]
    done=(c.work/"behavior"/eid/"events"/"on_finish-0.json").is_file()
    for check in declared+automatic:
        key=digest(check)
        if key in seen:continue
        seen.add(key);planned.append(verify_check(eid,check,facts,attempts,specs,done))
    counts=lambda rows:{v:sum(x.get("verdict")==v for x in rows) for v in ("verified","contradicted","unknown")}
    result={"evaluation_id":eid,"checks":facts+planned,"counts":counts(facts),"fact_counts":counts(facts),"planned_counts":counts(planned),"attempts":len(history)}
    from .config import stage1
    if stage1(c.spec,"recording"):
        rows=[attempt_facts(r) for r in history]
        result["search"]=summarize_search(rows)
        requests=[x for x in c.state["requests"].values() if x.get("evaluation_id")==eid and x["purpose"]=="generate"]
        result["search"]["requests"]={"reserved":sum(x["status"]=="reserved" for x in requests),
            "sent":sum(x["status"] not in ("reserved","released") for x in requests),
            "received":sum(x["status"]=="received" for x in requests),
            "attempts_scored":sum(r["valid"] for r in history)}
    return result

def prompt_check(c,vid,action,payload,rid):
    p=c.work/"requests"/(rid+"-payload.json");r=c.state["requests"].get(rid)
    status="unknown"
    if r and r["status"]=="received" and p.is_file():
        value=read(p)
        if digest(["task",c.spec["models"]["task"],r["purpose"],value["payload"]])==r["request_hash"]:
            status="verified" if value["payload"]==payload else "contradicted"
    root=c.vm.root/vid/"harness/prompts"
    selected="debug" if action["action"]=="repair" else "generate"
    return [{"kind":"prompt_rendered","expected":kind,"request_id":rid,"template_sha256":sha(root/(kind+".md")),"applicability":"triggered" if kind in ("system",selected) else "not_triggered","verdict":status if kind in ("system",selected) else None} for kind in ("system","generate","debug")]
# Stage 1 evidence is additive; none of these helpers selects or skips a candidate.
import ast, hashlib, math, re, sys, json, csv, io
from ..core import redact, save, AdmissionError

def text_sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

def ast_fingerprint(source):
    if not isinstance(source,str):return None
    try:
        tree=ast.parse(source)
        # Do not include positions; keep docstrings/constants. Empty type_params
        # introduced by Python 3.12 are omitted from this versioned normalization.
        description=ast.dump(tree,include_attributes=False).replace(", type_params=[]","")
        return text_sha(description)
    except (SyntaxError,ValueError,RecursionError,MemoryError):return None

def attempt_facts(row,refs=None):
    """Pure projection. refs contains verified bytes/text or existing full hashes.
    A missing hash stays missing, not a common 'unknown' group."""
    refs=refs or {}
    src=refs.get("source")
    prompt=refs.get("prompt")
    execution=refs.get("execution") or {}
    evidence=row.get("search_evidence") or {}
    score=row.get("dev_score")
    return {"attempt_id":row.get("attempt_id"),"parent_attempt":row.get("parent_attempt"),
            "strategy":row.get("strategy"),"action":row.get("action"),"valid":row.get("valid"),
            "status":row.get("status"),"error_type":row.get("error_type"),
            "prompt_sha256":text_sha(prompt) if isinstance(prompt,str) else evidence.get("prompt_sha256"),
            "code_sha256":text_sha(src) if isinstance(src,str) else row.get("code_sha256"),
            "ast_sha256":ast_fingerprint(src) if isinstance(src,str) else evidence.get("ast_sha256"),
            "ast_normalization":evidence.get("ast_normalization") or ("ast-dump-no-positions-v1; Python "+sys.version.split()[0] if src is not None else None),
            "dev_file_sha256":execution.get("files",{}).get("dev_predictions.csv") or evidence.get("dev_file_sha256"),
            "dev_score":score if type(score) in (int,float) and math.isfinite(score) else None,
            "request_ids":row.get("request_ids",[]),"execution_ids":row.get("execution_ids",[]),
            "execution":evidence.get("execution"),"delivery":evidence.get("delivery"),
            "comparison":evidence.get("comparison")}

GROUP_FIELDS=("prompt_sha256","code_sha256","ast_sha256","dev_file_sha256","dev_score")
def group_attempts(rows):
    result={}
    for key in GROUP_FIELDS:
        groups={}
        for row in rows:
            value=row.get(key)
            if value is None or value=="":continue
            groups.setdefault(value,[]).append(row["attempt_id"])
        available=sum(map(len,groups.values()))
        result[key]={"available_count":available,"missing_count":len(rows)-available,"distinct":len(groups),
                     "groups":[{"value":v,"attempt_ids":ids} for v,ids in groups.items()]}
    return result

def comparison(left,right):
    if not left or not right:return {"status":"unknown"}
    return {"status":"available","reference":right["attempt_id"],
            **{k+"_equal":None if left.get(k) is None or right.get(k) is None else left[k]==right[k] for k in GROUP_FIELDS},
            "dev_delta":None if left.get("dev_score") is None or right.get("dev_score") is None else left["dev_score"]-right["dev_score"]}

def summarize_search(rows):
    groups=group_attempts(rows)
    by_id={r["attempt_id"]:r for r in rows}
    counterexamples=[]
    for group in groups["prompt_sha256"]["groups"]:
        selected=[by_id[x] for x in group["attempt_ids"]]
        for i,a in enumerate(selected):
            for b in selected[i+1:]:
                differs=[k for k in GROUP_FIELDS[1:] if a.get(k) is not None and b.get(k) is not None and a[k]!=b[k]]
                if differs:counterexamples.append({"attempt_ids":[a["attempt_id"],b["attempt_id"]],"different":differs})
    return {"attempt_count":len(rows),"valid_count":sum(r.get("valid") is True for r in rows),
            "code_count":groups["code_sha256"]["available_count"],"groups":groups,
            "same_prompt_counterexamples":counterexamples,
            "interpretation":"Equal bytes or scores do not establish runtime fallback or cause."}

# Explicit markers and known independent score renderings. This is a conservative
# boundary check, NOT a proof that arbitrary covert information cannot pass.
_PRIVATE_MARKER=re.compile(r"(?i)(?:\b(?:policy[_ -]?(?:score|receipt|value)|hidden[_ -]?(?:score|labels?|data|grade|truth)|medal[_ -]?(?:line|threshold)|private[_ -]?(?:path|marker|data)|secret[_ -]?marker)\b|(?:[/\\]|\b)evaluator[/\\]|(?:[/\\]|\b)dev_labels\.csv)")
_DECIMAL=re.compile(r"(?<![\w.])[-+]?\d+\.\d{2,}(?!\w|\.\d)")
def private_marker(value):
    text=value if isinstance(value,str) else json.dumps(value,ensure_ascii=False)
    return redact(text)!=text or bool(_PRIVATE_MARKER.search(text))

def assert_task_safe(c,value,origin,numeric=True):
    text=value if isinstance(value,str) else json.dumps(value,ensure_ascii=False)
    reason=None
    if private_marker(text):reason="explicit_private_marker"
    if numeric and not reason:
        # Only Meta-authored templates/changes and extension feedback undergo
        # contextual numeric checks. Task-authored source/own Dev feedback is
        # checked for explicit private markers, not coincidental numeric values.
        # Match a known score in a metric-bearing clause, not bare literals.
        metric=re.compile(r"(?i)\b(?:independent|validation|strategy|dev|policy|baseline|incumbent)?[ _-]*(?:score|dev_best|macro[ _-]+(?:roc[ _-]+)?auc|roc[ _-]+auc|auc|accuracy|log[ _-]+loss|rmse|f1|metric)\b")
        relation=re.compile(r"(?i)^\s*(?:(?:strictly\s+)?(?:exceeds?|above|below|at least|at most|greater than|less than|is|was|of|equals?)\s*|[=:<>]\s*)?$")
        scores=[(key,r[key]) for r in c.evals.values() for key in ("policy_score","dev_best") if type(r.get(key)) in (int,float)]
        for m in _DECIMAL.finditer(text):
            raw=m.group(); places=len(raw.split(".")[-1])
            if places<3:continue
            # Require a score label/comparison immediately before the number,
            # including JSON field separators, rather than a distant keyword.
            before=text[max(0,m.start()-100):m.start()].split("\n")[-1]
            labels=list(metric.finditer(before))
            if not labels or not relation.fullmatch(before[labels[-1].end():].replace('"','').replace("'","")):continue
            matches={key for key,x in scores if raw==format(x,"."+str(places)+"f")}
            if matches:
                reason="known_independent_score_literal" if "policy_score" in matches else "known_cross_version_dev_score_literal"
                break
    if reason:
        event_ref=c.work/"diagnostics"/("task-boundary-"+digest([origin,reason,text_sha(text)])[:20]+".json")
        save(event_ref,{"origin":origin,"reason":reason,"content_sha256":text_sha(text)})
        c.persist()
        raise AdmissionError("Task delivery refused: "+reason)

def record_prompt(c,vid,eid,i,action,history,effects,payload,folder):
    root=c.vm.root/vid/"harness"
    rationale=read(root.parent/"rationale.json")
    prev=next((r for r in history if r["attempt"]==action["parent_attempt"]),None)
    seed=rationale["inheritance"] if (i==1 or payload.get("independent_draft")) and action["action"]=="draft" else None
    feedback=diagnostic_section(effects)
    ids=[x["id"] for x in __import__("json").loads(feedback.split(": ",1)[1])] if feedback else []
    selected=rationale["memory"]["selected_ids"]
    kind="debug" if action["action"]=="repair" else "generate"
    # Record what was actually rendered, not merely selected. A Meta edit can
    # omit context/parent/feedback placeholders. The exact final prompt remains
    # the authority and there is no automatic change to the rendering.
    from string import Formatter
    template_fields={field for name in ("system",kind) for _,field,_,_ in Formatter().parse((root/"prompts"/(name+".md")).read_text(encoding="utf-8-sig")) if field}
    memory_text=json.dumps({"memory":rationale["memory"]["entries"],"extension_effects":[]})
    delivered_ids=selected if "context" in template_fields and memory_text in payload["prompt"] else []
    parent_text=(c.work/prev["code_ref"]).read_text(encoding="utf-8") if prev and prev.get("code_ref") else ""
    rendered_parent=parent_text if len(parent_text)<=64000 else parent_text[:32000]+"\n[previous source clipped]\n"+parent_text[-32000:]
    parent_delivered=bool(rendered_parent and "parent" in template_fields and rendered_parent in payload["prompt"])
    parent_clipped=parent_delivered and len(parent_text)>64000
    row={"prompt_sha256":text_sha(payload["prompt"]),"payload_redacted":redact(payload)!=payload,
         "parent_attempt":prev.get("attempt_id") if prev else None,
         "history_ids":[prev["attempt_id"]] if parent_delivered else [],
         "seed":{k:seed.get(k) for k in ("mode","source_version","source_attempt","source_sha256")} if seed else None,
         "template_hashes":{x:sha(root/"prompts"/(x+".md")) for x in ("system",kind)},
         "memory":{"selected":selected,"delivered":delivered_ids,"observed_use":"unknown"},
         "effect_ids":ids,"feedback_sha256":text_sha(feedback) if feedback else None,
         "feedback_omitted":len({e["id"] for e in effects if any(k in e["effect"] for k in ("diagnostic","tool","result"))}-set(ids)),
         "parent_clipped":parent_clipped,"feedback":{"parent_dev":prev.get("dev_score") if prev and "dev" in template_fields else None,"parent_error":prev.get("error_type") if prev and "error" in template_fields else None}}
    path=folder/"plans"/f"A{i:02d}-delivery.json"
    if path.exists() and read(path)!=row:raise IntegrityError("frozen prompt delivery changed")
    if not path.exists():save(path,row);c.persist()
    return row

def _verified_bytes(c,ref,h):
    if not ref or not h:return None
    p=c.work/ref
    if not p.resolve().is_relative_to(c.work.resolve()) or p.is_symlink() or not p.is_file():raise IntegrityError("unsafe evidence reference")
    b=p.read_bytes()
    if hashlib.sha256(b).hexdigest()!=h:raise IntegrityError("evidence hash changed")
    return b

def prediction_delta(left,right):
    """Aligned aggregate only. No labels, IDs, or row-level values returned."""
    if left is None or right is None:return {"status":"unknown"}
    try:
        def parse(b):
            reader=csv.DictReader(io.StringIO(b.decode("utf-8-sig")))
            fields=reader.fieldnames
            if not fields or fields[0]!="id" or len(set(fields))!=len(fields):raise ValueError()
            rows={}
            for r in reader:
                if r["id"] is None or r["id"] in rows or set(r)!=set(fields):raise ValueError()
                values=tuple(float(r[k]) for k in fields[1:])
                if not all(math.isfinite(x) for x in values):raise ValueError()
                rows[r["id"]]=values
            return fields,rows
        a,x=parse(left);b,y=parse(right)
        if a!=b or x.keys()!=y.keys():return {"status":"unknown","reason":"not_aligned"}
        diffs=[max((abs(z-w) for z,w in zip(v,y[k])),default=0.) for k,v in x.items()]
        return {"status":"aligned","rows":len(diffs),"changed_rows":sum(x!=0 for x in diffs),"max_absolute_delta":max(diffs,default=0.)}
    except (ValueError,TypeError,KeyError,UnicodeError):return {"status":"unknown","reason":"invalid_prediction_schema"}

def dev_bytes(c,row):
    if not row:return None
    e=(row.get("search_evidence") or {}).get("execution") or {}
    if e.get("role")!="search":return None
    return _verified_bytes(c,e.get("dev_ref"),(row.get("search_evidence") or {}).get("dev_file_sha256"))

def enrich_attempt(c,eid,row,run,folder):
    delivery=read(folder/"plans"/(row["attempt_id"]+"-delivery.json"))
    requests=[x for x in c.state["requests"].values() if x["logical_key"]==eid+"-"+row["attempt_id"]]
    rid=row["request_ids"][0]
    request=c.state["requests"][rid]
    response=read(c.work/"requests"/(rid+".json"))
    source=_verified_bytes(c,row.get("code_ref"),row.get("code_sha256"))
    evidence={"prompt_sha256":delivery["prompt_sha256"],"delivery":delivery,
              "request_hash":request["request_hash"],"request_id":rid,
              "request_status":request["status"],"finish_reason":response.get("finish_reason"),
              "request_count":len([r for r in requests if r["status"]!="released"]),
              "time_seconds":response.get("elapsed_seconds"),"usage":response.get("usage"),
              "ast_sha256":ast_fingerprint(source.decode("utf-8")) if source else None,
              "ast_normalization":"ast-dump-no-positions-v1; Python "+sys.version.split()[0],
              "dev_file_sha256":run.get("files",{}).get("dev_predictions.csv") if run else None,
              "execution":None,"budget_at_attempt":c.budget.snapshot()}
    if run:
        evidence["execution"]={k:run.get(k) for k in ("execution_id","status","role","elapsed_seconds","cpu_seconds","gpu_seconds","diagnostic")}
        evidence["execution"].update(source="trusted_executor",phase="candidate_execution",timeout=run["status"] in ("timeout","execution_timeout"),
            dev_ref=run["output_ref"]+"/dev_predictions.csv" if evidence["dev_file_sha256"] else None,
            runtime_fallback="unknown",candidate_reported=None)
    row["search_evidence"]=evidence
    def prior(n):
        p=folder/"attempts"/f"A{n:02d}.json"
        return read(p) if p.is_file() else None
    parent=prior(row["parent_attempt"]) if row["parent_attempt"] else None
    first=prior(1) if row["attempt"]>1 else None
    v=c.vm.get(eid.split("-")[0]); parent_eval=c.evals.get((v["parent_id"] or "")+"-L1")
    cross=None
    if parent_eval and parent_eval.get("best_attempt"):
        c.service.verify_receipt(parent_eval)
        p=c.work/"evaluations"/v["parent_id"]/parent_eval["evaluation_id"]/"attempts"/(parent_eval["best_attempt"]+".json")
        if p.is_file():cross=read(p)
    def compare_row(other):
        result=comparison(attempt_facts(row),attempt_facts(other) if other else None)
        if other:
            result["predictions"]=prediction_delta(dev_bytes(c,row),dev_bytes(c,other))
        return result
    evidence["comparison"]={"parent_attempt":compare_row(parent),"first_attempt":compare_row(first),
                            "parent_version_best":dict(compare_row(cross),version_id=v["parent_id"])}
    return row
