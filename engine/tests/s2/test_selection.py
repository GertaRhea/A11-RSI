from tests.s2.helpers import Case
from a11v09.s2.evaluation import rank_l2,compare
class Selection(Case):
    def test_S30_same_tier_and_ties(self):
        base=dict(tier="L2",version_id="V000",status="done",policy_score=.4,submission_ref="x",common_hash="a")
        other=dict(base,version_id="V001",policy_score=.399999999)
        self.assertEqual(rank_l2([base,other])["version_id"],"V000")
        other["policy_score"]=.39;self.assertEqual(rank_l2([base,other])["version_id"],"V001")
        self.assertTrue(compare(other,base)["comparable"])
        other["common_hash"]="b";self.assertFalse(compare(other,base)["comparable"])
