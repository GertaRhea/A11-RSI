"""One budgeted transport. Offline never falls through to network."""
import json, time, os, sys
from pathlib import Path
from ..core import digest, save, read, sha, redact, RestoreConflict, IntegrityError, event
from .config import ROOT, validate_models
from .openrouter_transport import call_openrouter, TransportError

# Legacy imports require their historical module root for pure helpers.
def legacy_path():
    path=str(ROOT/"legacy_v08")
    if path not in sys.path: sys.path.insert(0,path)

def normalize_usage(raw,profile=None):
    import math
    raw=raw if isinstance(raw,dict) else {}
    details=raw.get("completion_tokens_details")
    details=details if isinstance(details,dict) else {}
    prompt=raw.get("prompt_tokens_details")
    prompt=prompt if isinstance(prompt,dict) else {}
    def count(value):return value if type(value) is int and value>=0 else None
    cost=raw.get("cost") if profile=="openrouter" else None
    cost=cost if type(cost) in (int,float) and math.isfinite(cost) and cost>=0 else None
    return {"input_tokens":count(raw.get("prompt_tokens")),"output_tokens":count(raw.get("completion_tokens")),
            "reasoning_tokens":count(details.get("reasoning_tokens")),
            "cached_tokens":count(prompt.get("cached_tokens") if profile=="openrouter" else raw.get("prompt_cache_hit_tokens")),
            "uncached_tokens":count(raw.get("prompt_cache_miss_tokens")),"actual_cost":cost,"estimated_cost":None}

def wire_payload(payload):
    # Keep local attempt IDs for checkpoint reconciliation, never expose them to isolated drafts.
    if payload.get("independent_draft") is True:
        return {"prompt":payload["prompt"],"version_id":payload["version_id"]}
    return payload

class OfficialTransport:
    real=True
    def __init__(self,models): self.models=validate_models(models)
    def check_credentials(self,role=None):
        roles=(role,) if role else ("meta","task")
        if any(not os.environ.get(self.models[r]["credential_env"]) for r in roles):
            raise RestoreConflict("missing role API credential")
    def __call__(self,role,model,payload,timeout):
        validate_models(self.models)
        if role not in self.models or model!=self.models[role]["model"]:raise TransportError("model_contract")
        cfg=self.models[role]
        if timeout<=0:raise TransportError("deadline")
        if not os.environ.get(cfg["credential_env"]):raise TransportError("missing_credential")
        if cfg["profile"]=="openrouter":return call_openrouter(cfg,payload,min(timeout,cfg["timeout"]))
        legacy_path()
        from a11v08.transport import official
        profile=read(ROOT/"legacy_v08/profile_official.json")
        profile.update(model=model,api_key_env=cfg["credential_env"])
        profile["generation"]["max_output_tokens"]=cfg["max_output_tokens"]
        profile["provider_options"]["extra_body"]["thinking"]["type"]="enabled" if cfg["thinking"] else "disabled"
        return official(profile,json.dumps(wire_payload(payload),ensure_ascii=False),min(timeout,cfg["timeout"]),0)

class DeterministicTransport:
    real=False
    def __call__(self,role,model,payload,timeout):
        from .task import fixture_code
        if payload.get("phase") in ("version_reflection","campaign_reflection"):
            content="Fixture reflection: observations are limited to recorded evidence; no causal conclusion."
            finish="stop"
        elif role=="task":
            n=payload["attempt_number"]
            content=fixture_code(n if n!=1 else 2)
            finish="length" if n==1 else "stop"
        else:
            from .meta import fixture_meta
            content=json.dumps(fixture_meta(payload),ensure_ascii=False); finish="stop"
        return {"content":content,"finish_reason":finish,"requested_model":model,"returned_model":"fixture",
                "usage":None,"response_id":"fixture-"+digest(payload)[:10]}

class ModelGateway:
    def __init__(self,c,transport): self.c=c; self.transport=transport
    def recover_response(self,row):
        path=self.c.work/"requests"/(row["request_id"]+".json")
        if not path.is_file():
            if row["status"]=="received": raise IntegrityError("settled response missing")
            return None
        try: receipt=read(path)
        except (OSError,ValueError,TypeError) as exc: raise IntegrityError("unreadable response receipt") from exc
        if not isinstance(receipt,dict) or not {"finish_reason","content","usage","returned_model","service_fingerprint"}<=receipt.keys(): raise IntegrityError("incomplete response receipt")
        fields=("request_id","logical_key","role","purpose","request_hash")
        if any(receipt.get(k)!=row[k] for k in fields) or receipt.get("status")!="received":
            raise IntegrityError("response identity mismatch")
        if row.get("bucket") and receipt.get("bucket")!=row["bucket"]:raise IntegrityError("response bucket mismatch")
        cfg=self.c.spec["models"][row["role"]]
        if any(receipt.get(k)!=cfg[v] for k,v in (("requested_model","model"),("profile","profile"),("effort","effort"),("max_output_tokens","max_output_tokens"))):
            raise IntegrityError("requested model mismatch")
        if receipt.get("source")!=("real" if self.transport.real else "offline_fixture"):
            raise IntegrityError("response source mismatch")
        h=sha(path)
        if row["status"]=="sending":
            self.c.budget.settle(row,"received",response_hash=h)
        elif row["status"]!="received" or row.get("response_hash")!=h:
            raise IntegrityError("response status/hash mismatch")
        if receipt["source"]=="real":
            self.verify_provider(row,receipt,h)
        event(self.c.work,"api",row["request_id"],campaign=self.c.state["campaign_id"],source=receipt["source"],role=row["role"],purpose=row["purpose"],status="received",usage=receipt["usage"])
        return receipt

    def verify_provider(self,row,receipt,h):
        if self.c.state.get("provider_identity_changed"): raise RestoreConflict("provider identity changed; review required")
        fields=("returned_model","service_fingerprint")
        observed={k:receipt[k] for k in fields if isinstance(receipt.get(k),str) and receipt[k].strip()}
        role=row["role"]
        known=self.c.state.setdefault("provider_identity",{}).setdefault(role,{})
        checked=self.c.state.setdefault("provider_identity_checks",{})
        record={"response_hash":h,"role":role,"observed":observed,"unknown":[k for k in fields if k not in observed]}
        previous=checked.get(row["request_id"])
        if previous is not None and previous!=record: raise IntegrityError("provider check receipt mismatch")
        if observed.get("returned_model")!=self.c.spec["models"][role]["model"] or any(k in known and known[k]!=v for k,v in observed.items()):
            self.c.state["provider_identity_changed"]=True
            self.c.state["provider_identity_conflict"]={"request_id":row["request_id"],"role":role,"expected":dict(known,returned_model=self.c.spec["models"][role]["model"]),"observed":observed,"response_hash":h}
            self.c.commit()
            raise RestoreConflict("provider identity changed; comparability requires review")
        if previous is None or any(k not in known for k in observed):
            known.update(observed); checked[row["request_id"]]=record; self.c.commit()

    def call(self,role,purpose,payload,key,evaluation=None,timeout=600):
        if self.c.state.get("provider_identity_changed"): raise RestoreConflict("provider identity changed; review required")
        cfg=self.c.spec["models"][role];model=cfg["model"]
        req_hash=digest([role,cfg,purpose,payload])
        row=self.c.budget.reserve(role,purpose,key,req_hash,evaluation)
        found=self.recover_response(row)
        if found: return found
        if row["status"]!="reserved": raise RestoreConflict("request unavailable; reconcile explicitly")
        save(self.c.work/"requests"/(row["request_id"]+"-payload.json"),{"request_hash":req_hash,"payload":redact(payload)})
        if isinstance(self.transport,OfficialTransport):self.transport.check_credentials(role)
        actual_timeout=min(timeout,cfg["timeout"],self.c.budget.remaining_time())
        if actual_timeout<=0:raise RestoreConflict("request deadline")
        self.c.budget.mark_sent(row)
        start=time.monotonic()
        try:
            raw=self.transport(role,model,payload,min(actual_timeout,self.c.budget.remaining_time()))
        except Exception as exc:
            category=getattr(exc,"category","unknown_transport")
            self.c.budget.settle(row,"unknown" if category=="unknown_transport" else "failed",error_type=category,
                                 retry_after=getattr(exc,"retry_after",None),retry_not_before=self.c.clock()+(getattr(exc,"retry_after",None) or 0))
            raise RestoreConflict("transport "+category) from None
        receipt={"request_id":row["request_id"],"logical_key":key,"role":role,"purpose":purpose,"request_hash":req_hash,
                 "requested_model":model,"returned_model":raw.get("returned_model"),"service_fingerprint":raw.get("service_fingerprint"),
                 "profile":cfg["profile"],"effort":cfg["effort"],"max_output_tokens":cfg["max_output_tokens"],"route_provider":raw.get("route_provider"),
                 "status":"received","finish_reason":raw.get("finish_reason"),"content":redact(raw.get("content","")),
                 "usage":normalize_usage(raw.get("usage"),cfg["profile"]),"elapsed_seconds":time.monotonic()-start,"source":"real" if self.transport.real else "offline_fixture",
                 "retry_of":row.get("retry_of"),"response_id":raw.get("response_id")}
        if row.get("bucket"):receipt["bucket"]=row["bucket"]
        path=self.c.work/"requests"/(row["request_id"]+".json")
        save(path,receipt); self.c.persist()
        return self.recover_response(row)
