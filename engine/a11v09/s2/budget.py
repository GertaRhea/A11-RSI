import time
from ..core import BudgetExhausted, RestoreConflict, IntegrityError, save

from .config import bucket_limits,stage1,derive_requirements,reflection_enabled

PURPOSE_BUCKET={
    "analysis":"meta_base","implementation":"meta_base","repair":"meta_base",
    "campaign_reflection":"meta_base","meta_explore":"meta_explore",
    "generate":"task_solve","task_reflection":"task_reflect",
}
def request_bucket(role,purpose):
    # Historic fixture-only test purpose; real protocol aliases above.
    bucket=PURPOSE_BUCKET.get(purpose,{"meta":"meta_base","task":"task_solve"}.get(role) if purpose=="test" else None)
    if not bucket or not bucket.startswith(role+"_"):raise IntegrityError("invalid role/purpose")
    return bucket

def remaining(view,bucket):
    return view.get("by_bucket",{}).get(bucket,{}).get("remaining",view["remaining"][bucket.split("_")[0]])

class BudgetLedger:
    """Campaign checkpoint is the sole authoritative ledger."""
    def __init__(self, controller):
        self.c=controller

    @property
    def state(self): return self.c.state
    def snapshot(self):
        rows=list(self.state["requests"].values())
        counts={r:sum(x["role"]==r and x["status"]!="released" for x in rows) for r in ("meta","task")}
        counts["total"]=counts["meta"]+counts["task"]
        limits=self.c.spec["limits"]["calls"]
        result={"used":counts,"remaining":{k:limits[k]-counts[k] for k in counts},
                "slots":len(self.state["slots"]),"remaining_seconds":self.remaining_time(),
                "unknown":[x["request_id"] for x in rows if x["status"] in ("sending","unknown")]}
        buckets=bucket_limits(self.c.spec)
        if buckets:
            used={k:0 for k in buckets}
            for x in rows:
                key=request_bucket(x["role"],x["purpose"])
                if x.get("bucket",key)!=key:raise IntegrityError("request bucket mismatch")
                if x["status"]!="released":used[key]+=1
            result["by_bucket"]={k:{"limit":n,"used":used[k],"remaining":n-used[k]} for k,n in buckets.items()}
        return result

    def remaining_time(self):
        now=self.c.clock()
        now=max(now,self.state["last_clock"])
        return max(0,self.state["deadline"]-now)

    def reserve(self, role, purpose, logical_key, request_hash, evaluation=None):
        if role not in ("meta","task"): raise IntegrityError("unknown role")
        buckets=bucket_limits(self.c.spec)
        bucket=request_bucket(role,purpose) if buckets else None
        retry_of=None
        for row in self.state["requests"].values():
            if row["logical_key"]==logical_key and row["status"]=="retry_authorized":
                if (row["role"],row["purpose"],row["request_hash"],row["evaluation_id"])!=(role,purpose,request_hash,evaluation): raise RestoreConflict("retry request conflict")
                retry_of=row["request_id"]
            elif row["logical_key"]==logical_key and row["status"]!="released":
                if (row["role"],row["purpose"],row["request_hash"],row["evaluation_id"])!=(role,purpose,request_hash,evaluation): raise RestoreConflict("logical request conflict")
                return row
        view=self.snapshot()
        if view["unknown"]: raise RestoreConflict("unknown send requires reconciliation")
        if min(view["remaining"][role],view["remaining"]["total"],view["remaining_seconds"])<=0: raise BudgetExhausted("request budget exhausted")
        if buckets:
            if remaining(view,bucket)<=0:raise BudgetExhausted("bucket exhausted: "+bucket)
            if bucket=="meta_base" and purpose!="campaign_reflection" and reflection_enabled(self.c.spec,"campaign") and remaining(view,bucket)<=1:
                raise BudgetExhausted("final reflection reserve")
            if purpose=="campaign_reflection" and (not reflection_enabled(self.c.spec,"campaign") or logical_key!="campaign-reflection" or not (self.c.work/"sealed/selection.json").is_file()):
                raise IntegrityError("campaign reflection requires sealed selection")
        if role=="task":
            if not evaluation or not evaluation.endswith("-L1"): raise IntegrityError("task calls require L1")
            if purpose=="task_reflection":
                if not buckets or not reflection_enabled(self.c.spec,"version") or evaluation not in self.c.evals or logical_key!=evaluation+"-reflection":
                    raise IntegrityError("reflection requires completed L1")
                if evaluation in self.state.get("reflections",{}):raise IntegrityError("reflection already finalized")
                if not self.c.evals[evaluation].get("total_candidates") and not any(x.get("evaluation_id")==evaluation and x["role"]=="task" and x["status"]!="released" for x in self.state["requests"].values()):
                    raise IntegrityError("no L1 search evidence")
            elif sum(x["evaluation_id"]==evaluation and x["status"]!="released" and x["purpose"]!="task_reflection" for x in self.state["requests"].values())>=self.c.spec["limits"]["L1"]["max_calls"]:
                raise BudgetExhausted("L1 calls exhausted")
        rid=f'R{len(self.state["requests"])+1:05d}'
        row={"request_id":rid,"logical_key":logical_key,"role":role,"purpose":purpose,
             "request_hash":request_hash,"evaluation_id":evaluation,"status":"reserved","retry_of":retry_of}
        if bucket:row["bucket"]=bucket
        self.state["requests"][rid]=row
        self.c.commit()
        return row

    def mark_sent(self,row):
        if row["status"]!="reserved": raise RestoreConflict("request already sent")
        if self.remaining_time()<=0: raise BudgetExhausted("deadline")
        row["status"]="sending"; self.c.commit()

    def settle(self,row,status,**fields):
        if row["status"]!="sending": raise RestoreConflict("not sending")
        row.update(status=status,**fields); self.c.commit()

    def reconcile(self,request_id,abandon=False,retry=False):
        row=self.state["requests"][request_id]
        if row["status"]=="reserved": row["status"]="released"
        elif row["status"] in ("sending","unknown","failed") and retry:
            if row.get("error_type")=="rate_limited" and self.c.clock()<row.get("retry_not_before",0): raise RestoreConflict("Retry-After not elapsed")
            row["status"]="retry_authorized"
        elif row["status"] in ("sending","unknown") and abandon: row["status"]="abandoned_unknown"
        else: raise RestoreConflict("reconciliation requires explicit abandon of unknown")
        self.c.commit()

    def claim_l1_slot(self,vid):
        if vid=="V000" or vid in self.state["slots"]: return
        if len(self.state["slots"])>=self.c.spec["evolution"]["max_l1_children"]: raise BudgetExhausted("L1 slots")
        self.state["slots"].append(vid); self.c.commit()

    def reserve_finish_capacity(self,valid_children,baseline_done):
        req=derive_requirements(self.c.spec)
        required=max(0,req["min_valid_l2_children"]-valid_children)+int(not baseline_done) if req["enable_l2"] else 0
        return required*self.c.spec["limits"]["L2"]["seconds"]+60

    def stop_reason(self):
        view=self.snapshot()
        if view["remaining_seconds"]<=0: return "deadline"
        if view["unknown"]: return "unknown_request"
        if remaining(view,"meta_base")<=int(bool(reflection_enabled(self.c.spec,"campaign"))) or not view["remaining"]["total"]: return "budget_exhausted"
        return None
