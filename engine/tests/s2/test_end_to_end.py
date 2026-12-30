from tests.s2.helpers import Case
from a11v09.s2.campaign import CampaignController
from a11v09.s2.report import backup,restore
from a11v09.core import read,IntegrityError,RestoreConflict
class EndToEnd(Case):
    def test_S28_S29_S35_full_offline(self):
        c=self.controller();result=c.run()
        self.assertEqual(result["status"],"sealed",result.get("stop_reason"))
        self.assertEqual(result["budget"]["slots"],5)
        self.assertEqual(result["valid_l2_children"],2)
        self.assertEqual(c.evals["V000-L2"]["frozen_code_sha256"],c.evals["V000-L1"]["frozen_code_sha256"])
        self.assertTrue(any(c.vm.admission(v)["status"]=="rejected" for v in c.vm.list()))
        self.assertTrue(all(r["source"]=="offline_fixture" for r in c.evals.values()))
        self.assertTrue(all(x["role"]!="task" or x["evaluation_id"].endswith("-L1") for x in c.state["requests"].values()))
        before=c.state["requests"].copy()
        self.assertEqual(CampaignController(c.work).resume()["status"],"sealed")
        self.assertEqual(CampaignController(c.work).state["requests"],before)
        bundle=backup(c,self.root/"backups")
        receipt=restore(bundle,self.root/"restored")
        recovered=CampaignController(self.root/"restored/work")
        self.assertEqual(recovered.state["requests"],before)
        self.assertEqual(read(recovered.work/"sealed/selection.json"),read(c.work/"sealed/selection.json"))
        self.assertTrue((recovered.work/"reports/version_tree.html").exists())
