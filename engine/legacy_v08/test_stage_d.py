import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

import campaign
from a11v08 import demo, lite, reporting
from a11v08.group import execute_group, memory_for
from a11v08.manifest import RELEASE, load_manifest
from a11v08.storage import read, save, sha
from a11v08.tasks import DEC, DOGS, JIGSAW, MAY, PLANT, TASKS, hidden_score


class StageD(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def source(self, task_id):
        task = TASKS[task_id]
        source = self.root / task_id
        classes = list(task.classes or ('0', '1'))
        labels = [[str(i), *([classes[i % len(classes)]] * len(task.targets))] for i in range(35)]
        if task_id == PLANT:
            labels = [[str(i), *(int(j == i % 4) for j in range(4))] for i in range(40)]
            (source / 'images').mkdir(parents=True)
            for i in [*range(40), 'test']:
                (source / 'images' / f'{i}.jpg').write_bytes(str(i).encode())
        demo.csv_write(source / 'train.csv', (task.id_column, *task.targets), labels)
        demo.csv_write(source / 'test.csv', (task.id_column,), [('test',)])
        demo.csv_write(source / 'sample_submission.csv', task.test_columns,
                       [('test', *[classes[0] for _ in task.targets])])
        return source

    def test_lite_adapters_preserve_public_private_boundary(self):
        for task in (MAY, JIGSAW, PLANT, DEC):
            with self.subTest(task=task):
                target = self.root / f'{task}-prepared'
                result = lite.prepare(task, self.source(task), target)
                self.assertEqual(result['official_metric'], TASKS[task].metric)
                self.assertTrue((target / 'evaluator/dev_labels.csv').exists())
                features, _ = lite.read_csv(target / 'public/dev.csv')
                self.assertFalse(set(features) & set(TASKS[task].targets))

    def test_dogs_preparation_relabels_dev_images(self):
        source = self.root / 'images'
        source.mkdir()
        with ZipFile(source / 'train.zip', 'w') as archive:
            for label in ('cat', 'dog'):
                for i in range(12):
                    archive.writestr(f'train/{label}.{i}.jpg', f'{label}{i}')
        with ZipFile(source / 'test.zip', 'w') as archive:
            archive.writestr('test/1.jpg', 'new')
        demo.csv_write(source / 'sample_submission.csv', ('id', 'label'), [(1, '.5')])
        target = self.root / 'prepared'
        lite.prepare(DOGS, source, target)
        with ZipFile(target / 'public/images.zip') as archive:
            self.assertTrue(all('cat' not in name and 'dog' not in name for name in archive.namelist()))

    def test_jigsaw_skips_unscored_hidden_rows(self):
        task = TASKS[JIGSAW]
        expected = [{task.id_column: str(i), **dict.fromkeys(task.targets, str(i))} for i in (0, 1)]
        expected += [{'id': 'x', **dict.fromkeys(task.targets, '-1')}]
        estimates = [*expected[:2], {'id': 'x', **dict.fromkeys(task.targets, '.5')}]
        self.assertEqual(hidden_score(task, expected, list(reversed(estimates))), 1)

    def test_memory_conditions_and_contamination(self):
        manifest = demo.make_demo(self.root / 'example')
        config = read(manifest)
        task = TASKS[MAY]
        dataset = self.root / 'example/may'
        demo.write_data(dataset, task)
        config['groups'] = [{**config['groups'][0], 'task': MAY, 'data': str(dataset),
                             'order': n, 'arm': arm, 'run_id': arm, 'max_calls': 1,
                             **({'bank': str(RELEASE / bank)} if bank else {})}
                            for n, (arm, bank) in enumerate((('M0', ''), ('M2', 'memory/distilled_v1/bank.json'),
                                      ('MK', 'memory/expanded_v08/bank.json')), start=1)]
        save(manifest, config)
        protocol = load_manifest(manifest)
        root = Path(protocol['output_root'])
        for job in protocol['groups']:
            result = execute_group(protocol, job, lambda *a: {'content': 'pass', 'finish_reason': 'stop'},
                                   demo.executor)
            self.assertEqual(result['dev_score'], 1)
            memory = read(root / job['run_id'] / 'memory_usage.json')
            self.assertLessEqual(len(memory['selected_ids']), 3)
            self.assertLessEqual(len(memory['injected_text']), 3000)
            self.assertEqual(bool(memory['injected_text']), job['arm'] != 'M0')
        self.assertEqual(memory_for(protocol['groups'][1], task).report['top_k'], 3)
        with self.assertRaisesRegex(ValueError, 'target competition'):
            memory_for(protocol['groups'][2], TASKS['detecting-insults-in-social-commentary'])
        labels = dataset / 'evaluator/dev_labels.csv'
        grading = self.root / 'grade.json'
        reporting.grade(protocol, MAY, labels, sha(labels), grading)
        self.assertEqual(len(read(grading)['rows']), 6)
        out = self.root / 'analysis'
        campaign.main([str(manifest), 'summarize', '--out', str(out), '--grading', str(grading)])
        ledger = read(out / 'summary.json')
        self.assertEqual(ledger['actual_model_requests'], 0)
        self.assertEqual(ledger['valid_group_rate'], 1)
        self.assertIsNone(ledger['historical_medal_cost'])
        (root / 'M0/final/submission.csv').write_text('changed', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'prediction changed'):
            reporting.grade(protocol, MAY, self.root / 'unavailable.csv', 'fake', self.root / 'bad.json')

    def test_unstarted_runs_and_failed_groups(self):
        manifest = demo.make_demo(self.root / 'mixed')
        protocol = load_manifest(manifest)
        execute_group(protocol, protocol['groups'][0],
                      lambda *a: {'content': '', 'finish_reason': 'length'}, demo.executor)
        out = self.root / 'analysis'
        campaign.main([str(manifest), 'summarize', '--out', str(out)])
        results = read(out / 'summary.json')
        self.assertEqual(results['started_groups'], 1)
        self.assertEqual(results['valid_group_rate'], 0)
        self.assertEqual(results['lifecycle'], {'completed': 1, 'planned': 1})


if __name__ == '__main__':
    unittest.main()
