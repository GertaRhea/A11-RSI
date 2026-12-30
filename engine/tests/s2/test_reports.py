from tests.s2.helpers import Case
from a11v09.s2.report import export_campaign
class Reports(Case):
    def test_S33_html_and_nulls(self):
        c=self.controller();c.root();r=export_campaign(c)
        html=(c.work/"reports/version_tree.html").read_text(encoding="utf-8")
        self.assertIn("V000",html); self.assertIn("<details>",html); self.assertNotIn("<script>",html)
        self.assertEqual(r["nodes"],1)
        self.assertIn("real smoke",(c.work/"reports/missing_evidence.csv").read_text(encoding="utf-8-sig"))
