from tests.s2.helpers import Case
from a11v09.s2.config import load_spec,ROOT,freeze_spec
from a11v09.s2.contracts import parse_strict
from a11v09.core import ConfigError,RestoreConflict
from a11v09.s2.campaign import CampaignController
class Protocol(Case):
    def test_S01_strict(self):
        self.assertEqual(load_spec(ROOT/"configs/s2/spooky.offline.json")["limits"]["L2"]["max_calls"],0)
        for text in ('{"preset":"offline","x":1}','{"preset":"offline","preset":"smoke"}','{"preset":"offline","seed":NaN}'):
            f=self.root/"config.json";f.write_text(text)
            with self.assertRaises(ConfigError):load_spec(f)
    def test_S02_identity(self):
        c=self.controller(); self.assertEqual(CampaignController(c.work).state["identity"],c.state["identity"])
        from a11v09.core import save
        spec=dict(c.spec,seed=999);save(c.work/"protocol.json",spec)
        with self.assertRaises(RestoreConflict):CampaignController(c.work)
