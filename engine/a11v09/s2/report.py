"""Offline public projections, escaped HTML, and verified restore bundles."""
import csv,io,html,json,zipfile,tempfile,hashlib
from pathlib import Path
from ..core import atomic,save,read,sha,digest,inventory,IntegrityError,RestoreConflict,redact,checked_shareable
from ..archive import verify, _verified_manifest, _verify_members, nonoverlap, split_bundle, bundle_input
from ..backup_media import destination_path
from .config import ROOT,derive_requirements,reflection_enabled,is_v095
from .evaluation import compare

def table(path,rows,fields):
    buf=io.StringIO(newline="")
    writer=csv.DictWriter(buf,fieldnames=fields); writer.writeheader()
    for row in rows:
        def cell(v):
            if isinstance(v,(dict,list)): v=json.dumps(v,ensure_ascii=False)
            return "'"+v if isinstance(v,str) and v[:1] in ("=","+","-","@") else v
        writer.writerow({k:cell(row.get(k)) for k in fields})
    atomic(path,buf.getvalue().encode("utf-8-sig"))

def summarize_usage(c):
    rows=[]
    for r in c.state["requests"].values():
        path=c.work/"requests"/(r["request_id"]+".json")
        response=read(path) if path.exists() else {}
        rows.append(dict(r,**response.get("usage",{}),elapsed_seconds=response.get("elapsed_seconds"),requested_model=response.get("requested_model"),returned_model=response.get("returned_model"),profile=response.get("profile"),route_provider=response.get("route_provider"),source=c.source))
    return rows

USAGE_METRICS=("input_tokens","output_tokens","reasoning_tokens","cached_tokens","uncached_tokens","actual_cost","elapsed_seconds")

def aggregate_usage(request_rows,receipts,by_bucket=False):
    """One row per role; missing costs are unknown, never free. Requests keyed by ID."""
    from decimal import Decimal
    result=[]
    from .budget import request_bucket
    for role in (("meta_base","meta_explore","task_solve","task_reflect") if by_bucket else ("meta","task")):
        rows=[r for r in request_rows if r["status"]!="released" and (request_bucket(r["role"],r["purpose"]) if by_bucket else r["role"])==role]
        ids={r["request_id"] for r in rows}
        known=[receipts[rid] for rid in sorted(ids) if rid in receipts]
        u={"role":role,"calls":len(ids),"received":len(known)}
        for field in USAGE_METRICS:
            values=[(r.get("elapsed_seconds") if field=="elapsed_seconds" else r.get("usage",{}).get(field)) for r in known]
            values=[x for x in values if x is not None]
            name="actual_cost_usd" if field=="actual_cost" else field
            u[name]=(float(sum(Decimal(str(x)) for x in values)) if field=="actual_cost" else sum(values)) if values else None
            u[name+"_coverage"]=len(values)
        result.append(u)
    return result

def campaign_usage(work,requests,by_bucket=False):
    receipts={}
    for row in requests:
        rid=row["request_id"];path=Path(work)/"requests"/(rid+".json")
        if not path.is_file():continue
        if row.get("response_hash") and sha(path)!=row["response_hash"]:raise IntegrityError("usage receipt hash mismatch")
        receipt=read(path)
        if any(receipt.get(k)!=row.get(k) for k in ("request_id","role","request_hash","logical_key","purpose")):raise IntegrityError("usage receipt identity mismatch")
        receipts[rid]=receipt
    return aggregate_usage(requests,receipts,by_bucket)

USAGE_FIELDS=["role","calls","received",*[x for field in USAGE_METRICS for k in ("actual_cost_usd" if field=="actual_cost" else field,) for x in (k,k+"_coverage")]]

def public_projection(c):
    result=redact(c.vm.rebuild())
    from .config import stage1
    if stage1(c.spec,"recording"):
        from .reflection import sanitize_private_tree
        result=sanitize_private_tree(result)
    return result

def export_campaign(c,finalizing=False):
    root=c.work/"reports"; root.mkdir(exist_ok=True)
    index=public_projection(c)
    nodes=[]
    seal=read(c.work/"sealed/selection.json") if (c.work/"sealed/selection.json").exists() else {}
    for v in index["nodes"]:
        vid=v["version_id"]; L1=c.evals.get(vid+"-L1",{}); L2=c.evals.get(vid+"-L2",{})
        nodes.append({"version_id":vid,"parent_id":v.get("parent_id"),"generation":v.get("generation"),"goal":v.get("goal"),
                      "admission":v.get("admission",{}).get("status"),"repair_of":v.get("rationale",{}).get("repair_of"),"slot":vid in c.state["slots"],
                      "L1":L1.get("status"),"L2":L2.get("status"),"winner":seal.get("winner_id")==vid})
    fields=["version_id","parent_id","generation","goal","admission","repair_of","slot","L1","L2","winner"]
    if is_v095(c.spec):
        fields.extend(["selection_tier","selection_status"])
        for node in nodes:
            tier=derive_requirements(c.spec)["selection_tier"];node.update(selection_tier=tier,selection_status=node[tier])
    table(root/"versions.csv",nodes,fields)
    rows=list(c.evals.values())
    table(root/"evaluations.csv",rows,["evaluation_id","version_id","task","tier","ratio","repeat","source_evaluation","mode","frozen_code_sha256","valid_candidates","total_candidates","dev_best","policy_score","dev_policy_gap","stop_reasons","status"])
    checks=[]; inheritance=[]; interventions=[]
    for r in rows:
        if not r.get("behavior_summary_ref"):continue
        summary=read(c.work/r["behavior_summary_ref"])
        for check in summary["checks"]:
            entry=dict(check,evaluation_id=r["evaluation_id"])
            checks.append(entry)
            if check["kind"]=="seed_delivered":inheritance.append(entry)
            if check.get("intervention"):interventions.append(entry)
    fields=["evaluation_id","kind","expected","event","event_id","request_id","applicability","verdict","reason","source_sha256","planned","row_type","check_id","attempt_id","when","hook_id","tool_id","actual","decision","evidence_refs","trigger_counts"]
    from .config import stage1
    if stage1(c.spec,"recording"):
        from .reflection import sanitize_private_tree
        checks=sanitize_private_tree(checks);inheritance=sanitize_private_tree(inheritance);interventions=sanitize_private_tree(interventions)
    table(root/"behavior_checks.csv",checks,fields)
    table(root/"inheritance.csv",inheritance,fields)
    table(root/"interventions.csv",interventions,fields)
    comparisons=[dict(current=a["evaluation_id"],reference=b["evaluation_id"],**compare(a,b)) for a in rows for b in rows if a!=b]
    table(root/"comparisons.csv",comparisons,["current","reference","comparable","gain"])
    table(root/"usage.csv",summarize_usage(c),["request_id","role","bucket","purpose","status","evaluation_id","logical_key","request_hash","response_hash","requested_model","returned_model","profile","route_provider","input_tokens","output_tokens","reasoning_tokens","cached_tokens","uncached_tokens","actual_cost","estimated_cost","elapsed_seconds","source"])
    table(root/"usage_summary.csv",campaign_usage(c.work,list(c.state["requests"].values())),USAGE_FIELDS)
    plans=[read(p) for p in sorted((c.work/"decisions").glob("*/plan.json"))]
    from .config import stage1,bucket_limits
    if stage1(c.spec,"recording"):
        from .reflection import sanitize_private_tree,load_summary,missing_reflections
        plans=sanitize_private_tree(plans)
        summaries=[]
        for item in rows:
            if item.get("behavior_summary_ref"):
                if sha(c.work/item["behavior_summary_ref"])!=item["behavior_summary_sha256"]:raise IntegrityError("behavior summary changed")
                summaries.append({"evaluation_id":item["evaluation_id"],"search":read(c.work/item["behavior_summary_ref"]).get("search")})
        save(root/"search_statistics.json",summaries)
        reflections=[load_summary(c,ref) for ref in c.state.get("reflections",{}).values()]
        save(root/"reflection_status.json",{"enabled":stage1(c.spec,"reflection"),"reflections":reflections,"missing":missing_reflections(c.state,reflection_enabled(c.spec,"version"),reflection_enabled(c.spec,"campaign")),
            "selection_sealed":bool(seal)})
    if bucket_limits(c.spec):
        save(root/"budget_by_bucket.json",c.budget.snapshot()["by_bucket"])
        table(root/"usage_by_bucket.csv",campaign_usage(c.work,list(c.state["requests"].values()),True),USAGE_FIELDS)
    table(root/"decisions.csv",plans,["decision_id","action","parent_id","goal","reflection","options","rejected","target_files"])
    table(root/"memory_decisions.csv",[dict(decision_id=p["decision_id"],**p["memory"]) for p in plans],["decision_id","selected_ids","reason"])
    missing=[{"id":r["evaluation_id"],"reason":str(r["stop_reasons"]),"missing":"valid evaluation"} for r in rows if r["status"]!="done"]
    if c.offline: missing.append({"id":"campaign","missing":"real smoke and official grade","reason":"offline fixture"})
    if c.valid_children()<derive_requirements(c.spec)["min_valid_l2_children"]: missing.append({"id":"campaign","missing":"valid L2 children","reason":"target not achieved"})
    if stage1(c.spec,"reflection"):
        missing.extend({"id":subject,"missing":"required reflection","reason":"unavailable or not completed"} for subject in missing_reflections(c.state,reflection_enabled(c.spec,"version"),reflection_enabled(c.spec,"campaign")))
    if is_v095(c.spec):
        from .config import completion_missing
        from .evaluation import selection_roles
        winner,_=selection_roles(rows,c.spec)
        requirements=derive_requirements(c.spec)
        # finalize writes the report before committing sealed status for reflection safety.
        state=dict(c.state,status="sealed" if finalizing and seal else c.state["status"])
        required=completion_missing(c.spec,state,seal)
        missing.extend({"id":"campaign","missing":item,"reason":"required evidence unavailable"} for item in required)
        save(root/"run_summary.json",{"mode":c.spec["preset"],"source":c.source,"requirements":requirements,
            "status":"PARTIAL" if required else "COMPLETE","missing_requirements":required,"winner":winner["version_id"] if winner else None,
            "identity":c.state["identity"],"budget":c.budget.snapshot(),"effective_config":c.spec})
    table(root/"missing_evidence.csv",missing,["id","missing","reason"])
    esc=lambda x:html.escape(json.dumps(x,ensure_ascii=False,indent=2))
    sections=[]
    for v in index["nodes"]:
        vid=v["version_id"]
        sections.append(f'<details><summary>{html.escape(vid)} / {html.escape(str(v.get("parent_id")))} — {html.escape(str(v.get("goal")))}</summary><h3>Before / plan</h3><pre>{esc(v.get("rationale"))}</pre><h3>Change / admission</h3><pre>{esc(v.get("diff"))}\n{esc(v.get("admission"))}</pre><h3>After / evaluations</h3><pre>{esc([r for r in rows if r["version_id"]==vid])}</pre></details>')
    html_text='<!doctype html><meta charset="utf-8"><title>A11 V9.4</title><style>body{font:16px system-ui;margin:4vw;max-width:1100px}details{border:1px solid #ccc;margin:12px;padding:12px}pre{white-space:pre-wrap;overflow-wrap:anywhere}summary{cursor:pointer;font-weight:bold}</style><h1>A11 V9.4 version tree</h1><p>'+html.escape(c.source)+' — winner '+html.escape(str(seal.get("winner_id")))+'</p>'+''.join(sections)+'<h2>Missing evidence</h2><pre>'+esc(missing)+'</pre>'
    if is_v095(c.spec):html_text=html_text.replace("A11 V9.4","A11 V9.5 "+c.spec["preset"]+" ("+derive_requirements(c.spec)["selection_tier"]+")")
    atomic(root/"version_tree.html",html_text.encode())
    return {"nodes":len(nodes),"evaluations":len(rows),"report":str(root/"version_tree.html")}

def work_files(c):
    files={}
    for name in inventory(c.work,exclude=("campaign-lock","version-lock")):
        if name=="paths.json": continue
        if "/output/" in name:
            # Policy output and intermediate candidate artifacts not in distribution.
            xid=name.split("/")[1] if name.startswith("executions/") else None
            if xid and read(c.work/"executions"/xid/"intent.json")["role"]=="policy": continue
        files["work/"+name]=checked_shareable(name,(c.work/name).read_bytes())
    # Keep only relative path identity, require remapping during restore.
    files["work/paths.json"]=b"{}"
    return files

def backup(c,dest,volume_bytes=None):
    dest=Path(dest).resolve(); nonoverlap(c.work,dest); nonoverlap(ROOT,dest)
    with destination_path(dest,c.paths.get("backup_enrollment")) as (pinned,guard):
        result=_backup_at(c,pinned,volume_bytes,guard)
        return dest/result.name

def _backup_at(c,dest,volume_bytes,guard):
    files=work_files(c)
    for folder in ("a11v09","legacy_v08","templates/s2","configs/s2","tools","tests","docs"):
        base=ROOT/folder
        for p in base.rglob("*"):
            if p.is_file() and "__pycache__" not in p.parts and p.suffix in (".py",".json",".md",".txt"):
                name=p.relative_to(ROOT).as_posix()
                # RC14 contains legacy non-ASCII docs; only executable/structured dependencies are needed.
                if name.isascii(): files["engine/"+name]=p.read_bytes()
    for name in ("START_V09.sh","requirements-offline.lock","requirements-s2.lock","paths.example.json"):
        if (ROOT/name).exists(): files["engine/"+name]=(ROOT/name).read_bytes()
    meta={k:{"size":len(v),"sha256":hashlib.sha256(v).hexdigest()} for k,v in files.items()}
    bundle=dest/("A11_v092_"+digest(meta)[:16]+".zip"); buf=io.BytesIO()
    with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as z:
        for name,contents in files.items(): z.writestr(name,contents)
        z.writestr("bundle_manifest.json",json.dumps({"schema_version":"9.2","files":meta,"off_machine_verified":False}))
    if volume_bytes is not None: return split_bundle(dest,buf.getvalue(),volume_bytes,guard)
    guard(); atomic(bundle,buf.getvalue()); verify(bundle); guard()
    atomic(bundle.with_suffix(".zip.sha256"),(sha(bundle)+"  "+bundle.name+"\n").encode())
    return bundle

def incremental(c,dest):
    """Verified append-only snapshot delta; full bundle is produced on seal."""
    dest=Path(dest).resolve(); nonoverlap(c.work,dest); nonoverlap(ROOT,dest)
    with destination_path(dest,c.paths.get("backup_enrollment")) as (pinned,guard): return _incremental_at(c,pinned,guard)

def _incremental_at(c,dest,guard):
    cursor=dest/"s2_incremental_cursor.json"
    old=read(cursor) if cursor.exists() else None
    if old and sha(dest/old["bundle"])!=old["sha256"]: raise IntegrityError("previous delta corrupt")
    files=work_files(c); meta={k:{"size":len(v),"sha256":hashlib.sha256(v).hexdigest()} for k,v in files.items()}
    prior=old["inventory"] if old else {}
    changed={k:v for k,v in meta.items() if prior.get(k)!=v}
    if not changed and set(meta)==set(prior): return old
    seq=old["sequence"]+1 if old else 1
    desc={"sequence":seq,"changed":changed,"removed":sorted(set(prior)-set(meta)),"previous_sha256":old["sha256"] if old else None}
    p=dest/f"delta_{seq:06d}_{digest(desc)[:16]}.zip"
    buffer=io.BytesIO()
    with zipfile.ZipFile(buffer,"w",zipfile.ZIP_DEFLATED) as z:
        for k in changed:z.writestr(k,files[k])
        z.writestr("delta_manifest.json",json.dumps(desc))
    guard(); atomic(p,buffer.getvalue())
    with zipfile.ZipFile(p) as z:
        if len(z.infolist())!=len(changed)+1 or set(z.namelist())!=set(changed)|{"delta_manifest.json"}: raise IntegrityError("delta member mismatch")
        _verify_members(z,changed)
    receipt={"sequence":seq,"bundle":p.name,"sha256":sha(p),"inventory":meta,"off_machine_verified":False}
    guard(); save(cursor,receipt);return receipt

def restore(bundle,dest,paths=None):
    from .campaign import CampaignController
    from .config import resolve_assets
    dest=Path(dest).resolve()
    if dest.exists(): raise RestoreConflict("restore requires fresh root")
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage=Path(tmp)
        with bundle_input(bundle) as stream, zipfile.ZipFile(stream) as z: manifest=_verified_manifest(z); _verify_members(z,manifest,stage)
        if paths: save(stage/"work/paths.json",resolve_assets(paths))
        c=CampaignController(stage/"work")
        for vid in c.vm.list(): c.vm.get(vid)
        for row in c.evals.values(): c.service.verify_receipt(row)
        count=len(c.vm.list()); eval_count=len(c.evals); stage.rename(dest)
    return {"restored":True,"work":str(dest/"work"),"versions":count,"evaluations":eval_count}
