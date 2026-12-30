import unittest,tempfile
from pathlib import Path
from a11v09.s2.campaign_clock import CampaignClock,ClockFault
from a11v09.s2.clock_transition import check_source,interrupted_stage,TARGET,OLD
from a11v09.s2.config import ROOT,load_spec
from a11v09.core import save,sha,RestoreConflict
class Test03(unittest.TestCase):
    def test_drift(self):
        v=[1000.,0.]
        c=CampaignClock(1000,lambda:v[0],lambda:v[1])
        for i in range(1,43201):
            v[:]=[1000+i-i//30*1.1,float(i)]
            self.assertEqual(c(),1000+i)
        v[0]+=86400
        self.assertEqual(c(),44200)
        v[1]=1
        with self.assertRaises(ClockFault):c()
    def test_restart(self):
        self.assertEqual(CampaignClock(1050,lambda:900,lambda:1)(),1050)
        self.assertEqual(CampaignClock(1050,lambda:1200,lambda:1)(),1200)
    def test_ledger(self):
        spec=load_spec(ROOT/"configs/s2/spooky.smoke.json")
        s=dict(status="paused",stop_reason="clock rollback 62.096s exceeds 60s",identity={"engine_hash":OLD},
            campaign_id=TARGET,slots=["V001","V002"],requests={},deadline=8000,last_clock=1000,
            evaluations={x:{"status":"done"} for x in ("V000-L1","V000-L2","V001-L1")})
        with tempfile.TemporaryDirectory() as d:
            w=Path(d)
            for i in range(19):
                role="task" if i<15 else "meta";key=f"R{i+1:05d}";model=spec["models"][role]["model"]
                r=dict(request_id=key,logical_key=str(i),role=role,status="received",request_hash=str(i),purpose="test")
                p=w/"requests"/(key+".json")
                save(p,dict(r,requested_model=model,returned_model=model,source="real"))
                r["response_hash"]=sha(p);s["requests"][key]=r
            self.assertEqual(len(check_source(w,s,spec)),19)
            r["status"]="sending"
            with self.assertRaises(RestoreConflict):check_source(w,s,spec)
            r["status"]="received";save(p,{})
            with self.assertRaises(RestoreConflict):check_source(w,s,spec)
            f=w/"evaluations/V002/V002-L1"
            save(f/"checkpoint.json",dict(tier="L1",version_id="V002",deadline=1500))
            with self.assertRaises(RestoreConflict):interrupted_stage(w,s,1800,False)
            a=interrupted_stage(w,s,1800,True)
            self.assertEqual(a["new_l1"],2300)
            with self.assertRaises(RestoreConflict):interrupted_stage(w,s,9000,True)
            save(f/"policy_claim.json",{"scoring_started":True})
            with self.assertRaises(RestoreConflict):interrupted_stage(w,s,1900,False)
