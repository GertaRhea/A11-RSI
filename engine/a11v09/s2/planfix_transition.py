"""One incident only. Retain evidence identity, never rewrite historical scores."""
from ..core import RestoreConflict,read,sha,digest,rel
from .config import ROOT,load_spec,check_resume_identity
RUN='C0671738e34c6484f'
OLD='30d666f5b5645ac87486d7df5c30d3a4fc227e169e18dabf2debab21f909e509'
PROTOCOL='7fd0279b6076fc3d198da0b1cd4ac218b3d4bf37cdeedcee04dcf375bc3fbd2f'
OLD_RELEASE='d1bf9bca1e866b6efeba977c0068ab0f50ba091e31af184cdabbb2b682dace7b'
RESULT_SHA='66d9a443a9e2789b00c608c4c67aabb11c458b7b1ca4e6e24c0c90c63783472c'
DEADLINE=1798219447.8101077
SOURCE_SEQ=34
SOURCE_STATE='8939e45d5a84639182071f3151cc652d04e686e3b14441dcd6d3e3aac9917391'
REQUESTS_HASH='1f04e65ddf1c195fbb8bf5275a3321afe17ca68bf3d0ef1ccf7eedf0fd20b780'
EVALS_HASH='f93f37bac4e71ff1efd6d0193baa3895fd09a8f78499d697df41c6a8cde11eaf'
PROVIDERS_HASH='0a07a173ddb192ebe766154ebccc6453bbb4ee12c18a0750b93b33629154f067'
PROVIDER_CHECKS_HASH='5bc6e7c06603ff12795c7ebf021593ea7351dbf04a91afcc38b97c585c00dc84'
PROTECTED_HASH='d29cf116db7aca5de0954c2103d1f97066c36876a0891b2cd1f40aa2fd3f3036'
RECEIPTS={'R00001': 'dbba41ed945e878868de7b3efbbcd29c66066594910a97a00d246b60d5389b5a', 'R00002': '1db0717934885bcbcd4769de07e9713926a6603b8bdb9b8603b80c25e3a9ea6b', 'R00003': '4c949d87092f7339a54f5429038a6784c33a7d30949764284f3c451d0ead9a44', 'R00004': '43272b73a172f984dcb46f7e24f76155906d36e0a75af248ff926be7ff42492d', 'R00005': 'b3adb33a4a8194b932cc0389913bd73c0597cd9933f89b9fa47b91e674668300', 'R00006': '2343688ae2abb373e61ac9cd0120a6d56b935583cbc1df44eb5d61cfa5c79ad8', 'R00007': '3e6c5337ed42fa13c260a167dc95855ba293148f387d4a418dc46594114698fd'}
CONTEXT_HASH='4e46209973cff1d2ea745860cb8bf1cddf75d1127b54879d0273d34ad83db079'
SUBMISSION_HASH='ec9aa2bc5ee128e0cf32e24603c82c862a84bd9c0f3876f09f319a5a550e455c'

def require(ok,message):
    if not ok:raise RestoreConflict("PlanFix01: "+message)

def source_scope(s,spec):
    require(s["campaign_id"]==RUN and s["identity"]=={"engine_hash":OLD,"protocol_hash":PROTOCOL},"source identity mismatch")
    require(spec==load_spec(ROOT/"configs/s2/spooky.formal.json"),"protocol/model mismatch")
    require(s["deadline"]==DEADLINE,"deadline changed")
    require(s["status"]=="paused" and s["stop_reason"]=="analysis correction exhausted" and s["pending_decision"]=="D0001" and s["decision_counter"]==1 and not s["slots"] and not s["consumed"],"not the anchored paused decision")
    require(not s.get("provider_identity_changed"),"provider mismatch")
    require(digest(s["requests"])==REQUESTS_HASH,"request ledger differs")
    require(digest(s["evaluations"])==EVALS_HASH,"baseline receipts differ")

def verify_target_release(identity):
    base=ROOT.parent/"RC02_BASELINE_MANIFEST.json"
    require(sha(base)==OLD_RELEASE,"baseline manifest changed")
    old=read(base);manifest=read(ROOT.parent/"RELEASE_MANIFEST.json")
    allowed={"engine/a11v09/s2/meta.py","engine/a11v09/s2/capabilities.py","engine/a11v09/s2/campaign.py","engine/templates/s2/meta/plan.md","engine/tools/launch.py","engine/a11v09/s2/planfix_transition.py","engine/tools/prepare_planfix01.py"}
    def engine_file(n):
        return n.startswith(("engine/a11v09/","engine/legacy_v08/","engine/templates/s2/","engine/tools/")) or n=="engine/analyze.py"
    old_files={k:v for k,v in old["files"].items() if engine_file(k)}
    new_files={k:v for k,v in manifest["files"].items() if engine_file(k)}
    require(all(k in allowed for k in set(old_files)|set(new_files) if old_files.get(k)!=new_files.get(k)),"unrelated engine files changed")
    for k,v in new_files.items():require((ROOT.parent/k).is_file() and sha(ROOT.parent/k)==v["sha256"],"target file changed")
    require(manifest.get("release")=="V09.4_RC02_PlanFix01" and manifest.get("baseline_engine_hash")==OLD and manifest["engine_hash"]==identity["engine_hash"],"target installation changed")
    return manifest

def verify_transition(c,identity):
    s=c.state;m=read(c.work/"planfix01_transition.json")
    require(s["planfix01_transition"]==digest(m),"transition checksum")
    require(m["run"]==s["campaign_id"]==RUN and m["from_engine"]==OLD and m["from_release"]==OLD_RELEASE and m["old_result"]==RESULT_SHA and m["source_seq"]==SOURCE_SEQ and m["source_state"]==SOURCE_STATE and m["deadline"]==s["deadline"]==DEADLINE and m["supersedes"]=={"D0002":"D0001"},"transition scope")
    require(c.spec==load_spec(ROOT/"configs/s2/spooky.formal.json"),"protocol/model mismatch")
    manifest=verify_target_release(identity)
    require(manifest.get("release")=="V09.4_RC02_PlanFix01" and manifest.get("baseline_engine_hash")==OLD and m["to_engine"]==identity["engine_hash"]==manifest["engine_hash"] and m["to_release"]==sha(ROOT.parent/"RELEASE_MANIFEST.json"),"target installation changed")
    check_resume_identity(s["identity"],dict(identity,engine_hash=OLD))
    require(s["identity"]["protocol_hash"]==PROTOCOL,"protocol hash changed")
    require(digest({k:s["requests"].get(k) for k in RECEIPTS})==REQUESTS_HASH,"old ledger changed")
    require(digest({k:s["evaluations"].get(k) for k in ("V000-L1","V000-L2")})==EVALS_HASH,"old evaluation changed")
    require(digest({k:s["provider_identity_checks"].get(k) for k in RECEIPTS})==PROVIDER_CHECKS_HASH,"old provider receipts changed")
    require(digest(m["protected"])==PROTECTED_HASH,"historical inventory changed")
    for name,h in m["protected"].items():
        p=c.work/rel(name)
        require(p.is_file() and sha(p)==h,"historical file changed: "+name)
    require(s["decision_counter"]>=2 and s["pending_decision"]!="D0001","decision generation mismatch")
    ctx=read(c.work/"decisions/D0002/context.json")
    require(digest(ctx)==m["new_context_hash"] and ctx["decision_id"]=="D0002" and ctx["trigger_ids"]==["V000-L1","V000-L2"] and ctx["allowed_actions"]==["create_child"] and ctx["allowed_artifacts"]==["V000"] and ctx["eligible_parents"]==["V000"] and ctx["state_hash"]==digest({k:v for k,v in ctx.items() if k!="state_hash"}),"new decision context changed")
    require(not s.get("provider_identity_changed"),"provider mismatch")
    if "R00008" in s["requests"]:
        row=s["requests"]["R00008"]
        require(row["role"]=="meta" and row["logical_key"]=="D0002-analysis","first new request mismatch")

def require_launch(c):
    from tools.launch import verify_gate
    from pathlib import Path
    gate_path=c.paths.get("planfix_gate")
    require(gate_path,"matching new real smoke gate required")
    verify_gate(Path(gate_path),c.spec)
    if "R00008" not in c.state["requests"]:
        minimum=c.budget.reserve_finish_capacity(0,True)+c.spec["limits"]["L1"]["seconds"]
        require(c.budget.remaining_time()>minimum,"insufficient original time for child and mandatory L2; no new request")

def claim_resume(source,head,work,backup):
    """One outgoing branch per source chain; ambiguous publication fails closed."""
    from pathlib import Path
    from ..core import lock,save
    from .persistence import scan
    source=Path(source).resolve()
    key=digest(str(source))[:24]
    marker=source.parent/(".planfix01-resume-"+key+".json")
    with lock(source.parent/(".planfix01-resume-"+key+".lock")):
        require(not marker.exists(),"this source chain already has a continuation; use its latest new backup, not the old chain")
        require(scan(source)==head,"source head changed")
        save(marker,{"source":str(source),"head":head["sha256"],"work":str(work),"backup":str(backup),"run":RUN})
