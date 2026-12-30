from tests.s2.helpers import Case
from a11v09.s2.observations import build,project
from a11v09.s2.task import EarlyStopState
from a11v09.s2.behavior import diagnostic_section,diagnostic_check
from a11v09.core import AdmissionError,read

class Observations(Case):
    def test_B01_B02_projection(self):
        c=self.controller();c.root()
        view=build(c,[],1,"greedy","draft",EarlyStopState(),c.clock()+100)
        self.assertFalse(view["code_available"]);self.assertFalse(view["run_available"])
        self.assertIsNone(view["best_dev"]);self.assertNotIn("policy_score",view)
        self.assertEqual(project(view,{"type":"object","properties":{"columns":{"type":"integer"}}}),{"columns":view["columns"]})
        with self.assertRaises(AdmissionError):project(view,{"type":"object","properties":{"policy_score":{"type":"number"}}})
        with self.assertRaises(AdmissionError):project(view,{"type":"object","properties":{"best_dev":{"type":"number"}}})
    def test_B03_B04_single_diagnostic_and_unknown(self):
        c=self.controller();c.root()
        e={"id":"abc","effect":{"diagnostic":"bounded diagnostic"}}
        self.assertEqual(diagnostic_section([e,e]).count("bounded diagnostic"),1)
        req=c.service.task.make_prompt("V000",{"action":"draft","parent_attempt":None},[],1,[e,e])
        self.assertEqual(req["prompt"].count("bounded diagnostic"),1)
        self.assertEqual(diagnostic_check(c,[e],"R99999")["verdict"],"unknown")
        receipt=c.gateway.call("task","generate",req,"V000-L1-A01","V000-L1")
        self.assertEqual(diagnostic_check(c,[e],receipt["request_id"])["verdict"],"verified")
    def test_V02_summary(self):
        c=self.controller();c.root();r=c.service.evaluate("V000","L1")
        summary=read(c.work/r["behavior_summary_ref"])
        self.assertEqual(summary["evaluation_id"],"V000-L1")
        self.assertTrue(summary["checks"])
        c.service.verify_receipt(r)

    def test_B05_timeout_and_unavailable_usage(self):
        c=self.controller();c.root()
        v=build(c,[],1,"greedy","draft",EarlyStopState(),c.clock()+10,{"valid":False,"dev_score":None,"error_type":"execution_timeout"},{"status":"execution_timeout","elapsed_seconds":1.})
        self.assertTrue(v["run_timeout"]);self.assertFalse(v["last_usage_available"])
        self.assertEqual(v["remaining_calls"],4)
