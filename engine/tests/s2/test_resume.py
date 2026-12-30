from tests.s2.helpers import Case
from a11v09.s2.campaign import CampaignController
from a11v09.core import RestoreConflict
class Resume(Case):
    def test_S31_stale_writer(self):
        c=self.controller();other=CampaignController(c.work)
        c.budget.reserve("meta","test","key","h")
        with self.assertRaises(RestoreConflict):other.run()
        recovered=CampaignController(c.work);self.assertEqual(recovered.budget.snapshot()["used"]["meta"],1)
