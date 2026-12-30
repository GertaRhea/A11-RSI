from tests.s2.helpers import Case
from a11v09.core import AdmissionError,IntegrityError
from a11v09.s2.meta import fixture_meta
class Changes(Case):
    def test_S13_scope(self):
        c=self.controller();c.root();v=c.vm.get("V000")
        plan={"decision_id":"D0001","target_files":["prompts/generate.md"],"parent_id":"V000"}
        change={"decision_id":"D0001","parent_id":"V000","parent_hash":v["harness_hash"],"writes":[{"path":"prompts/generate.md","reason":"test","content":"Generate."}],"deletes":[],"policy_update":None,"extension_cases":[]}
        self.assertEqual(c.changes.validate_scope(plan,change,v),["prompts/generate.md"])
        change["writes"][0]["path"]="../evil.py"
        with self.assertRaises(IntegrityError):c.changes.validate_scope(plan,change,v)
    def test_S14_dependencies(self):
        c=self.controller()
        contract={"input":{"type":"object","properties":{"columns":{"type":"integer"}}},"output":{"type":"object","properties":{}}}
        specs=[{"kind":"tools","id":"x","contract":contract},{"kind":"hooks","id":"h","dependencies":["x"],"contract":contract}]
        c.changes.check_dependencies(self.root,specs)
        with self.assertRaises(AdmissionError):c.changes.check_dependencies(self.root,specs[1:])

