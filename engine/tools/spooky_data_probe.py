"""Trusted local data-path probe; no model API, no Kaggle, not a real RSI run."""
import argparse,sys,subprocess,tempfile,time
from pathlib import Path
from a11v09.s2.spooky import SpookyAdapter
from a11v09.s2.config import load_spec
from a11v09.core import sha,save
from a11v09.data import score
from . import spooky_reference
def main():
    p=argparse.ArgumentParser();p.add_argument("--week1",required=True);p.add_argument("--public",required=True);p.add_argument("--out",required=True,type=Path); a=p.parse_args()
    adapter=SpookyAdapter(load_spec("configs/s2/spooky.smoke.json"),{"week1":a.week1,"public":a.public})
    script=Path(spooky_reference.__file__).resolve(); result={"source":"trusted_reference_validation_only","real_requests":0,"real_submissions":0,"data_hash":adapter.verify(),"script_sha256":sha(script),"runs":[]}
    for tier,role in (("L1","policy"),("L2","policy"),("L2","test_export")):
        with tempfile.TemporaryDirectory() as tmp:
            tmp=Path(tmp); info=adapter.materialize(tmp/"input",tier,role); begin=time.monotonic()
            subprocess.run([sys.executable,str(script),"--data-dir",str(tmp/"input"),"--output-dir",str(tmp/"output")],check=True,timeout=180)
            pred=adapter.validate_submission(tmp/"output"/"submission.csv",role)
            result["runs"].append(dict(info,tier=tier,script_sha256=sha(script),dev_score=adapter.score_dev(tmp/"output"/"dev_predictions.csv"),policy_score=score(pred,adapter.policy,"author",adapter.classes) if role=="policy" else None,prediction_sha256=sha(tmp/"output"/"submission.csv"),seconds=time.monotonic()-begin))
    save(a.out,result)
if __name__=="__main__": main()
