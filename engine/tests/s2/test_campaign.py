import json
from tests.s2.helpers import Case
from a11v09.s2.model_gateway import DeterministicTransport
from a11v09.s2.meta import fixture_meta
class PromoteTransport(DeterministicTransport):
    def __call__(self,role,model,payload,timeout):
        if role=="meta" and payload["phase"]=="plan" and "promote" in payload["state"]["allowed_actions"]:
            p=fixture_meta(payload)
            p.update(action="promote",parent_id=payload["state"]["promotable"][0],options=[],chosen=None,target_files=[],rejected=[],inheritance_mode="fresh",behavior_checks=[])
            return {"content":json.dumps(p),"finish_reason":"stop","returned_model":"fixture","usage":None}
        return super().__call__(role,model,payload,timeout)
class AllInvalidTransport(DeterministicTransport):
    def __call__(self,role,model,payload,timeout):
        r=super().__call__(role,model,payload,timeout)
        if role=="task":r["finish_reason"]="length"
        return r
class Campaign(Case):
    def test_S29_active_promotion(self):
        c=self.controller()
        c.gateway.transport=PromoteTransport()
        c.root();c.service.evaluate("V000","L1");c.service.evaluate("V000","L2")
        c.decisions(["create_child"],["V000-L1","V000-L2"])
        vid=c.vm.list()[-1];c.budget.claim_l1_slot(vid);c.service.evaluate(vid,"L1")
        calls=c.budget.snapshot()["used"]["task"]
        self.assertEqual(c.decisions(["promote"],[vid+"-L1"]),"promote")
        self.assertEqual(c.evals[vid+"-L2"]["status"],"done")
        self.assertEqual(c.budget.snapshot()["used"]["task"],calls)
    def test_S29_invalid_root(self):
        c=self.controller();c.gateway.transport=AllInvalidTransport()
        result=c.run()
        self.assertEqual(result["status"],"sealed")
        self.assertEqual(c.evals["V000-L1"]["status"],"no_valid")
        self.assertFalse((c.work/"evaluations/V000/V000-L1/policy_receipt.json").exists())
