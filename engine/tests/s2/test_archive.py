from tests.s2.helpers import Case
from a11v09.s2.report import backup,restore,incremental
from a11v09.archive import verify
from a11v09.core import read,IntegrityError,RestoreConflict
class Archive(Case):
    def test_S32_split_missing_and_restore(self):
        c=self.controller();c.root()
        dest=self.root/"backup"
        r=incremental(c,dest);self.assertEqual(r["sequence"],1)
        self.assertEqual(incremental(c,dest),r)
        bundle=backup(c,dest,32768)
        self.assertEqual(verify(bundle)["status"],"verified")
        piece=read(bundle)["parts"][0]["name"]
        (bundle.parent/piece).unlink()
        with self.assertRaises((IntegrityError,OSError,ValueError)):verify(bundle)
        full=backup(c,dest)
        restore(full,self.root/"fresh")
        with self.assertRaises(RestoreConflict):restore(full,self.root/"fresh")
