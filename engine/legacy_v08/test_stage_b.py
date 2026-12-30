import tempfile
import unittest
from pathlib import Path

from a11v08 import demo, live
from a11v08.group import execute_group
from a11v08.live_baseline import baseline
from a11v08.manifest import load_manifest
from a11v08.storage import read, save
from a11v08.tasks import LIVE, TASKS, read_csv, validate_submission


class StageB(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manifest = demo.make_demo(self.root / 'demo')
        self.raw = self.root / 'raw'
        self.data = self.root / 'live'
        demo.csv_write(self.raw / 'train.csv', ('id', 'feature', 'attrition'),
                       [(str(i), i % 2, i % 2) for i in range(24)])
        demo.csv_write(self.raw / 'test.csv', ('id', 'feature'), [('t1', 0), ('t2', 1)])
        demo.csv_write(self.raw / 'sample_submission.csv', ('id', 'attrition'), [('t1', 0), ('t2', 0)])

    def test_five_folds_and_review_inbox(self):
        live.prepare(self.raw, self.data)
        live.prepare(self.raw, self.root / 'same')
        self.assertEqual(read(self.data / 'data_manifest.json'), read(self.root / 'same/data_manifest.json'))
        config = read(self.manifest)
        job = {**config['groups'][0], 'task': LIVE, 'run_id': 'live-p0', 'data': str(self.data), 'max_calls': 1}
        config['groups'] = [job]
        save(self.manifest, config)
        protocol = load_manifest(self.manifest)
        observed = []
        def executor(code, inputs, output, log, timeout, threads):
            _, train = read_csv(inputs / 'train.csv')
            columns, dev = read_csv(inputs / 'dev.csv')
            self.assertNotIn('attrition', columns)
            self.assertFalse({row['id'] for row in train} & {row['id'] for row in dev})
            observed.extend(row['id'] for row in dev)
            return demo.executor(code, inputs, output, log, timeout, threads)
        result = execute_group(protocol, protocol['groups'][0],
                               lambda *args: {'content': 'pass', 'finish_reason': 'stop'}, executor)
        self.assertEqual(len(set(observed)), 24)
        self.assertEqual(len(observed), 24)
        self.assertEqual(result['dev_score'], 1)
        run = Path(protocol['output_root']) / job['run_id']
        inbox = self.root / 'inbox'
        item = live.enqueue(run, inbox)
        self.assertTrue(item['validation_only'])
        self.assertEqual(item, live.enqueue(run, inbox))
        entry = inbox / item['submission_sha256']
        for status, next_action in [('timeout', 'query_existing_history'), ('forbidden', 'review_permissions')]:
            receipt = live.record_receipt(entry, {'status': status})
            self.assertEqual(receipt['next_action'], next_action)
            self.assertIsNone(receipt['public_auc'])
        receipt = live.record_receipt(entry, {'status': 'scored', 'submission_id': 'fake',
                                             'public_auc': .75, 'team_rank': 25})
        self.assertEqual(receipt['public_auc'], .75)
        self.assertNotIn('team_rank', receipt)
        (run / 'final/submission.csv').write_text('tampered', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            live.enqueue(run, inbox)

    def test_invalid_prediction_contract(self):
        task = TASKS[LIVE]
        cases = [[('t2', 0), ('t1', 0)], [('t1', 0), ('t1', 1)], [('t1', 0)],
                 [('t1', 'NaN'), ('t2', 0)], [('t1', 1.1), ('t2', 0)]]
        for index, rows in enumerate(cases):
            path = self.root / f'bad-{index}.csv'
            demo.csv_write(path, ('id', 'attrition'), rows)
            with self.assertRaises(ValueError):
                validate_submission(task, self.raw / 'sample_submission.csv', path, preserve_order=True)

    def test_single_class_fold_is_rejected(self):
        live.prepare(self.raw, self.data)
        (self.data / 'folds.csv').unlink()
        demo.csv_write(self.data / 'folds.csv', ('id', 'fold'), [(i, i % 2) for i in range(24)])
        with self.assertRaises(ValueError):
            live.validate_folds(self.data / 'public', self.data / 'folds.csv')

    def test_trusted_baseline(self):
        live.prepare(self.raw, self.data)
        result = baseline(self.data, self.root / 'baseline')
        self.assertEqual(result['oof_auc'], 1)
        self.assertEqual(result['completed_folds'], 5)
        self.assertEqual(result['model_requests'], 0)


if __name__ == '__main__':
    unittest.main()
