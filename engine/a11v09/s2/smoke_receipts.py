"""Receipt-only verification; does not use the model gateway."""
from ..core import read,sha,digest,IntegrityError

def verify_smoke(c):
    missing=[]
    if c.offline: return {"status":"blocked","missing":["offline fixture is not real smoke"]}
    if c.state["status"]!="sealed": missing.append("campaign not sealed")
    if c.state.get("provider_identity_changed"):missing.append("provider identity changed")
    for role,cfg in c.spec["models"].items():
        if c.state.get("provider_identity",{}).get(role,{}).get("returned_model")!=cfg["model"]:missing.append("unverified role model: "+role)
        rows=[r for r in c.state["requests"].values() if r["role"]==role and r["status"]=="received"]
        if not rows:missing.append("no role receipt: "+role)
        for row in rows:
            path=c.work/"requests"/(row["request_id"]+".json")
            response=read(path);h=sha(path)
            checked=c.state.get("provider_identity_checks",{}).get(row["request_id"],{})
            if h!=row.get("response_hash") or checked.get("response_hash")!=h or checked.get("role")!=role:
                raise IntegrityError("unchecked role model receipt")
            if response.get("profile")!=cfg["profile"] or response.get("returned_model")!=cfg["model"] or response.get("source")!="real":raise IntegrityError("wrong role model receipt")
    for vid in c.vm.list(): c.vm.get(vid)
    for row in c.evals.values(): c.service.verify_receipt(row)
    if not c.eligible("V000"): missing.append("valid V000 L1")
    if c.evals.get("V000-L2",{}).get("status")!="done": missing.append("valid V000 L2")
    valid=[]
    for vid in c.vm.list():
        if vid=="V000" or not c.eligible(vid):continue
        v=c.vm.get(vid); rationale=read(c.vm.root/vid/"rationale.json"); plan=rationale.get("plan",{})
        did=plan.get("decision_id")
        if v["author_type"]!="meta" or not did:continue
        folder=c.work/"decisions"/did
        if not (folder/"plan.json").exists() or read(folder/"plan.json")!=plan:continue
        context=read(folder/"context.json")
        if context["state_hash"]!=plan["state_hash"]:continue
        receipts=[]
        for r in c.state["requests"].values():
            if r["logical_key"].startswith(did+"-") and r["status"]=="received":
                path=c.work/"requests"/(r["request_id"]+".json")
                if sha(path)!=r["response_hash"]:raise IntegrityError("response hash mismatch")
                response=read(path)
                if response["source"]=="real":receipts.append(r)
        if not {"analysis","implementation"}<={r["purpose"] for r in receipts}:continue
        task=[r for r in c.state["requests"].values() if r["evaluation_id"]==vid+"-L1" and r["status"]=="received"]
        if not task or any(read(c.work/"requests"/(r["request_id"]+".json"))["source"]!="real" for r in task):continue
        valid.append((vid,v["behavior_hash"],plan))
    if len({x[1] for x in valid})<2:missing.append("two distinct real Meta children")
    elif not any(any(e.startswith(first[0]+"-") for e in second[2]["event_ids"]) for i,first in enumerate(valid) for second in valid[i+1:]):missing.append("second child feedback chain")
    if c.valid_children()<2:missing.append("two valid L2 children")
    if not (c.work/"sealed/selection.json").exists():missing.append("seal")
    preflight=read(c.work/"preflight.json") if (c.work/"preflight.json").exists() else {}
    if preflight.get("source")!="real" or preflight.get("status")!="ready":missing.append("real preflight")
    return {"status":"passed" if not missing else "incomplete","valid_children":[x[0] for x in valid],"missing":missing,"official_grade":"separate"}
