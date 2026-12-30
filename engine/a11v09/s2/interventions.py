"""Controller-only, bounded interventions; no generated code controls budgets."""
from ..core import digest,read,sha
ALLOWED=("greedy","tree","independent")
def strategy_decision(configured,effects,protected=False):
    selected=configured; records=[];accepted=False
    for entry in sorted(effects,key=lambda e:(e["priority"],e["hook"])):
        effect=entry["effect"]
        if "switch_strategy" not in effect and "suggested_strategy" not in effect:continue
        requested=effect.get("switch_strategy",effect.get("suggested_strategy"))
        if requested=="" and "switch_strategy" in effect:continue
        reason=None
        if "switch_strategy" not in effect:reason="legacy_advice_only"
        elif entry["event"]!="before_plan":reason="wrong_event"
        elif protected or configured=="oneshot":reason="protected_strategy"
        elif requested not in ALLOWED:reason="invalid_strategy"
        elif accepted:reason="conflict"
        elif requested==configured:reason="already_configured"
        else:selected=requested;accepted=True
        records.append({"kind":"strategy_applied","event_id":entry["id"],"configured_strategy":configured,"requested_strategy":requested,"effective_strategy":selected,"expected":requested,"applicability":"triggered","verdict":"verified" if reason is None else None,"reason":reason})
    return selected,records

def duplicate_decision(c,eid,row,history,effects):
    candidates=[e for e in effects if e["effect"].get("skip_duplicate") is True]
    if not candidates:return None
    record={"kind":"duplicate_skipped","event_id":candidates[0]["id"],"expected":True,"applicability":"triggered","verdict":None,"reason":None,"matched_attempt":None}
    if candidates[0]["event"]!="before_execute":return dict(record,reason="wrong_event")
    if not c.offline:return dict(record,reason="determinism_unknown")
    from .task import fixture_code
    if not row.get("code_ref"):return dict(record,reason="missing_candidate")
    path=c.work/row["code_ref"]; code=path.read_text(encoding="utf8")
    if not any(code.strip()==fixture_code(i).strip() for i in range(1,6)):return dict(record,reason="determinism_unknown")
    for old in history:
        if not old["valid"] or old.get("code_sha256")!=row["code_sha256"]:continue
        idx=c.work/"execution_index"/(digest([eid,"L1","search",row["code_sha256"],old["attempt"]])+".json")
        if not idx.is_file():continue
        r=read(idx)
        receipt=c.work/"executions"/r["execution_id"]/"receipt.json"
        if r["status"]!="executed" or r["role"]!="search" or r["execution_id"] not in old["execution_ids"] or not receipt.is_file() or read(receipt)!=r:continue
        if any(not (c.work/r["output_ref"]/n).is_file() or sha(c.work/r["output_ref"]/n)!=h for n,h in r["files"].items()):continue
        return dict(record,matched_attempt=old["attempt_id"],matched_execution=r["execution_id"],match_identity=digest([c.state["identity"],eid,row["code_sha256"],old["attempt"]]),verdict="verified")
    return dict(record,reason="no_successful_exact_match")
