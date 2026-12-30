
"""RC03 independent-review regressions. Every transport here is a mock, never network."""
import json, shutil, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from a11v09.core import read, save, sha, digest, RestoreConflict, IntegrityError, BudgetExhausted, IsolationUnavailable
from a11v09.s2.campaign import CampaignController
from a11v09.s2.config import ROOT
from a11v09.s2.model_gateway import DeterministicTransport
from a11v09.s2.meta import fixture_meta
from a11v09.s2.task import candidate_diagnostic
from a11v09.s2.persistence import restore_latest,scan
from tools.export_result import export_result,verify_result,ensure_export_available
from tests.s2.test_campaign import PromoteTransport

class MockError(Exception):
    def __init__(self,category,retry_after=None):self.category=category;self.retry_after=retry_after
class FailingImplementation(DeterministicTransport):
    def __init__(self,category): self.category=category; self.calls=[]
    def __call__(self,role,model,payload,timeout):
        self.calls.append((role,payload.get("phase"),payload.get("repair")))
        if role=="meta" and payload.get("phase")=="implement":
            if self.category=="malformed":
                return {"content":"not JSON","finish_reason":"stop"}
            if self.category=="invalid_change":
                r=super().__call__(role,model,payload,timeout)
                change=json.loads(r["content"]);change["writes"][0]["path"]="../bad.py"
                r["content"]=json.dumps(change);return r
            raise MockError(self.category,600 if self.category=="rate_limited" else None)
        return super().__call__(role,model,payload,timeout)

class MockProvider:
    real=True
    def __init__(self,model="openai/gpt-6.2-sol",fp="fp-A"):self.model=model;self.fp=fp;self.calls=0
    def __call__(self,*args):
        self.calls+=1
        return {"content":"test only","finish_reason":"stop","returned_model":self.model,"service_fingerprint":self.fp}

class Review(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory();cls.addClassCleanup(cls.tmp.cleanup);cls.base=Path(cls.tmp.name)
        cls.baseline=cls.base/"baseline"
        c=CampaignController.init(cls.baseline,ROOT/"configs/s2/may.offline.json")
        c.root();c.service.evaluate("V000","L1");c.service.evaluate("V000","L2")
    def clone(self,name):
        p=self.base/name;shutil.copytree(self.baseline,p);return CampaignController(p)
    def no_backup(self,c):return patch.object(c,"sync_backup",return_value=None)
    def test_transport_failures_pause_and_restart(self):
        for cat in ("unauthorized","forbidden","insufficient_balance","rate_limited","unknown_transport"):
            with self.subTest(category=cat):
                c=self.clone("transport-"+cat);t=FailingImplementation(cat);c.gateway.transport=t
                with self.no_backup(c): result=c.run()
                self.assertEqual(result["status"],"paused")
                self.assertEqual(result["pending_decision"],"D0001")
                self.assertEqual(c.state["consumed"],[])
                self.assertEqual(c.vm.list(),["V000"])
                rows=[r for r in c.state["requests"].values() if r["purpose"] in ("implementation","repair")]
                self.assertEqual(len(rows),1);self.assertEqual(rows[0]["error_type"],cat)
                self.assertFalse((c.work/"decisions/D0001/result-0.json").exists())
                self.assertFalse((c.work/"logs/decision.jsonl").exists())
                if cat=="rate_limited":
                    self.assertEqual(rows[0]["retry_after"],600)
                    with self.assertRaises(RestoreConflict):c.budget.reconcile(rows[0]["request_id"],retry=True)
                resumed=CampaignController(c.work);t2=FailingImplementation(cat);resumed.gateway.transport=t2
                with self.no_backup(resumed): rr=resumed.run()
                self.assertEqual(rr["status"],"paused");self.assertEqual(rr["pending_decision"],"D0001");self.assertEqual(t2.calls,[])
                self.assertEqual(len(resumed.state["requests"]),len(c.state["requests"]))
    def test_model_content_gets_two_repairs(self):
        for cat in ("malformed","invalid_change"):
            with self.subTest(category=cat):
                c=self.clone("content-"+cat);c.gateway.transport=FailingImplementation(cat)
                self.assertEqual(c.decisions(["create_child"],["V000-L1","V000-L2"]),"create_child")
                rows=[r for r in c.state["requests"].values() if r["purpose"] in ("implementation","repair")]
                self.assertEqual([r["purpose"] for r in rows],["implementation","repair","repair"])
                self.assertTrue(all(r["status"]=="received" for r in rows))
                self.assertIsNone(c.state["pending_decision"])
                for n in range(3): self.assertEqual(read(c.work/f"decisions/D0001/result-{n}.json")["status"],"rejected")
    def test_system_failures_do_not_repair(self):
        for error in (BudgetExhausted("budget"),IntegrityError("trusted corruption"),IsolationUnavailable("isolation"),RestoreConflict("conflict")):
            with self.subTest(error=type(error).__name__):
                c=self.clone("system-"+type(error).__name__)
                with self.no_backup(c),patch.object(c.changes,"stage",side_effect=error):
                    r=c.run()
                self.assertEqual(r["status"],"paused");self.assertEqual(r["pending_decision"],"D0001")
                self.assertEqual([x["purpose"] for x in c.state["requests"].values() if x["role"]=="meta"],["analysis","implementation"])
                self.assertFalse((c.work/"decisions/D0001/result-0.json").exists())
    def test_saved_change_corruption_is_not_repair(self):
        c=self.clone("saved-change-corruption")
        with self.no_backup(c),patch.object(c.changes,"stage",side_effect=RestoreConflict("interrupt after change")):
            self.assertEqual(c.run()["status"],"paused")
        path=c.work/"decisions/D0001/change-0.json"
        change=read(path);change["writes"][0]["path"]="../corrupt.py";save(path,change)
        restored=CampaignController(c.work);t=FailingImplementation("malformed");restored.gateway.transport=t
        with self.no_backup(restored):r=restored.run()
        self.assertEqual(r["status"],"paused");self.assertIn("checksum",r["stop_reason"]);self.assertEqual(t.calls,[])
        self.assertFalse((c.work/"decisions/D0001/result-0.json").exists())
    def test_provider_crash_windows(self):
        for point in ("pre-settle","pre-identity","post-identity"):
            for model,fp in (("model-B","fp-A"),("openai/gpt-6.2-sol","fp-B"),("openai/gpt-6.2-sol","fp-A"),("openai/gpt-6.2-sol",None),(None,None)):
                with self.subTest(point=point,model=model,fp=fp):
                    name=f"provider-{point}-{model}-{fp}"
                    c=CampaignController.init(self.base/name,ROOT/"configs/s2/may.offline.json");c.gateway.transport=MockProvider();c.gateway.call("meta","test",{},"first")
                    c.gateway.transport=MockProvider(model,fp)
                    if point=="pre-settle":
                        target,attr=c.budget,"settle"
                    elif point=="pre-identity":
                        target,attr=c.gateway,"verify_provider"
                    else:
                        target,attr=c.gateway,"verify_provider"
                    old=getattr(target,attr)
                    def cut(*a,**k):
                        if point=="post-identity":old(*a,**k)
                        raise RuntimeError("power loss")
                    drift=model!="openai/gpt-6.2-sol" or fp=="fp-B"
                    with patch.object(target,attr,side_effect=cut):
                        with self.assertRaises((RuntimeError,RestoreConflict)):c.gateway.call("meta","test",{},"second")
                    restored=CampaignController(c.work);mock=MockProvider();restored.gateway.transport=mock
                    with self.no_backup(restored),patch.object(restored,"step",return_value=False):result=restored.run()
                    self.assertEqual(mock.calls,0)
                    self.assertEqual(restored.state["provider_identity"]["meta"],{"returned_model":"openai/gpt-6.2-sol","service_fingerprint":"fp-A"})
                    row=[r for r in restored.state["requests"].values() if r["logical_key"]=="second"][0]
                    self.assertEqual(row["status"],"received")
                    if drift:
                        self.assertEqual(result["status"],"paused")
                        self.assertTrue(restored.state["provider_identity_changed"])
                        with self.assertRaises(RestoreConflict):restored.gateway.call("meta","test",{},"third")
                    else:
                        ck=restored.state["provider_identity_checks"][row["request_id"]]
                        self.assertEqual(ck["unknown"],["service_fingerprint"] if fp is None else [])
                        self.assertEqual(restored.gateway.call("meta","test",{},"second")["returned_model"],model)
                    self.assertEqual(mock.calls,0)
    def test_first_provider_baseline_after_cross_path_recovery(self):
        d=self.base/"provider-cross";d.mkdir();save(d/"paths.json",{"backup":str(d/"backup-A")})
        c=CampaignController.init(d/"home-A",ROOT/"configs/s2/spooky.offline.json",d/"paths.json")
        c.gateway.transport=MockProvider()
        with patch.object(c.gateway,"verify_provider",side_effect=RuntimeError("power loss")):
            with self.assertRaises(RuntimeError):c.gateway.call("meta","test",{},"first")
        restored=restore_latest(d/"backup-A",d/"home-B",{"backup":str(d/"backup-B")})
        mock=MockProvider();restored.gateway.transport=mock
        with patch.object(restored,"step",return_value=False):restored.run()
        self.assertEqual(restored.state["provider_identity"]["meta"],{"returned_model":"openai/gpt-6.2-sol","service_fingerprint":"fp-A"})
        self.assertEqual(mock.calls,0);self.assertEqual(scan(d/"backup-B")["run_id"],c.state["campaign_id"])
    def test_receipt_integrity_fields(self):
        for key in ("request_id","role","logical_key","request_hash","purpose","response_hash"):
            with self.subTest(field=key):
                c=self.clone("receipt-"+key);c.gateway.transport=MockProvider();r=c.gateway.call("meta","test",{},"first")
                row=c.state["requests"][r["request_id"]];p=c.work/"requests"/(r["request_id"]+".json")
                if key=="response_hash":row[key]="wrong"
                else:
                    r[key]="wrong";save(p,r);row["response_hash"]=sha(p)
                with self.assertRaises(IntegrityError):c.gateway.recover_response(row)
    def test_promote_without_create(self):
        for name,full,task_zero,short in (("slot-full",True,False,False),("task-zero",False,True,False),("L2-only",False,False,True)):
            with self.subTest(name=name):
                c=self.clone(name); c.gateway.transport=DeterministicTransport()
                # Build three eligible children, promote first two; fifth-slot case
                # uses actual slot bookkeeping of 5, with two already completed L2.
                for i in range(1,6 if full else 4):
                    c.decisions(["create_child"],[x for x in c.evals if x not in c.state["consumed"]])
                    child=c.vm.list()[-1];c.budget.claim_l1_slot(child);c.service.evaluate(child,"L1")
                    if i<=2:c.service.evaluate(child,"L2")
                if full:self.assertEqual(len(c.state["slots"]),5)
                if task_zero:c.spec["limits"]["calls"]["task"]=c.budget.snapshot()["used"]["task"]
                if short:c.state["deadline"]=c.clock()+c.spec["limits"]["L2"]["seconds"]+65
                before=c.budget.snapshot()["used"]["task"];ver=c.vm.list();c.gateway.transport=PromoteTransport()
                self.assertTrue(c.step())
                plan=read(c.work/f'decisions/D{c.state["decision_counter"]:04d}/plan.json');child=plan["parent_id"]
                self.assertIn(child+"-L2",c.evals);self.assertEqual(c.evals[child+"-L2"]["status"],"done")
                self.assertEqual(c.budget.snapshot()["used"]["task"],before);self.assertEqual(c.vm.list(),ver)
                plan=read(c.work/f'decisions/D{c.state["decision_counter"]:04d}/plan.json');self.assertEqual(plan["action"],"promote")
                # Next trigger can be recorded but cannot rescore an existing L2.
                frozen=sha(c.service.path(child,"L2")/"policy_receipt.json")
                c.step();self.assertEqual(sha(c.service.path(child,"L2")/"policy_receipt.json"),frozen)
    def test_partial_export_collision_and_safe_diagnostic(self):
        c=self.clone("export");d=self.base/"results";c.state["status"]="paused";c.commit()
        p=export_result(c,d/"partial");m=verify_result(p);self.assertEqual(m["status"],"PARTIAL");self.assertIn("campaign_not_sealed",m["missing_requirements"])
        with self.assertRaises(IntegrityError):ensure_export_available(d/"partial",c.spec["task_id"],c.spec["preset"],c.state["campaign_id"])
        p2=export_result(c,d/"later");self.assertTrue(p.is_file() and p2.is_file())
        log=self.base/"log.txt";log.write_text("private row secret abc\nValueError: /private/path token abc\n")
        r=candidate_diagnostic(log,"execution_failed");self.assertEqual(r["exception_type"],"ValueError");self.assertNotIn("abc",json.dumps(r));self.assertFalse(r["raw_log_retained"])
