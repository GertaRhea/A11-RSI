from tests.s2.helpers import Case
from a11v09.core import AdmissionError,IntegrityError
class Evaluation(Case):
    def test_S23_S24_eligibility(self):
        c=self.controller(); c.root()
        with self.assertRaises(AdmissionError):c.service.authorize_replay("V000")
        c.service.evaluate("V000","L1")
        l1=c.service.authorize_replay("V000")
        best=l1["best_attempt"]
        self.assertNotEqual(best,l1["final_attempt"])
        calls=c.budget.snapshot()["used"]["task"]
        l2=c.service.evaluate("V000","L2")
        self.assertEqual(c.budget.snapshot()["used"]["task"],calls)
        self.assertEqual(l1["frozen_code_sha256"],l2["frozen_code_sha256"])
        self.assertEqual(c.service.evaluate("V000","L2"),l2)
        from a11v09.core import read
        p=c.work/l1["frozen_ref"]; f=read(p); f["code_sha256"]="bad"
        from a11v09.core import save
        save(p,f)
        with self.assertRaises(IntegrityError):c.service.authorize_replay("V000")
