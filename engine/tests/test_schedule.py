import tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from a11v09.runtime import Controller

class Schedule(unittest.TestCase):
    def test_restart_interval_retry_and_finish(self):
        with tempfile.TemporaryDirectory() as d:
            work = Path(d)/'run'
            Controller.init(work)
            cursor = Path(d)/'run_backups/incremental_cursor.json'
            c = Controller(work, auto_backup=True)
            self.assertEqual(c.backup_checkpoint()['sequence'], 1)
            before = cursor.read_bytes()
            now = cursor.stat().st_mtime
            c = Controller(work, clock=lambda:now+899, auto_backup=True)
            (work/'note.txt').write_text('changed')
            self.assertIsNone(c.backup_checkpoint())
            c.clock = lambda:now+900
            with patch('a11v09.archive.incremental',side_effect=OSError):
                with self.assertRaises(OSError):
                    c.backup_checkpoint()
            self.assertEqual(cursor.read_bytes(),before)
            self.assertEqual(c.backup_checkpoint()['sequence'],2)
            self.assertEqual(c.backup_checkpoint(finished=True)['sequence'],2)
            (work/'note.txt').write_text('finished')
            c.clock = lambda:cursor.stat().st_mtime
            self.assertEqual(c.backup_checkpoint(finished=True)['sequence'],3)
