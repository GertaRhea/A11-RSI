import tempfile
import time
import unittest
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from pathlib import Path

from a11v09.core import AdmissionError, BudgetExhausted, ConfigError, IntegrityError, RestoreConflict, read, save
from a11v09.harness import create_template
from a11v09.runtime import Controller

SPOOKY = "spooky-author-identification"
LEAF = "leaf-classification"


class RC13Corrections(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / "work"
        Controller.init(self.work)
        self.template = self.root / "template"
        create_template(self.template)
        self.now = time.time()
        self.c = Controller(self.work, clock=lambda: self.now)
        self.c.vm.create(self.template)

    def test_A1_second_fresh_search_cannot_refresh_budget(self):
        a = self.c.evaluate("V000", SPOOKY, "L1", .1)
        self.assertEqual(a["usage"]["calls"], 3)
        self.now += 100
        with self.assertRaises((ConfigError, BudgetExhausted)):
            self.c.evaluate("V000", SPOOKY, "L1", .3)
        self.assertEqual(self.c.evaluate("V000", SPOOKY, "L1", .1), a)
        self.assertEqual(len(list((self.work/'evaluations/V000').iterdir())), 1)

    def test_A1_invalid_initial_ratio_and_restart(self):
        with self.assertRaisesRegex(ConfigError, 'first ratio'):
            self.c.evaluate("V000", SPOOKY, "L1", .3)
        self.assertFalse((self.work/'evaluations').exists())
        a = self.c.evaluate("V000", SPOOKY, "L1", .1)
        restarted = Controller(self.work, clock=lambda: self.now + 100)
        with self.assertRaisesRegex(ConfigError, 'first ratio'):
            restarted.evaluate("V000", SPOOKY, "L1", 1.)
        with self.assertRaises(RestoreConflict):
            restarted.evaluate("V000", SPOOKY, "L1", .1, strategy='oneshot')
        self.assertEqual(restarted.evaluate("V000", SPOOKY, "L1", .1), a)

    def test_A2_replay_and_refine_exhausted(self):
        a = self.c.evaluate("V000", SPOOKY, "L1", .1)
        self.now += 100
        b = self.c.evaluate("V000", SPOOKY, "L1", .3, 'replay', a)
        self.assertEqual(b['frozen']['code_sha256'], a['frozen']['code_sha256'])
        self.assertEqual(b['usage']['calls'], 0)
        self.assertEqual(b['deadline'], a['deadline'])
        with self.assertRaises(BudgetExhausted):
            self.c.evaluate("V000", SPOOKY, "L1", .3, 'refine', a)

    def test_A2_refine_remaining_idempotent_and_single_claim(self):
        a = self.c.evaluate("V000", SPOOKY, "L1", .1, strategy='oneshot')
        b = self.c.evaluate("V000", SPOOKY, "L1", .3, 'refine', a)
        self.assertEqual(a['usage']['calls'] + b['usage']['calls'], 2)
        self.assertEqual(b['deadline'], a['deadline'])
        self.assertEqual(self.c.evaluate("V000", SPOOKY, "L1", .3, 'refine', a), b)
        with self.assertRaises(BudgetExhausted):
            self.c.evaluate("V000", SPOOKY, "L1", 1., 'refine', a)

    def test_A3_concurrent_fresh_ratios(self):
        entered, release = Event(), Event()
        def wait_at_reservation(stage):
            if stage == 'request_reserved' and not entered.is_set():
                entered.set()
                if not release.wait(20):
                    raise TimeoutError('test barrier')
        with ThreadPoolExecutor(max_workers=1) as pool:
            run = pool.submit(Controller(self.work, clock=lambda: self.now, fault=wait_at_reservation).evaluate,
                              'V000', SPOOKY, 'L1', .1)
            try:
                self.assertTrue(entered.wait(20))
                with self.assertRaisesRegex(ConfigError, 'first ratio'):
                    Controller(self.work).evaluate('V000', SPOOKY, 'L1', .3)
                with self.assertRaises(RestoreConflict):
                    Controller(self.work).evaluate('V000', SPOOKY, 'L1', .1)
            finally:
                release.set()
            self.assertEqual(run.result(timeout=30)['usage']['calls'], 3)

    def test_A4_leaf_and_L2(self):
        leaf = self.c.evaluate('V000', LEAF, 'L1', .5, strategy='independent')
        self.assertEqual(leaf['status'], 'done')
        full = self.c.evaluate('V000', SPOOKY, 'L2', 1.)
        self.assertEqual(full['status'], 'done')
        self.assertEqual(full['deadline']-self.now, 3600)

    def test_B1_leaf_does_not_satisfy_required_evaluation(self):
        leaf = self.c.evaluate("V000", LEAF, "L1", .5, strategy="independent")
        self.assertEqual(leaf["status"], "done")
        with self.assertRaises(AdmissionError):
            self.c.vm.activate("V000", "review")
        self.assertFalse((self.work / "active.json").exists())
        self.assertEqual(self.c.vm.rebuild()["nodes"][0]["pending_evaluation"]["task"], SPOOKY)
        result = subprocess.run([sys.executable,'-B','-m','a11v09.cli','rollback',
                                 '--work',str(self.work),'--version','V000'],capture_output=True,text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn('Required evaluation not complete',result.stderr)
        self.assertFalse((self.work/'active.json').exists())

    def test_B2_no_valid_ends_queue_but_cannot_activate(self):
        result = self.c.evaluate('V000', SPOOKY, 'L1', .1, responses=[{'variant':'truncated'}])
        self.assertEqual(result['status'], 'no_valid')
        self.assertEqual(self.c.evaluate_pending(), [])
        with self.assertRaisesRegex(AdmissionError,'without a valid'):
            self.c.vm.activate('V000','no valid')
        self.assertFalse((self.work/'active.json').exists())

    def test_B2_identity_and_frozen_artifact(self):
        result = self.c.evaluate('V000', SPOOKY, 'L1', .1)
        path = self.work/'evaluations/V000'/result['evaluation_id']/'evaluation.json'
        save(path,dict(result,common_hash='bad'))
        with self.assertRaises(IntegrityError):
            self.c.vm.activate('V000','forged')
        self.assertFalse((self.work/'active.json').exists())
        save(path,result)
        (self.work/result['frozen']['prediction_ref']).unlink()
        with self.assertRaises(IntegrityError):
            self.c.vm.activate('V000','missing')
        self.assertFalse((self.work/'active.json').exists())

    def test_B3_valid_rollback_and_failed_activation_preserves_pointer(self):
        self.c.evaluate('V000', SPOOKY, 'L1', .1)
        self.c.vm.activate('V000','baseline')
        active = (self.work/'active.json').read_bytes()
        (self.template/'prompts/generate.md').write_text('New {context}',encoding='utf-8')
        self.c.vm.create(self.template,'V000')
        self.c.evaluate('V001', LEAF, 'L1', .5, strategy='independent')
        events = (self.work/'logs/evolution.jsonl').read_bytes()
        with self.assertRaises(AdmissionError):
            self.c.vm.activate('V001','premature')
        self.assertEqual((self.work/'active.json').read_bytes(),active)
        self.assertEqual((self.work/'logs/evolution.jsonl').read_bytes(),events)
        self.c.evaluate('V001', SPOOKY, 'L1', .1)
        self.c.vm.activate('V001','select')
        self.c.vm.activate('V000','rollback')
        self.assertEqual(read(self.work/'active.json'),{'version_id':'V000','reason':'rollback'})
        self.assertEqual(self.c.vm.rebuild()['active'],'V000')
