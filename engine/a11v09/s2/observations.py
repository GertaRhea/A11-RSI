"""Strict, bounded Task-side observations (current L1 only)."""
from ..core import read,sha,digest
from ..manual import check_value
from ..core import AdmissionError
FIELDS=("columns","train_rows","attempt_number","strategy","action","valid","dev_score","history","history_count","best_dev","best_dev_available","stale_valid","consecutive_failures","code_hash","code_bytes","code_available","run_status","run_elapsed_seconds","run_available","run_timeout","error_type","last_usage_available","last_input_tokens","last_output_tokens","last_finish_reason","remaining_calls","remaining_seconds","exception_type","exception_available","parent_code_hash","parent_code_available")
def build(c, history, i, strategy, action, stop, deadline, row=None, run=None,parent_attempt=None,evaluation_id=None):
    train,_=c.adapter.rows("L1","search")
    budget=c.budget.snapshot()
    from .budget import remaining
    per_eval=c.spec["limits"]["L1"]["max_calls"]-i+1-int(row is not None)
    if evaluation_id and "by_bucket" in budget:
        per_eval=c.spec["limits"]["L1"]["max_calls"]-sum(r.get("evaluation_id")==evaluation_id and r["purpose"]=="generate" and r["status"]!="released" for r in c.state["requests"].values())
    rows=[{k:r.get(k) for k in ("attempt","strategy","action","status","valid","dev_score","code_sha256")} for r in history[-5:]]
    last=history[-1] if history else None
    receipt={}
    if last and last.get("request_ids"):
        rid=last["request_ids"][-1]; p=c.work/"requests"/(rid+".json")
        if p.is_file() and sha(p)==c.state["requests"][rid].get("response_hash"):receipt=read(p)
    usage=receipt.get("usage") or {}
    code=c.work/row["code_ref"] if row and row.get("code_ref") else None
    v={"columns":len(train[0]),"train_rows":len(train),"attempt_number":i,"strategy":strategy,"action":action,
       "history":rows,"history_count":len(history),"best_dev":stop.best_raw,"best_dev_available":stop.best_raw is not None,
       "stale_valid":stop.stale_valid,"consecutive_failures":stop.consecutive_failures,
       "code_hash":sha(code) if code else None,"code_bytes":code.stat().st_size if code else None,"code_available":bool(code),
       "run_status":run["status"] if run else None,"run_elapsed_seconds":run["elapsed_seconds"] if run else None,
       "run_available":run is not None,"run_timeout":run["status"] in ("timeout","execution_timeout") if run else None,
       "error_type":row.get("error_type") if row else None,"last_usage_available":any(usage.get(k) is not None for k in ("input_tokens","output_tokens","reasoning_tokens")),
       "last_input_tokens":usage.get("input_tokens"),"last_output_tokens":usage.get("output_tokens"),"last_finish_reason":receipt.get("finish_reason"),
       "remaining_calls":max(0,min(per_eval,remaining(budget,"task_solve"),budget["remaining"]["total"])),
       "remaining_seconds":max(0,min(deadline-c.clock(),budget["remaining_seconds"]))}
    parent_attempt=row.get("parent_attempt",parent_attempt) if row else parent_attempt
    parent=next((r for r in history if r["attempt"]==parent_attempt and r.get("valid") and r.get("code_ref")),None)
    parent_hash=None
    if parent:
        p=c.work/parent["code_ref"]
        if p.is_file() and sha(p)==parent.get("code_sha256"):parent_hash=parent["code_sha256"]
    diagnostic=(run.get("diagnostic") or {}) if run else {}
    exception=diagnostic.get("exception_type")
    allowed={"ModuleNotFoundError","ImportError","SyntaxError","IndentationError","NameError","TypeError","ValueError","KeyError","IndexError","AttributeError","FileNotFoundError","PermissionError","MemoryError","RuntimeError","ZeroDivisionError","AssertionError","OverflowError"}
    if exception not in allowed:exception=None
    v.update(exception_type=exception,exception_available=exception is not None,parent_code_hash=parent_hash,parent_code_available=parent_hash is not None)
    if row:v.update(valid=row["valid"],dev_score=row["dev_score"])
    return v
def project(view,schema):
    if schema["type"]=="object":
        if not isinstance(view,dict) or not set(schema["properties"])<=set(view):raise AdmissionError("observation unavailable")
        value={k:project(view[k],v) for k,v in schema["properties"].items()}
    elif schema["type"]=="array":
        if not isinstance(view,list):raise AdmissionError("observation unavailable")
        value=[project(x,schema["items"]) for x in view]
    else:value=view
    check_value(value,schema)
    return value
