from tests.s2.helpers import Case
from a11v09.core import digest,save,IntegrityError
from tools.grade_sealed import verify_seal,aggregate
class Grade(Case):
    def test_S34_fixture_and_tamper(self):
        f=self.root/"selection.json"
        o={"sealed":True,"source":"offline_fixture","winner_id":"V000","submissions":[{"version_id":"V000"}]};o["seal_hash"]=digest(o);save(f,o)
        with self.assertRaises(IntegrityError):verify_seal(f)
        o["source"]="real";save(f,o)
        with self.assertRaises(IntegrityError):verify_seal(f)
        result=aggregate({"baseline_id":"V000","winner_id":"V002"},{"V000":{"valid_submission":True,"any_medal":False,"above_median":True}})
        self.assertEqual(result["baseline"]["n"],1);self.assertEqual(result["evolved"]["coverage"],0)
