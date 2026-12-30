from tests.s2.helpers import Case
from a11v09.s2.task import EarlyStopState,next_action
class Task(Case):
    def test_S21_strategies(self):
        h=[{"attempt":1,"parent_attempt":None,"valid":True,"dev_score":.4,"status":"valid"},{"attempt":2,"parent_attempt":1,"valid":True,"dev_score":.5,"status":"valid"}]
        self.assertEqual(next_action("greedy",h)["parent_attempt"],1)
        self.assertEqual(next_action("independent",h)["parent_attempt"],None)
        self.assertEqual(next_action("oneshot",h)["action"],"draft")
        self.assertEqual(next_action("tree",h)["action"],"draft")
    def test_S22_progress(self):
        e=EarlyStopState()
        for x in (.4,.39996,.39994,.39993):e.update(x)
        self.assertEqual(e.best_raw,.39993);self.assertIn("dev_stagnation",e.reasons())
        e=EarlyStopState()
        for x in (.4,.39996,.39988):e.update(x)
        self.assertEqual(e.stale_valid,0)
        for _ in range(3):e.update(None)
        self.assertIn("candidate_failures",e.reasons());e.update(.3997);self.assertEqual(e.consecutive_failures,0)
