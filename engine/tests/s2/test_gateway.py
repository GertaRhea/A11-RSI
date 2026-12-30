from tests.s2.helpers import Case
from a11v09.s2.model_gateway import normalize_usage
from a11v09.core import RestoreConflict
class Gateway(Case):
    def test_S06_unknown_no_replay(self):
        c=self.controller()
        r=c.budget.reserve("meta","test","key","h"); c.budget.mark_sent(r)
        self.assertEqual(c.budget.snapshot()["unknown"],[r["request_id"]])
        with self.assertRaises(RestoreConflict):c.budget.reserve("meta","test","new","h")
        c.budget.reconcile(r["request_id"],retry=True)
        n=c.budget.reserve("meta","test","key","h")
        self.assertNotEqual(n["request_id"],r["request_id"])
        self.assertEqual(n["retry_of"],r["request_id"])
    def test_S07_response_durable(self):
        c=self.controller()
        x=c.gateway.call("task","generate",{"attempt_number":1},"key","V000-L1")
        y=c.gateway.call("task","generate",{"attempt_number":1},"key","V000-L1")
        self.assertEqual(x,y); self.assertEqual(c.budget.snapshot()["used"]["task"],1)
        u=normalize_usage({"completion_tokens":10,"completion_tokens_details":{"reasoning_tokens":7}})
        self.assertEqual(u["output_tokens"],10);self.assertIsNone(u["actual_cost"])
