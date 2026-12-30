from tests.s2.helpers import Case
from a11v09.s2.meta import fixture_meta,validate_plan
from a11v09.core import AdmissionError,IntegrityError
class Meta(Case):
    def state(self,c):
        s=c.context.build([],["create_child"]);s["decision_id"]="D0001";s["eligible_parents"]=["V000"];s["allowed_artifacts"]=["V000"];return s
    def test_S11_one_goal(self):
        c=self.controller();s=self.state(c);p=fixture_meta({"phase":"plan","state":s})
        p["parent_id"]="V000";self.assertEqual(validate_plan(p,s)["chosen"],"P1")
        p["options"]=[]
        with self.assertRaises(AdmissionError):validate_plan(p,s)
    def test_S12_stale(self):
        c=self.controller();s=self.state(c);p=fixture_meta({"phase":"plan","state":s});p["state_hash"]="stale"
        with self.assertRaises(IntegrityError):validate_plan(p,s)
