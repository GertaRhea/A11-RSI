"""Read-only NET02 source -> one new NET03 base. Never calls an API."""
import argparse,os,sys,time,tempfile
from pathlib import Path
from a11v09.s2.clock_transition import TARGET,OLD,require,check_source,interrupted_stage
from a11v09.s2.config import ROOT,engine_hash
from a11v09.s2.campaign import CampaignController
from a11v09.s2.persistence import scan
from a11v09.s2.adapters.registry import get_spec
from tools.launch import paths_for
from a11v09.core import CheckpointStore,save,read,sha,lock

def prepare(home,exclude):
    original=home/"A11_RC04_NET02"/"outputs/spooky/smoke"/TARGET
    src=home/"A11_backup_NET02/spooky-author-identification/smoke"/TARGET
    dst=home/"A11_NET03_import"/TARGET
    require(not dst.exists(),"import already exists; use it once, then use the newest continuation backup")
    require(src.is_dir() and original.is_dir(),"expected original work and backup folders")
    dst.parent.mkdir(exist_ok=True,mode=0o700)
    with tempfile.TemporaryDirectory(dir=dst.parent) as d:
        stage=Path(d);head=scan(src,stage)
        w=stage/"work";cp=w/"campaign/checkpoint.json"
        require(head["run_id"]==TARGET and sha(cp)==sha(original/"campaign/checkpoint.json"),"backup differs from local checkpoint")
        store=CheckpointStore(cp);obj=store.restore()
        require(obj["seq"]==head["checkpoint_seq"],"sequence mismatch")
        s=obj["state"];spec=read(w/"protocol.json")
        receipts=check_source(w,s,spec)
        now=max(time.time(),s["last_clock"])
        audit=interrupted_stage(w,s,now,exclude)
        s["net03_transition"]=dict(run=TARGET,to=engine_hash(),deadline=s["deadline"],receipts=receipts,
            source_head=head["sha256"],source_checkpoint=sha(cp),stage=audit,**{"from":OLD})
        store.commit(obj["seq"],s)
        b=stage/"newbase";b.mkdir()
        paths=paths_for(get_spec("spooky"),stage/"unused")
        c=CampaignController(w,paths=paths)
        for vid in c.vm.list():c.vm.get(vid)
        for v in c.evals.values():c.service.verify_receipt(v)
        for r in c.state["requests"].values():c.gateway.recover_response(r)
        require(c.next_required_job()==("V002","L1"),"unexpected next job")
        require(not c.state["provider_identity_changed"] if "provider_identity_changed" in c.state else True,"provider change")
        require(c.budget.remaining_time()>0,"campaign expired")
        c.paths["backup"]=str(b)
        c.persist(full=True)
        require(scan(b)["checkpoint_seq"]==c.seq,"new chain mismatch")
        b.rename(dst)
        print("READY: 15 Task + 4 Meta verified, next V002-L1, API calls 0")
        print("Campaign seconds left:",int(c.budget.remaining_time()),"L1 seconds left:",int(audit["new_l1"]-c.clock()))
        print("Import:",dst)
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--exclude-l1-pause",action="store_true")
    try:prepare(Path.home(),p.parse_args().exclude_l1_pause)
    except (ValueError,OSError,KeyError,RuntimeError) as e:sys.exit("BLOCKED: "+str(e))
