from tests.s2.helpers import Case
from a11v09.s2.meta import fixture_meta,validate_plan,collect_plan_issues
from a11v09.s2.model_gateway import DeterministicTransport
from a11v09.core import AdmissionError,IntegrityError,read
import json,copy

class PlanFixContract(Case):
    def test_F04_F06_types_modules_and_scope(self):
        c=self.controller();c.root()
        s=c.context.build([],["create_child"]);s.update(decision_id="D0001",eligible_parents=["V000"],allowed_artifacts=["V000"])
        base=fixture_meta({"phase":"plan","state":s})
        for module,mechanism,targets in (
            ("prompt","generate",["prompts/generate.md"]),
            ("policy","tree",["policy/strategy.json"]),
            ("hook","before_generate",["hooks/test.py","hooks/test.json"]),
            ("tool","paired_hook",["tools/test.py","tools/test.json"])):
            p=copy.deepcopy(base);p["options"][0].update(primary_module=module,mechanism=mechanism)
            p["options"][1].update(primary_module="prompt" if module=="policy" else "policy",mechanism="generate" if module=="policy" else "tree")
            p["target_files"]=targets
            self.assertEqual(validate_plan(p,s),p)
        for field,value in (("options",4),("options",[]),("target_files",["../escape.py"]),("history_refs",["V000-L1"]),("behavior_checks",1)):
            p=copy.deepcopy(base);p[field]=value
            self.assertTrue(collect_plan_issues(p,s))
            with self.assertRaises(AdmissionError):validate_plan(p,s)
        p=copy.deepcopy(base);p["options"][0]["mechanism"]="prose"
        self.assertEqual(collect_plan_issues(p,s)[0]["path"],"options[0].mechanism")
        p=copy.deepcopy(base);p["state_hash"]="bad"
        with self.assertRaises(IntegrityError):collect_plan_issues(p,s)

    def test_F05_one_correction_then_implement_or_pause(self):
        for fail_twice in (False,True):
            import tempfile
            from pathlib import Path
            from a11v09.s2.campaign import CampaignController
            from a11v09.s2.config import ROOT
            class Transport(DeterministicTransport):
                def __call__(self,role,model,payload,timeout):
                    raw=super().__call__(role,model,payload,timeout)
                    if role=="meta" and payload["phase"]=="plan" and (fail_twice or not payload.get("correction")):
                        p=json.loads(raw["content"]);p["options"][0]["mechanism"]="prose";p["options"][1]["mechanism"]="prose";p["history_refs"]=["V000-L1"]
                        raw["content"]=json.dumps(p)
                    return raw
            c=CampaignController.init(self.root/str(fail_twice),ROOT/"configs/s2/spooky.offline.json")
            c.gateway.transport=Transport();c.root();c.service.evaluate("V000","L1")
            if fail_twice:
                with self.assertRaisesRegex(AdmissionError,"analysis correction exhausted"):c.decisions(["create_child"],["V000-L1"])
                self.assertEqual(c.state["pending_decision"],"D0001")
                self.assertEqual(c.budget.snapshot()["used"]["meta"],2)
            else:
                c.decisions(["create_child"],["V000-L1"])
                self.assertEqual(c.vm.list(),["V000","V001"])
                self.assertEqual(c.budget.snapshot()["used"]["meta"],3)
            issues=read(c.work/"decisions/D0001/plan-issues-0.json")["issues"]
            self.assertEqual({x["path"] for x in issues},{"history_refs","options[0].mechanism","options[1].mechanism"})
