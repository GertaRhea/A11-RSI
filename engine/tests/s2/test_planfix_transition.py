from tests.s2.helpers import Case
from unittest.mock import patch
from a11v09.s2 import planfix_transition as t
from a11v09.s2.model_gateway import DeterministicTransport
from a11v09.s2.campaign import CampaignController
from a11v09.s2.persistence import scan,sync_boundary,restore_latest
from a11v09.core import read,digest,sha,RestoreConflict,AdmissionError
from tools.prepare_planfix01 import prepare
from tools.export_result import export_result,verify_result
from tools.launch import release_hash,verify_gate
from a11v09.s2.config import ROOT,engine_hash
import json,time

class PlanFixTransition(Case):
    def test_M_fixture_chain_migrate_and_continue(self):
        # This positive migration belongs exclusively to the historical target.
        # Gate01 already fails this test's hard-coded release guard; a new
        # Stage1 engine must not pretend to be PlanFix01 or bypass that guard.
        manifest=read(ROOT.parent/"RELEASE_MANIFEST.json")
        if manifest.get("release")!="V09.4_RC02_PlanFix01":
            with self.assertRaisesRegex(RestoreConflict,"wrong target release"):
                prepare(self.root/"source",self.root/"source-work",self.root/"old.zip",self.root/"dest",self.root/"backup",now=t.DEADLINE-20000)
            self.assertFalse((self.root/"dest").exists())
            return
        # Independent synthetic fixture, not a reconstruction of the production chain.
        class Bad(DeterministicTransport):
            def __call__(self,role,model,payload,timeout):
                raw=super().__call__(role,model,payload,timeout)
                if role=="meta" and payload["phase"]=="plan":
                    p=json.loads(raw["content"]);p["options"][0]["mechanism"]="invalid prose";raw["content"]=json.dumps(p)
                return raw
        c=self.controller();c.state["identity"]["engine_hash"]=t.OLD;c.commit();c.root();c.service.evaluate("V000","L1");c.service.evaluate("V000","L2")
        c.gateway.transport=Bad()
        with self.assertRaises(AdmissionError):c.decisions(["create_child"],["V000-L1","V000-L2"])
        c.state.update(status="paused",stop_reason="analysis correction exhausted",provider_identity_checks={k:{"fixture":True} for k in c.state["requests"]});c.commit()
        source=self.root/"source-chain";source.mkdir();c.paths["backup"]=str(source)
        result=export_result(c,self.root/"old-result");m=verify_result(result)
        sync_boundary(c,full=True);head=scan(source)
        cp=read(c.work/"campaign/checkpoint.json");s=cp["state"]
        protected={k[5:]:v["sha256"] for k,v in m["files"].items() if k.startswith(("work/requests/","work/decisions/D0001/","work/versions/V000/","work/evaluations/V000/","work/behavior/V000-","work/executions/","work/execution_index/","work/execution_intents/"))}
        # Incident-specific constants are patched only in this synthetic test.
        anchors=dict(RUN=s["campaign_id"],OLD=s["identity"]["engine_hash"],PROTOCOL=s["identity"]["protocol_hash"],OLD_RELEASE=m["release_hash"],RESULT_SHA=sha(result),DEADLINE=s["deadline"],SOURCE_SEQ=cp["seq"],SOURCE_STATE=cp["sha256"],REQUESTS_HASH=digest(s["requests"]),EVALS_HASH=digest(s["evaluations"]),PROVIDER_CHECKS_HASH=digest(s["provider_identity_checks"]),PROTECTED_HASH=digest(protected),RECEIPTS={k:v["response_hash"] for k,v in s["requests"].items()},CONTEXT_HASH=protected["decisions/D0001/context.json"])
        dest=self.root/"migrated";backup=self.root/"new-chain"
        with patch.multiple(t,**anchors),patch.object(t,"load_spec",return_value=c.spec),patch.object(t,"verify_target_release",return_value={"release":"V09.4_RC02_PlanFix01","baseline_engine_hash":anchors["OLD"],"engine_hash":engine_hash()}):
            self.assertEqual(len(s["requests"]),7)
            self.assertEqual(prepare(source,c.work,result,dest,backup)["status"],"preflight_passed")
            with self.assertRaisesRegex(RestoreConflict,"expired"):prepare(source,c.work,result,dest,backup,now=s["deadline"]+1)
            self.assertFalse(dest.exists());self.assertEqual(scan(source),head)
            self.assertEqual(prepare(source,c.work,result,dest,backup,execute=True)["status"],"prepared")
            with self.assertRaises(RestoreConflict):prepare(source,c.work,result,self.root/"duplicate",self.root/"duplicate-chain",execute=True)
            self.assertFalse((self.root/"duplicate").exists())
            moved=restore_latest(backup,self.root/"moved",dict(read(dest/"paths.json"),backup=str(self.root/"restored-chain")))
            self.assertEqual(moved.state["pending_decision"],"D0002")
            self.assertEqual(moved.budget.snapshot()["used"],{"meta":2,"task":5,"total":7})
            moved.step()
            self.assertEqual(moved.state["requests"]["R00008"]["logical_key"],"D0002-analysis")
            self.assertEqual(moved.state["requests"]["R00008"]["role"],"meta")
            self.assertEqual({k:moved.state["requests"][k] for k in s["requests"]},s["requests"])
            self.assertEqual(moved.evals,s["evaluations"])
            self.assertEqual(scan(source),head);self.assertEqual(sha(result),anchors["RESULT_SHA"])
            CampaignController(moved.work)
            path=moved.work/"planfix01_transition.json";old=path.read_bytes();path.write_bytes(old+b" ")
            # Whitespace does not change the canonical JSON; alter a protected value.
            from a11v09.core import save
            m2=read(path);m2["deadline"]+=1;save(path,m2)
            with self.assertRaises(RestoreConflict):CampaignController(moved.work)

