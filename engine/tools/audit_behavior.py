"""Read-only offline historical behavior audit; never emits candidate source."""
import argparse,hashlib,json,zipfile
from pathlib import Path

def audit(path):
    path=Path(path); before=hashlib.sha256(path.read_bytes()).hexdigest()
    side=Path(str(path)+".sha256")
    if not side.is_file() or side.read_text(encoding="utf-8-sig").split()[0].lower()!=before:raise ValueError("archive sidecar mismatch")
    with zipfile.ZipFile(path) as z:
        manifest=json.loads(z.read("manifest.json")); files=manifest["files"]
        if set(z.namelist())!=set(files)|{"manifest.json"} or len(z.namelist())!=len(files)+1:raise ValueError("archive members")
        for name,meta in files.items():
            if any(x in ("..","") for x in name.split("/")) or "\\" in name:raise ValueError("unsafe member")
            data=z.read(name)
            if len(data)!=meta["size"] or hashlib.sha256(data).hexdigest()!=meta["sha256"]:raise ValueError("member integrity")
        state=json.loads(z.read("work/campaign/checkpoint.json"))["state"]; requests=list(state["requests"].values())
        f=json.loads(z.read("work/evaluations/V000/V000-L1/frozen.json"))
        code=z.read("work/"+f["code_ref"])
        if hashlib.sha256(code).hexdigest()!=f["code_sha256"]:raise ValueError("frozen source integrity")
        child=[r for r in requests if r["role"]=="task" and r["evaluation_id"]!="V000-L1"]
        hit=0; unknown=0
        for r in child:
            rid=r["request_id"]; name="work/requests/"+rid+"-payload.json"; receipt="work/requests/"+rid+".json"
            if name not in files or receipt not in files or hashlib.sha256(z.read(receipt)).hexdigest()!=r.get("response_hash"):unknown+=1;continue
            p=json.loads(z.read(name)); 
            if p["request_hash"]!=r["request_hash"]:unknown+=1;continue
            hit+=code.decode("utf8") in p["payload"]["prompt"]
        attempts=[json.loads(z.read(n)) for n in z.namelist() if n.startswith("work/evaluations/V004/V004-L1/attempts/") and n.endswith(".json")]
        result={"archive_sha256":before,"mode":"legacy_observation","task_calls":sum(r["role"]=="task" for r in requests),"meta_calls":sum(r["role"]=="meta" for r in requests),"children":len(state["slots"]),"V000_frozen_sha256":f["code_sha256"],"child_task_calls":len(child),"complete_V000_source_hits":hit,"unknown_requests":unknown,"V004_attempts":len(attempts),"V004_unique_code_hashes":len({a.get("code_sha256") for a in attempts}),"training_time_saved":"unknown","legacy_protocol_violation":False}
    if hashlib.sha256(path.read_bytes()).hexdigest()!=before:raise ValueError("archive changed")
    return result

def main():
    ap=argparse.ArgumentParser();ap.add_argument("--archive",required=True);ap.add_argument("--out",required=True);ap.add_argument("--offline",action="store_true",required=True)
    a=ap.parse_args();out=Path(a.out)
    if out.resolve() in (Path(a.archive).resolve(),Path(a.archive+".sha256").resolve()):raise ValueError("output overlaps input")
    with out.open("x",encoding="utf8") as f:json.dump(audit(a.archive),f,indent=2)
if __name__=="__main__":main()
