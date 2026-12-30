"""Independent grader. Requires explicit trusted MLE-bench grade adapter."""
import argparse,json,subprocess,sys
from pathlib import Path
from a11v09.core import IntegrityError,digest,sha,read,save

def verify_seal(path):
    path=Path(path); obj=read(path); seal_hash=obj.pop("seal_hash",None)
    if obj.get("sealed") is not True or seal_hash!=digest(obj): raise IntegrityError("invalid seal")
    if obj.get("selection_tier")=="L1" or obj.get("mode")=="pilot" or obj.get("allow_postseal_hidden") is False:raise IntegrityError("Hidden grading forbidden by selection protocol")
    if obj["source"]!="real": raise IntegrityError("fixture cannot be officially scored")
    if obj["winner_id"] not in {x["version_id"] for x in obj["submissions"]}: raise IntegrityError("missing sealed winner")
    obj["seal_hash"]=seal_hash; return obj

def resolve_submissions(path,seal):
    root=Path(path).resolve().parent
    from a11v09.core import rel
    rows={}
    for x in seal["submissions"]:
        p=(root/rel(x["path"])).resolve()
        if not p.is_relative_to(root) or x["role"]!="test_export" or sha(p)!=x["sha256"] or x["version_id"] in rows: raise IntegrityError("bad sealed submission")
        rows[x["version_id"]]=p
    return rows

def aggregate(seal,reports):
    output={}
    for arm,vid in (("baseline",seal["baseline_id"]),("evolved",seal["winner_id"])):
        row=reports.get(vid)
        output[arm]={"n":1,"coverage":int(row is not None),"valid_submission":None if row is None else bool(row["valid_submission"]),
                    "any_medal":None if row is None else bool(row["any_medal"]),"above_median":None if row is None else bool(row["above_median"])}
    return output

def grade_one(competition,path,data_dir):
    # Local installed MLE-bench API, verified against the archive's cli.py grade-sample.
    from mlebench.grade import grade_csv
    from mlebench.registry import registry
    return grade_csv(Path(path),registry.set_data_dir(Path(data_dir)).get_competition(competition)).to_dict()

def main():
    p=argparse.ArgumentParser(); p.add_argument("--seal",type=Path,required=True); p.add_argument("--data-dir",type=Path,required=True); p.add_argument("--out",type=Path,required=True)
    p.add_argument("--grade-adapter",type=Path,help="Optional trusted local adapter returning official JSON")
    a=p.parse_args(); seal=verify_seal(a.seal); files=resolve_submissions(a.seal,seal)
    out=a.out.resolve()/seal["campaign_id"]
    if out.is_relative_to(a.seal.resolve().parent.parent): raise IntegrityError("grading root must be outside campaign")
    out.mkdir(parents=True,exist_ok=True)
    reports={}
    for vid,path in files.items():
        dst=out/(vid+".json")
        if dst.exists():
            r=read(dst)
            if r["submission_sha256"]!=sha(path): raise IntegrityError("grading identity mismatch")
            reports[vid]=r["report"]; continue
        r=grade_one(seal["task_id"],path,a.data_dir) if not a.grade_adapter else json.loads(subprocess.check_output([sys.executable,str(a.grade_adapter),seal["task_id"],str(path),str(a.data_dir)],text=True))
        if not all(type(r.get(k)) is bool for k in ("valid_submission","any_medal","above_median")): raise IntegrityError("invalid official result")
        save(dst,{"submission_sha256":sha(path),"report":r}); reports[vid]=r
    save(out/"private_summary.json",aggregate(seal,reports))
    import csv
    with (out/"private_results.csv").open("w",encoding="utf-8",newline="") as f:
        fields=["version_id","score","valid_submission","any_medal","above_median","gold_medal","silver_medal","bronze_medal"]
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
        for vid,r in reports.items():w.writerow({k:vid if k=="version_id" else r.get(k) for k in fields})
if __name__=="__main__": main()
