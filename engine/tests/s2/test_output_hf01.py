from tests.s2.helpers import Case
from a11v09.s2.task import TaskRunner, grading_hint, OUTPUT_CONTRACT
from a11v09.s2.adapters.registry import SPECS, build_adapter
from a11v09.core import IntegrityError
from unittest.mock import patch

class OutputChecks(Case):
    def test_repair_all_adapters(self):
        c=self.controller()
        c.run()
        runner=TaskRunner(c)
        for task in SPECS:
            with self.subTest(task=task.alias):
                c.adapter=build_adapter(dict(preset="offline",task_id=task.task_id,seed=42),{})
                c.spec["task_id"]=task.task_id
                d=self.root/task.alias
                c.adapter.materialize(d,"L1","search")
                for name in ("train.csv","dev.csv","test.csv"):
                    self.assertTrue((d/name).is_file())
                prev=dict(attempt=1,error_type="grading_failed",diagnostic={"output_hint":"Expected 3524 rows."})
                text=runner.make_prompt("V000",dict(action="repair",parent_attempt=1),[prev],2,[])["prompt"]
                self.assertIn(c.adapter.task_contract(),text)
                self.assertIn(OUTPUT_CONTRACT,text)
                self.assertIn("OUTPUT CHECK: Expected 3524 rows.",text)

    def test_counts_order_no_raw_ids(self):
        p=self.root/"dev_predictions.csv"
        p.write_text("id,x\n"+"private-id,1\n"*3596)
        hint=grading_hint(p,[dict(id="a")]*3524,"dev.csv")
        self.assertIn("3524",hint)
        self.assertIn("3596",hint)
        self.assertNotIn("private-id",hint)
        p.write_text("id,x\nb,1\na,1\n")
        self.assertIn("order",grading_hint(p,[dict(id="a"),dict(id="b")],"dev.csv"))

    def test_failed_search(self):
        c=self.controller()
        from a11v09.s2.spooky import SpookyAdapter
        with patch.object(SpookyAdapter,"score_dev",side_effect=IntegrityError("sensitive")):
            c.run()
        import json
        records=[json.loads(p.read_bytes()) for p in (c.work/"executions").glob("*/receipt.json")]
        self.assertTrue(records)
        for r in records:
            if r["role"]=="search":
                self.assertEqual(r["status"],"grading_failed")
                self.assertIn("dev.csv",r["diagnostic"]["output_hint"])
                self.assertNotIn("sensitive",str(r))
