from tests.s2.helpers import Case
from a11v09.s2.context import legal_memory_view,freeze_selected_memory,DEFAULT_BANK
from a11v09.core import IntegrityError, save, sha
class Memory(Case):
    def setUp(self):
        super().setUp()
        evidence=self.root/'synthetic-evidence.json'
        save(evidence,{'source':'synthetic test fixture'})
        self.bank=self.root/'bank.json'
        entries=[{'id':f'M{i}', 'source_competitions':['leaf-classification' if i<8 else 'spooky-author-identification'], 'evidence_status':'observed', 'evidence':{'file':evidence.name,'sha256':sha(evidence)}, 'statement':'Synthetic memory test'} for i in range(9)]
        save(self.bank,{'entries':entries})
    def test_public_default_empty(self):
        self.assertEqual(legal_memory_view(DEFAULT_BANK,'AUTO')['entries'],[])
    def test_S09_modes(self):
        off=legal_memory_view(self.bank,"OFF"); auto=legal_memory_view(self.bank,"AUTO")
        self.assertEqual(off["entries"],[]);self.assertEqual(len(auto["entries"]),8)
        self.assertTrue(all("spooky-author-identification" not in r["source_competitions"] for r in auto["entries"]))
        mid=auto["entries"][0]["id"]
        with self.assertRaises(IntegrityError):freeze_selected_memory(auto,[mid],"root",root=True)
        with self.assertRaises(IntegrityError):freeze_selected_memory(legal_memory_view(self.bank,"META_ONLY"),[mid],"bad")
    def test_S10_order(self):
        auto=legal_memory_view(self.bank,"AUTO")
        ids=[r["id"] for r in auto["entries"][:2]]
        self.assertEqual(freeze_selected_memory(auto,ids,"x")["text_hash"],freeze_selected_memory(auto,list(reversed(ids)),"y")["text_hash"])
        with self.assertRaises(IntegrityError):freeze_selected_memory(auto,["fake"],"bad")
