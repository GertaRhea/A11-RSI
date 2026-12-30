from tests.s2.helpers import Case
from a11v09.core import AdmissionError
class Versions(Case):
    def test_S27_pending(self):
        c=self.controller();c.root()
        self.assertFalse(c.eligible("V000"))
        with self.assertRaises(AdmissionError):c.vm.activate("V000","premature")
        c.service.evaluate("V000","L1")
        self.assertTrue(c.eligible("V000"))
        c.vm.activate("V000","eligible")
