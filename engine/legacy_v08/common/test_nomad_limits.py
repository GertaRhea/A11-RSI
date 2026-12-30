"""Offline regressions for the Nomad executor options."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from runner import freeze, run_group
from week2_agent import TaskAgent, candidate_cpu_settings


class NomadLimitsTests(unittest.TestCase):
    class Task:
        metric_key = 'dev_rmsle'
        best_metric_key = 'best_dev_rmsle'
        settings = {
            'id': 'nomad-offline-test',
            'metric': {'name': 'RMSLE', 'lower_is_better': True},
            'input_files': [],
            'outputs': [{'file': 'dev_predictions.csv'}, {'file': 'submission.csv'}],
        }

        def evaluate(self, trial, prediction):
            for output in self.settings['outputs']:
                assert (prediction / output['file']).is_file()
            return {'dev_rmsle': 0.3}

        def is_better(self, candidate, best):
            return candidate[self.metric_key] < best[self.metric_key]

    def agent(self, job, timeout=None, threads=None):
        raw = job / 'raw' / 'agent'
        raw.mkdir(parents=True)
        args = SimpleNamespace(
            python=Path(sys.executable), trial=job, output=raw, mode='greedy',
            run_timeout=10, candidate_timeout_seconds=timeout, candidate_threads=threads, max_calls=3,
        )
        return TaskAgent(args, '', [], task=self.Task())

    def execute(self, agent, state, index, code):
        attempt = agent.args.output / f'attempt-{index:03}'
        attempt.mkdir()
        (attempt / 'solve.py').write_text(code, encoding='utf-8')
        state.update(calls=index, latest={
            'attempt': index, 'directory': str(attempt), 'status': 'generated', 'dev_rmsle': None,
        })
        state.update(agent.execute(state))
        state.update(agent.evaluate(state))
        metadata = json.loads((attempt / 'execution.json').read_text(encoding='utf-8'))
        return metadata

    def test_timeout_does_not_replace_best_or_block_next_candidate(self):
        valid = (
            'import os, sys; from pathlib import Path; '
            'out=Path(sys.argv[sys.argv.index("--output-dir")+1]); '
            'assert "A11_TEST_SECRET" not in os.environ; '
            'assert 1 <= int(os.environ["OMP_NUM_THREADS"]) <= 2; '
            'assert not hasattr(os,"sched_getaffinity") or len(os.sched_getaffinity(0)) <= 2; '
            '(out/"submission.csv").write_text("submission"); '
            '(out/"dev_predictions.csv").write_text("dev")'
        )
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'A11_TEST_SECRET':'placeholder'}):
            job = Path(tmp)
            agent = self.agent(job, 8, 2)
            state = {'calls':0, 'latest':{}, 'best':None, 'history':[]}
            self.execute(agent, state, 1, valid)
            self.assertEqual(state['latest']['status'], 'valid')
            agent.args.candidate_timeout_seconds = 1
            start = time.monotonic()
            meta = self.execute(agent, state, 2, 'import time; time.sleep(20)')
            self.assertLess(time.monotonic() - start, 5)
            self.assertEqual(state['latest']['status'], 'execution_timeout')
            self.assertEqual(state['latest']['timeout_source'], 'candidate_execution')
            self.assertAlmostEqual(meta['effective_timeout_seconds'], 1)
            self.assertEqual(state['best']['attempt'], 1)
            agent.args.candidate_timeout_seconds = 8
            self.execute(agent, state, 3, valid)
            self.assertEqual(state['latest']['status'], 'valid')
            self.assertEqual(freeze(job, agent.task, job)['best']['attempt'], 1)

    def test_shorter_group_time_applies_at_actual_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = self.agent(Path(tmp), 9)
            state = {'calls':0, 'latest':{}, 'best':None, 'history':[]}
            with patch.dict(os.environ, {'A11_FORMAL_DEADLINE': str(time.monotonic()+0.5)}):
                meta = self.execute(agent, state, 1, 'import time; time.sleep(7)')
            self.assertGreater(meta['effective_timeout_seconds'], 0)
            self.assertLess(meta['effective_timeout_seconds'], 0.6)
            self.assertEqual(state['latest']['timeout_source'], 'group_wall_budget')

    def test_omitted_limits_preserve_defaults(self):
        self.assertEqual(candidate_cpu_settings(None), ({}, []))
        with tempfile.TemporaryDirectory() as tmp:
            agent = self.agent(Path(tmp))
            state = {'calls':0, 'latest':{}, 'best':None, 'history':[]}
            meta = self.execute(agent, state, 1, 'import sys; sys.exit(1)')
            self.assertEqual(meta['thread_environment'], {})
            self.assertIsNone(meta['candidate_timeout_seconds'])
            self.assertAlmostEqual(meta['effective_timeout_seconds'], 10)
            self.assertEqual(state['latest']['status'], 'execution_failed')

    def test_runner_passes_both_flags_to_all_strategies(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            prompt = p / 'prompt.txt'
            prompt.write_text('test')
            task = self.Task()
            task.path = p / 'task.json'
            args = SimpleNamespace(max_calls=2, hours=4, repeat=2, candidate_threads=2,
                                   candidate_timeout_seconds=900,
                                   machine={'machine_id':'PC04','task':'nomad'})
            env = {'limits':{},'model_profile_sha256':'fake','agent_source_sha256':'fake'}
            for strategy in ('independent','greedy','tree'):
                with self.subTest(strategy=strategy), patch('runner.launch') as mock_launch:
                    mock_launch.return_value = {'reason':'process_finished','returncode':1,'seconds':0.1}
                    run_group(p, p / strategy, strategy, args, task, p, prompt, env)
                    argv = mock_launch.call_args.args[0]
                    self.assertEqual(argv[argv.index('--candidate-threads')+1], '2')
                    self.assertEqual(argv[argv.index('--candidate-timeout-seconds')+1], '900')
                    self.assertEqual(mock_launch.call_count, 2 if strategy == 'independent' else 1)


if __name__ == '__main__':
    unittest.main()
