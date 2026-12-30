"""Offline B2 fixtures. No transport beyond deterministic model responses."""
from unittest.mock import patch
from tests.s2.helpers import Case
from tests.s2.test_stage3 import Stage3 as _Stage3
from a11v09.s2 import meta
from a11v09.core import read,AdmissionError,sha
make=_Stage3.make
del _Stage3

class B2(Case):
    def run_child(self,joint):
        c=make(self,overrides={"initial_strategy":"independent","max_children":1})
        original=meta.fixture_meta
        seen=set()
        def respond(payload):
            obj=original(payload)
            if payload["phase"]=="plan" and obj.get("action")=="create_child":
                for k in ("template","reflection"):
                    self.assertIn("future, different competitions",payload[k])
                self.assertIn("may coordinate several modules",payload["template"])
                self.assertIn("evidence_directory",payload["investigation"])
                seen.add("plan")
                if joint:obj["target_files"].append("policy/strategy.json")
            if payload["phase"]=="implement":
                self.assertIn("coordinated edits",payload["template"])
                seen.add("implement")
                if joint:obj["policy_update"]={"strategy":"greedy"}
            return obj
        with patch.object(meta,"fixture_meta",respond):
            self.assertEqual(c.run()["status"],"sealed")
        self.assertEqual(seen,{"plan","implement"})
        root=c.vm.root
        self.assertEqual(c.vm.get("V001")["parent_id"],"V000")
        p=root/"V000"/"harness"
        q=root/"V001"/"harness"
        self.assertNotEqual(sha(p/"prompts/generate.md"),sha(q/"prompts/generate.md"))
        self.assertEqual(read(p/"policy/strategy.json")["strategy"],"independent")
        strategy="greedy" if joint else "independent"
        self.assertEqual(read(q/"policy/strategy.json")["strategy"],strategy)
        a=read(c.work/"evaluations/V001/V001-L1/attempts/A03.json")
        self.assertEqual(a["strategy"],strategy)
        self.assertEqual(a["parent_attempt"] is not None,joint)
        self.assertTrue(c.evals["V001-L1"]["valid_candidates"])
        return c

    def test_joint(self):
        self.run_child(True)

    def test_single_and_scope(self):
        c=self.run_child(False)
        v=c.vm.get("V000")
        plan={"decision_id":"D0001","target_files":["prompts/generate.md"],"parent_id":"V000"}
        change={"decision_id":"D0001","parent_id":"V000","parent_hash":v["harness_hash"],
                "writes":[],"deletes":[],"policy_update":{"strategy":"tree"},"extension_cases":[]}
        with self.assertRaisesRegex(AdmissionError,"undeclared policy"):
            c.changes.validate_scope(plan,change,v)
