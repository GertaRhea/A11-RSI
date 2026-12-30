from tests.s2.helpers import Case
from a11v09.core import read,IntegrityError
class Policy(Case):
    def test_S25_once_and_no_rows(self):
        c=self.controller();c.root();row=c.service.evaluate("V000","L1")
        self.assertEqual(row["status"],"done")
        self.assertEqual(c.service.evaluate("V000","L1"),row)
        receipts=list(c.work.glob("evaluations/*/*/policy_receipt.json"));self.assertEqual(len(receipts),1)
        for p in c.work.glob("executions/*/intent.json"):
            if read(p)["role"]=="policy":self.assertFalse((p.parent/"output/submission.csv").exists())
    def test_S26_roles(self):
        c=self.controller()
        with self.assertRaises(IntegrityError):c.adapter.materialize(self.root/"bad","L1","test_export")
