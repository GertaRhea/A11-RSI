"""Only the interrupted NET02 Spooky smoke may retain its legacy evidence ID."""
from ..core import RestoreConflict,read,sha,digest
from .config import ROOT,load_spec,check_resume_identity
TARGET="C93b5b6f119a44d78"
OLD="246f2e830106d57ae6b71dfe116f570a550038c8d0abe01a18bd738a6c78069f"
def require(ok,reason):
    if not ok:raise RestoreConflict("NET03: "+reason)
def scope(state,spec):
    require(state["campaign_id"]==TARGET and spec==load_spec(ROOT/"configs/s2/spooky.smoke.json"),"wrong run or protocol")
    require(state["identity"]["engine_hash"]==OLD,"unexpected old engine")
def verify_transition(c,identity):
    s=c.state;scope(s,c.spec)
    m=s["net03_transition"]
    require(m["from"]==OLD and m["to"]==identity["engine_hash"] and m["run"]==TARGET and m["deadline"]==s["deadline"],"migration metadata mismatch")
    require(m["to"]==read(ROOT.parent/"RELEASE_MANIFEST.json")["engine_hash"],"installation changed")
    check_resume_identity(s["identity"],dict(identity,engine_hash=OLD))
    require(len(m["receipts"])==19 and all(s["requests"][k]["response_hash"]==v and s["requests"][k]["status"]=="received" for k,v in m["receipts"].items()),"original ledger changed")
def check_source(w,s,spec):
    from collections import Counter
    scope(s,spec)
    require(s["status"]=="paused" and str(s.get("stop_reason")).startswith("clock rollback "),"not the paused clock incident")
    require(s["slots"]==["V001","V002"] and not s.get("pending_decision") and not s.get("provider_identity_changed"),"unexpected slots or unresolved decision")
    require(set(s["evaluations"])=={"V000-L1","V000-L2","V001-L1"} and all(x["status"]=="done" for x in s["evaluations"].values()),"check previous evaluation status")
    rows=s["requests"]
    require(Counter(r["role"] for r in rows.values())=={"task":15,"meta":4},"expected 15 Task + 4 Meta")
    require(len({r["logical_key"] for r in rows.values()})==19,"duplicate logical request")
    receipts={}
    for k,r in rows.items():
        require(k==r["request_id"] and r["status"]=="received","unsettled request")
        p=w/"requests"/(k+".json")
        require(sha(p)==r["response_hash"],"response hash mismatch")
        a=read(p);cfg=spec["models"][r["role"]]
        require(a["source"]=="real" and a["status"]=="received" and a["returned_model"]==cfg["model"] and a["requested_model"]==cfg["model"],"model or source mismatch")
        require(all(a[x]==r[x] for x in ("request_id","logical_key","request_hash","role","purpose")),"response identity")
        receipts[k]=r["response_hash"]
    return receipts
def interrupted_stage(w,s,now,exclude):
    folder=w/"evaluations/V002/V002-L1"
    cp=folder/"checkpoint.json"
    require(s["deadline"]>now,"original campaign deadline expired; no automatic reset")
    require(cp.is_file(),"missing V002-L1 checkpoint")
    rec=read(cp);old=rec["deadline"]
    require(rec["tier"]=="L1" and rec["version_id"]=="V002","wrong interrupted stage")
    claim=folder/"policy_claim.json"
    if claim.exists() and read(claim).get("scoring_started") and not (folder/"policy_receipt.json").exists():
        require((folder/"frozen.json").is_file(),"missing frozen code for scoring claim")
        key=digest(["V002-L1","L1","policy",read(folder/"frozen.json")["code_sha256"],"frozen"])
        require((w/"execution_index"/(key+".json")).is_file(),"policy outcome unknown, do not rescore")
    delta=max(0,now-s["last_clock"]) if exclude else 0
    new=min(s["deadline"],old+delta)
    audit={"old_l1":old,"new_l1":new,"excluded_seconds":delta,"intents":{}}
    from ..core import save
    if new!=old:
        rec["deadline"]=new;save(cp,rec)
    if delta:
        for p in (w/"execution_intents").glob("*.json"):
            if (w/"execution_index"/p.name).exists():continue
            # Only match an unfinished V002-L1 execution, never another version.
            ids=[digest(["V002-L1","L1","search",sha(q),int(q.stem[1:])]) for q in (folder/"attempts").glob("A*.py")]
            if (folder/"frozen.json").exists():
                ids.append(digest(["V002-L1","L1","policy",read(folder/"frozen.json")["code_sha256"],"frozen"]))
            if p.stem not in ids:continue
            r=read(p);audit["intents"][p.stem]=r["deadline"]
            r["deadline"]=min(new,r["deadline"]+delta);save(p,r)
    require(new>now or (folder/"policy_receipt.json").exists() or (folder/"evaluation.json").exists(),"L1 expired without a scoring receipt")
    return audit
