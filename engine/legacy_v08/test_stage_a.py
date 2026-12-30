import tempfile
import unittest
from pathlib import Path

import campaign
from a11v08 import demo
from a11v08.group import execute_group
from a11v08.manifest import load_manifest
from a11v08.storage import lock, read, save
from a11v08.transport import ModelError


class Interrupted(Exception):
    pass


class StageA(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.manifest = demo.make_demo(Path(temp.name) / 'demo')
        self.protocol = load_manifest(self.manifest)
        self.job = self.protocol['groups'][0]
        self.root = Path(self.protocol['output_root'])
        self.group = self.root / self.job['run_id']
        self.calls = []

    def transport(self, profile, prompt, timeout, attempt):
        self.calls.append(attempt)
        return demo.transport(profile, prompt, timeout, attempt)

    def run_group(self, when=None, resume=False, **kwargs):
        def fail(stage):
            if stage == when:
                raise Interrupted(stage)
        return execute_group(self.protocol, self.job, self.transport, demo.executor,
                             resume=resume, hook=fail, **kwargs)

    def test_default_and_invalid_manifest(self):
        campaign.main([str(self.manifest)])
        self.assertFalse(self.root.exists())
        config = read(self.manifest)
        config['groups'][1]['run_id'] = config['groups'][0]['run_id']
        save(self.manifest, config)
        with self.assertRaisesRegex(ValueError, 'Duplicate run_id'):
            load_manifest(self.manifest)
        config['groups'][0]['task'] = 'nonsense'
        save(self.manifest, config)
        with self.assertRaisesRegex(ValueError, 'Unknown task'):
            load_manifest(self.manifest)

    def test_exclusive_lock(self):
        file = self.root / '.locks' / 'demo-1.lock'
        with lock(file):
            with self.assertRaisesRegex(ValueError, 'active process'):
                self.run_group()

    def test_first_failure_and_tie(self):
        result = self.run_group()
        self.assertEqual(result['model_requests'], 0)
        self.assertEqual(result['first_status'], 'truncated')
        self.assertEqual(read(self.group / 'frozen.json')['attempt']['attempt'], 2)
        self.assertEqual(self.calls, [1, 2, 3])

    def test_request_reservation_never_reissued(self):
        with self.assertRaises(Interrupted):
            self.run_group('request_reserved')
        result = self.run_group(resume=True)
        self.assertEqual(self.calls, [2, 3])
        self.assertEqual(result['first_status'], 'unknown_request')
        self.assertEqual(len(read(self.group / 'request_ledger.json')), 3)

    def test_response_recovered_without_resending(self):
        with self.assertRaises(Interrupted):
            self.run_group('response_written')
        result = self.run_group(resume=True)
        self.assertEqual(result['first_status'], 'truncated')
        self.assertEqual(self.calls, [1, 2, 3])

    def test_pre_reservation_recovery(self):
        with self.assertRaises(Interrupted):
            self.run_group('before_reserve')
        self.run_group(resume=True)
        self.assertEqual(self.calls, [1, 2, 3])

    def test_execution_and_score_recovery(self):
        with self.assertRaises(Interrupted):
            self.run_group('execution_started')
        self.assertEqual(self.calls, [1, 2])
        # Stop after the second candidate has been scored and committed.
        def scored(stage):
            if stage == 'persist':
                raise Interrupted(stage)
        with self.assertRaises(Interrupted):
            execute_group(self.protocol, self.job, self.transport, demo.executor,
                          resume=True, hook=scored)
        result = self.run_group(resume=True)
        self.assertEqual(self.calls, [1, 2, 3])
        self.assertEqual(result['dev_score'], 1)

    def test_expired_checkpoint_keeps_scored_candidate(self):
        def after_scoring(stage):
            if stage == 'persist' and len(self.calls) == 2:
                raise Interrupted(stage)
        with self.assertRaises(Interrupted):
            execute_group(self.protocol, self.job, self.transport, demo.executor,
                          clock=lambda: 1000, hook=after_scoring)
        result = self.run_group(resume=True, clock=lambda: 2000)
        self.assertEqual(result['dev_score'], 1)
        self.assertEqual(result['stop_reason'], 'deadline')
        self.assertEqual(self.calls, [1, 2])

    def test_changed_policy_or_data_blocks_resume(self):
        with self.assertRaises(Interrupted):
            self.run_group('request_reserved')
        self.job['policy'] = {**self.job['policy'], 'feedback': 'compact'}
        with self.assertRaisesRegex(ValueError, 'protocol or inputs'):
            self.run_group(resume=True)

    def test_authorization_and_rate_limit_pause(self):
        for category, index in [('unauthorized', 0), ('rate_limited', 1)]:
            job = self.protocol['groups'][index]
            def failure(*args):
                raise ModelError(category)
            result = execute_group(self.protocol, job, failure, demo.executor)
            self.assertEqual(result['stop_reason'], category)
            self.assertEqual(result['requests_reserved'], 1)
            self.assertFalse(result['valid'])
            self.assertTrue(result['paused'])

    def test_rate_limit_recovery_never_resends(self):
        def failure(*args):
            raise ModelError('rate_limited', 75)
        execute_group(self.protocol, self.job, failure, demo.executor, clock=lambda: 1000)
        with self.assertRaisesRegex(ValueError, 'backoff'):
            self.run_group(resume=True, clock=lambda: 1010)
        result = self.run_group(resume=True, clock=lambda: 1080)
        self.assertEqual(self.calls, [2, 3])
        self.assertTrue(result['valid'])


if __name__ == '__main__':
    unittest.main()
