import tempfile,unittest
from pathlib import Path
from a11v09.s2.campaign import CampaignController
from a11v09.s2.config import ROOT
class Case(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
    def controller(self,clock=None):
        args={"clock":clock} if clock else {}
        return CampaignController.init(self.root/"work",ROOT/"configs/s2/spooky.offline.json",**args)
