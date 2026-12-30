from tests.s2.helpers import Case
from a11v09.s2.changes import cases_for,simulate_extension,FIXTURE_GOOD_TOOL,FIXTURE_BAD_TOOL
from a11v09.core import AdmissionError,IsolationUnavailable
class Admission(Case):
    def test_S15_exact_cases(self):
        x={"kind":"tool","id":"x","cases":{s:{"input":{"columns":n},"expected":{"columns":n}} for s,n in (("normal",1),("boundary",0),("special",2))}}
        self.assertEqual(len(cases_for(x)),3)
        x["cases"].pop("special")
        with self.assertRaises(AdmissionError):cases_for(x)
    def test_S16_safe_fixture(self):
        self.assertEqual(simulate_extension(FIXTURE_GOOD_TOOL,{"columns":2}),{"columns":2})
        self.assertNotEqual(simulate_extension(FIXTURE_BAD_TOOL,{"columns":2}),{"columns":2})
        with self.assertRaises(IsolationUnavailable):simulate_extension("def run(p): return p",{})
