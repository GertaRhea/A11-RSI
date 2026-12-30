import unittest,os
from tests.s2.helpers import Case
from a11v09.s2.smoke_receipts import verify_smoke
from a11v09.s2.campaign import CampaignController
class SmokeReceipts(Case):
    def test_S36_fixture_rejected(self):
        self.assertEqual(verify_smoke(self.controller())["status"],"blocked")
    @unittest.skipUnless(os.environ.get("A11_S2_SMOKE_WORK"),"No real smoke work supplied")
    def test_S36_real_smoke(self):
        self.assertEqual(verify_smoke(CampaignController(os.environ["A11_S2_SMOKE_WORK"]))["status"],"passed")
