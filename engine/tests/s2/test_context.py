from tests.s2.helpers import Case
from a11v09.core import IntegrityError
class Context(Case):
    def test_S08_allowlist(self):
        c=self.controller();c.root()
        s=c.context.build([],["record_only"])
        self.assertEqual(s["tree_summary"][0]["version_id"],"V000")
        self.assertNotIn("policy_labels",str(s))
        with self.assertRaises(IntegrityError):c.context.read_allowed_artifact("V000","../../protocol.json")
