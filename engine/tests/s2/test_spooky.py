from tests.s2.helpers import Case
from a11v09.core import IntegrityError
from a11v09.s2.spooky import SpookyAdapter
from a11v09.data import write_predictions
class Spooky(Case):
    def test_S19_nested(self):
        c=self.controller(); a=c.adapter
        self.assertLess(len(a.train[".3"]),len(a.train["1.0"]))
        a.materialize(self.root/"inputs","L1","search")
        self.assertNotIn("author",(self.root/"inputs/test.csv").read_text().splitlines()[0])
        a.dev.append(dict(a.train["1.0"][0]))
        with self.assertRaises(IntegrityError):a.verify()
    def test_S20_validation(self):
        c=self.controller(); a=c.adapter
        p=self.root/"pred.csv"; rows=[dict(id=r["id"],**{cl:1/3 for cl in a.classes}) for r in a.dev]
        write_predictions(p,rows,a.classes)
        import math
        self.assertAlmostEqual(a.score_dev(p),math.log(3))
        rows[0]["EAP"]=.99; write_predictions(p,rows,a.classes)
        with self.assertRaises(IntegrityError):a.score_dev(p)
