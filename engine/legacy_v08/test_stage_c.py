import tempfile
import unittest
from pathlib import Path

from a11v08 import demo, rsi
from a11v08.group import execute_group
from a11v08.manifest import load_manifest
from a11v08.storage import read, save
from a11v08.tasks import INSULTS, LIVE, TASKS, read_csv


class StageC(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manifest = demo.make_demo(self.root / 'demo')
        config = read(self.manifest)
        for job in config['groups']:
            job['max_calls'] = 1
        save(self.manifest, config)
        self.rsi = self.root / 'policy'

    def run_version(self, manifest, negative=False, positive=False):
        protocol = load_manifest(manifest)
        paths = []
        for task in protocol['groups']:
            def candidate(code, inputs, output, log, timeout, threads):
                result = demo.executor(code, inputs, output, log, timeout, threads)
                if task['task'] == INSULTS and not positive:
                    _, dev = read_csv(inputs / 'dev.csv')
                    (output / 'dev_predictions.csv').unlink()
                    demo.csv_write(output / 'dev_predictions.csv', ('id', 'Insult'),
                                   [(row['id'], 1 - int(row['feature']) if negative else .5) for row in dev])
                return result
            execute_group(protocol, task, lambda *a: {'content': 'pass', 'finish_reason': 'stop'}, candidate)
            paths.append(Path(protocol['output_root']) / task['run_id'])
        return paths

    def proposal(self, change):
        state = read(self.rsi / 'rsi.json')
        trace = next(iter(state['parent']['evidence'].values()))['trace']
        return {'hypothesis': 'Use a predefined search rule', 'expected_benefit': 'Fewer repeated failures',
                'risk': 'Underfitting', 'evidence': [trace['attempts'][0]['ref']], 'change': change,
                'rollback_sha256': state['parent']['policy_sha256']}

    def test_two_rounds_advance_parent_then_roll_back(self):
        baseline = self.run_version(self.manifest)
        rsi.start(self.rsi, baseline, True)
        rsi.propose(self.rsi, self.proposal({'feedback': 'compact'}))
        c1 = self.root / 'c1.json'
        rsi.task_manifest(self.rsi, self.manifest, c1, self.root / 'c1-runs')
        state = rsi.decide(self.rsi, self.run_version(c1, positive=True))
        self.assertEqual(state['rounds'][0]['decision'], 'accepted')
        parent_sha = state['parent']['policy_sha256']
        rsi.propose(self.rsi, self.proposal({'guidance': 'cheap_first'}))
        c2 = self.root / 'c2.json'
        rsi.task_manifest(self.rsi, self.manifest, c2, self.root / 'c2-runs')
        state = rsi.decide(self.rsi, self.run_version(c2, negative=True))
        self.assertEqual(state['rounds'][1]['parent_sha256'], parent_sha)
        self.assertEqual(state['rounds'][1]['decision'], 'rolled_back')
        self.assertEqual(state['Pstar']['policy_sha256'], parent_sha)
        self.assertEqual(state['external_comparison'], 'two_arms')

    def test_no_change_and_out_of_scope_rejected(self):
        paths = self.run_version(self.manifest)
        result_path = paths[0] / 'group_result.json'
        save(result_path, {**read(result_path), 'hidden_score': 1, 'public_auc': 1,
                           'raw_text': 'private rows', 'billing': {'secret': 'secret'}})
        rsi.start(self.rsi, paths, True)
        state = read(self.rsi / 'rsi.json')
        text = str(rsi.proposal_input(state))
        for banned in ('hidden_score', 'public_auc', 'private rows', 'billing', LIVE):
            self.assertNotIn(banned, text)
        for change in ({'max_calls': 99}, {'guidance': 'read evaluator/dev_labels.csv'}):
            state = rsi.propose(self.rsi, self.proposal(change))
            self.assertEqual(state['rounds'][-1]['decision'], 'validation_rejected')
        self.assertEqual(state['external_comparison'], 'P0_only')

    def test_equal_scores_roll_back(self):
        rsi.start(self.rsi, self.run_version(self.manifest), True)
        rsi.propose(self.rsi, self.proposal({'feedback': 'compact'}))
        c1 = self.root / 'c1.json'
        rsi.task_manifest(self.rsi, self.manifest, c1, self.root / 'c1-runs')
        state = rsi.decide(self.rsi, self.run_version(c1))
        self.assertEqual(state['rounds'][0]['decision'], 'rolled_back')
        self.assertEqual(state['parent']['version'], 'P0')


if __name__ == '__main__':
    unittest.main()
