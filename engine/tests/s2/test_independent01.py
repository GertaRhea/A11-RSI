from tests.s2 import test_stage3 as fixtures
from tests.s2.helpers import Case
from unittest.mock import patch
from a11v09.s2 import meta
from a11v09.s2.model_gateway import wire_payload
from a11v09.s2.config import resolve_run_spec
from a11v09.core import read,ConfigError
from a11v09.s2.task import next_action

class Independent(Case):
    def test_controls(self):
        self.assertEqual(resolve_run_spec("jigsaw","pilot")["initial"]["strategy"],"greedy")
        with self.assertRaises(ConfigError):
            resolve_run_spec("jigsaw","pilot",overrides={"initial_strategy":"bad"})
        rows=[dict(status="valid",valid=True,dev_score=1,attempt=1)]
        self.assertIsNone(next_action("independent",rows,True)["parent_attempt"])
        self.assertEqual(next_action("greedy",rows,True)["parent_attempt"],1)

    def test_parent_seed(self):
        original=meta.fixture_meta
        def seeded(payload):
            obj=original(payload)
            if obj.get("action")=="create_child":obj["inheritance_mode"]="parent_best"
            return obj
        c=fixtures.Stage3.make(self,overrides={"initial_strategy":"independent","max_children":1})
        with patch.object(meta,"fixture_meta",seeded):
            self.assertEqual(c.run()["status"],"sealed")
        self.assertEqual(len(c.evals),2)
        for eid in c.evals:
            rows=[read(c.work/"requests"/(r["request_id"]+"-payload.json"))["payload"] for r in c.state["requests"].values() if r["purpose"]=="generate" and r["evaluation_id"]==eid]
            self.assertEqual([x["attempt_number"] for x in rows],[1,2,3])
            for x in rows:
                self.assertTrue(x["independent_draft"])
                self.assertEqual(wire_payload(x),wire_payload(rows[0]))
                self.assertEqual("BEGIN SEED " in x["prompt"],eid!="V000-L1")
