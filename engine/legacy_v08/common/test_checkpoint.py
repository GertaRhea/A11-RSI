"""Offline regressions for the runner-level checkpoint/resume protocol."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import runner
from io_utils import read, write
from runner import (agent_command, freeze, greedy_tree_state,
                    independent_sample_state, run_group)


def fake_agent_source():
    # Writes a valid attempt for every requested call. No model/API access.
    return '''import argparse,json,pathlib
p=argparse.ArgumentParser();p.add_argument('--output');p.add_argument('--max-calls',type=int);a,_=p.parse_known_args()
root=pathlib.Path(a.output);root.mkdir(parents=True)
for n in range(1,a.max_calls+1):
 d=root/('attempt-%03d'%n);o=d/'predictions';o.mkdir(parents=True)
 for name in ['submission.csv','dev_predictions.csv']:(o/name).write_text('id,p\\n1,0.5\\n')
 (d/'model_requests.json').write_text(json.dumps({'request_attempts':1,'status':'response_received'}))
 (d/'normalized_response.json').write_text(json.dumps({'input_tokens':2,'output_tokens':3,'reasoning_tokens':1}))
 (d/'result.json').write_text(json.dumps({'status':'valid','dev_auc':.7,'directory':str(d),'attempt':n}))
'''


class Task:
    path = Path('task.json')
    metric_key = 'dev_auc'
    settings = {'id': 'test', 'metric': {'lower_is_better': False},
                'outputs': [{'file': 'submission.csv'}, {'file': 'dev_predictions.csv'}]}

    def evaluate(self, *a):
        return {'dev_auc': .7}


ENV = {'limits': {'hours': 4, 'max_calls': 30, 'memory': False,
                  'checkpoint_protocol': 1, 'candidate_threads': None,
                  'candidate_timeout_seconds': None, 'implicit_retries': 0,
                  'candidate_timeout': 'remaining group wall budget'},
       'model_profile_sha256': 'fake', 'agent_source_sha256': 'fake'}


class CheckpointTests(unittest.TestCase):
    def test_agent_command_fixes_run_timeout_and_adds_resume(self):
        project = Path('/tmp/project')
        cmd = agent_command(project, 'greedy', Task(), Path('/t'), Path('/p'),
                            Path('/o'), SimpleNamespace(max_calls=30, hours=4,
                                                       candidate_threads=2,
                                                       candidate_timeout_seconds=900),
                            resume=True)
        self.assertEqual(cmd[cmd.index('--run-timeout') + 1], '14400')
        self.assertIn('--resume', cmd)
        self.assertIn('--candidate-threads', cmd)
        self.assertIn('--candidate-timeout-seconds', cmd)

    def test_independent_sample_state_classification(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / 'sample-001'
            self.assertEqual(independent_sample_state(d), 'fresh')
            d.mkdir()
            self.assertEqual(independent_sample_state(d), 'fresh')
            write(d / 'checkpoint.json', {'next_stage': 'execute'})
            self.assertEqual(independent_sample_state(d), 'resume')
            write(d / 'attempt-001/model_requests.json', {'request_attempts': 1, 'status': 'started'})
            self.assertEqual(independent_sample_state(d), 'resume')
            write(d / 'attempt-001/result.json', {'status': 'valid', 'dev_auc': .7})
            self.assertEqual(independent_sample_state(d), 'done')

    def test_uncertain_without_checkpoint_is_not_rerun(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / 'sample-001'
            d.mkdir()
            write(d / 'attempt-001/model_requests.json', {'request_attempts': 1, 'status': 'started'})
            self.assertEqual(independent_sample_state(d), 'uncertain')

    def test_greedy_tree_state_classification(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / 'agent'
            self.assertEqual(greedy_tree_state(d), 'fresh')
            d.mkdir()
            self.assertEqual(greedy_tree_state(d), 'fresh')
            write(d / 'checkpoint.json', {'next_stage': 'generate'})
            self.assertEqual(greedy_tree_state(d), 'resume')
            write(d / 'summary.json', {'status': 'completed'})
            self.assertEqual(greedy_tree_state(d), 'done')
            # A runner_failed summary with a checkpoint resumes instead of aborting:
            # the agent charges the interrupted request, it is not re-issued.
            write(d / 'summary.json', {'status': 'runner_failed'})
            self.assertEqual(greedy_tree_state(d), 'resume')
            (d / 'checkpoint.json').unlink()
            self.assertEqual(greedy_tree_state(d), 'fresh')

    def test_resume_after_deadline_makes_no_new_requests(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            project = p / 'project'
            project.mkdir()
            (project / 'week2_agent.py').write_text(fake_agent_source())
            prompt = p / 'prompt.txt'
            prompt.write_text('test')
            job = p / 'job'
            job.mkdir()
            write(job / 'run_meta.json', {'started_at': 'x', 'strategy': 'independent',
                  'repeat': 1, 'environment': ENV, 'planned_wall_seconds': 14400,
                  'wall_deadline_epoch': time.time() - 10})
            raw = job / 'raw'
            (raw / 'sample-001').mkdir(parents=True)
            write(raw / 'sample-001/attempt-001/model_requests.json',
                  {'request_attempts': 1, 'status': 'response_received'})
            write(raw / 'sample-001/attempt-001/normalized_response.json',
                  {'input_tokens': 1, 'output_tokens': 1, 'reasoning_tokens': 0})
            write(raw / 'sample-001/attempt-001/result.json',
                  {'status': 'valid', 'dev_auc': .7, 'directory': str(raw / 'sample-001/attempt-001'), 'attempt': 1})
            pred = raw / 'sample-001/attempt-001/predictions'
            pred.mkdir(parents=True)
            (pred / 'submission.csv').write_text('id,p\n1,0.5\n')
            (pred / 'dev_predictions.csv').write_text('id,p\n2,0.5\n')
            args = SimpleNamespace(max_calls=30, hours=4, repeat=1,
                                   candidate_threads=None, candidate_timeout_seconds=None,
                                   machine={'machine_id': 'PC04', 'task': 'nomad'})
            with patch('runner.launch') as mock_launch:
                result = run_group(project, job, 'independent', args, Task(), p, prompt, ENV)
            mock_launch.assert_not_called()
            self.assertEqual(result['stop_reason'], 'wall_budget_exhausted')
            self.assertEqual(result['generation_requests'], 1)
            self.assertTrue(result['recovered'])

    def test_resume_skips_done_and_uncertain_samples(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            project = p / 'project'
            project.mkdir()
            (project / 'week2_agent.py').write_text(fake_agent_source())
            prompt = p / 'prompt.txt'
            prompt.write_text('test')
            job = p / 'job'
            job.mkdir()
            write(job / 'run_meta.json', {'started_at': 'x', 'strategy': 'independent',
                  'repeat': 1, 'environment': ENV, 'planned_wall_seconds': 14400,
                  'wall_deadline_epoch': time.time() + 3600})
            raw = job / 'raw'
            # sample-001 completed before interruption.
            write(raw / 'sample-001/attempt-001/model_requests.json',
                  {'request_attempts': 1, 'status': 'response_received'})
            write(raw / 'sample-001/attempt-001/normalized_response.json',
                  {'input_tokens': 1, 'output_tokens': 1, 'reasoning_tokens': 0})
            write(raw / 'sample-001/attempt-001/result.json',
                  {'status': 'valid', 'dev_auc': .7, 'directory': str(raw / 'sample-001/attempt-001'), 'attempt': 1})
            pred = raw / 'sample-001/attempt-001/predictions'
            pred.mkdir(parents=True)
            (pred / 'submission.csv').write_text('id,p\n1,0.5\n')
            (pred / 'dev_predictions.csv').write_text('id,p\n2,0.5\n')
            # sample-002 was interrupted with an uncertain request: must be skipped.
            write(raw / 'sample-002/attempt-001/model_requests.json',
                  {'request_attempts': 1, 'status': 'started'})
            args = SimpleNamespace(max_calls=3, hours=4, repeat=1,
                                   candidate_threads=None, candidate_timeout_seconds=None,
                                   machine={'machine_id': 'PC04', 'task': 'nomad'})
            result = run_group(project, job, 'independent', args, Task(), p, prompt, ENV)
            # Only sample-003 runs fresh: one paid request plus the two already on disk.
            self.assertTrue((raw / 'sample-002/resume_skip.json').exists())
            self.assertTrue((raw / 'sample-003/attempt-001/result.json').exists())
            self.assertEqual(result['generation_requests'], 3)
            self.assertEqual(result['stop_reason'], 'call_budget_exhausted')
            self.assertTrue(result['recovered'])
            self.assertTrue(result['resumed_with_new_requests'])

    def test_greedy_resume_relays_resume_flag(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            project = p / 'project'
            project.mkdir()
            (project / 'week2_agent.py').write_text(fake_agent_source())
            prompt = p / 'prompt.txt'
            prompt.write_text('test')
            job = p / 'job'
            job.mkdir()
            write(job / 'run_meta.json', {'started_at': 'x', 'strategy': 'greedy',
                  'repeat': 1, 'environment': ENV, 'planned_wall_seconds': 14400,
                  'wall_deadline_epoch': time.time() + 3600})
            raw = job / 'raw'
            write(raw / 'agent/summary.json', {'status': 'running', 'history': []})
            write(raw / 'agent/checkpoint.json', {'next_stage': 'generate', 'state': {'calls': 5, 'history': []}})
            args = SimpleNamespace(max_calls=30, hours=4, repeat=1,
                                   candidate_threads=None, candidate_timeout_seconds=None,
                                   machine={'machine_id': 'PC04', 'task': 'nomad'})
            with patch('runner.launch', return_value={'reason': 'process_finished',
                                                      'returncode': 0, 'seconds': 0.1}) as mock_launch:
                result = run_group(project, job, 'greedy', args, Task(), p, prompt, ENV)
            argv = mock_launch.call_args.args[0]
            self.assertIn('--resume', argv)
            self.assertEqual(argv[argv.index('--run-timeout') + 1], '14400')
            self.assertTrue(result['recovered'])


if __name__ == '__main__':
    unittest.main()


class TransientFailureTests(unittest.TestCase):
    """A transport-level API failure must not abort the whole campaign."""

    def _run(self, td, strategy, max_calls, fake_source):
        p = Path(td)
        project = p / 'project'; project.mkdir()
        (project / 'week2_agent.py').write_text(fake_source)
        prompt = p / 'prompt.txt'; prompt.write_text('test')
        job = p / 'job'
        args = SimpleNamespace(max_calls=max_calls, hours=4, repeat=1,
                               candidate_threads=None, candidate_timeout_seconds=None,
                               machine={'machine_id': 'PC04', 'task': 'nomad'})
        env = {'limits': {'hours': 4, 'max_calls': max_calls},
               'model_profile_sha256': 'fake', 'agent_source_sha256': 'fake'}
        return p, runner.run_group(project, job, strategy, args, Task(), p, prompt, env)

    def test_independent_transient_failure_continues(self):
        source = r'''
import argparse, json, pathlib, sys
p = argparse.ArgumentParser(); p.add_argument('--output'); p.add_argument('--max-calls', type=int)
a, _ = p.parse_known_args()
root = pathlib.Path(a.output); root.mkdir(parents=True, exist_ok=True)
d = root / 'attempt-001'; o = d / 'predictions'; o.mkdir(parents=True, exist_ok=True)
if 'sample-002' in str(root):
    (d / 'model_requests.json').write_text(json.dumps({'request_attempts': 1,
        'implicit_retries': 0, 'status': 'request_failed', 'error_type': 'connection',
        'error': 'OpenAIConnectionError: Connection error.'}))
    (root / 'runner_error.json').write_text(json.dumps({'error': 'connection'}))
    sys.exit(2)
for name in ['submission.csv', 'dev_predictions.csv']:
    (o / name).write_text('id,p\n1,0.5\n')
(d / 'model_requests.json').write_text(json.dumps({'request_attempts': 1, 'status': 'response_received'}))
(d / 'normalized_response.json').write_text(json.dumps({'input_tokens': 2, 'output_tokens': 3, 'reasoning_tokens': 1}))
(d / 'result.json').write_text(json.dumps({'status': 'valid', 'dev_auc': .7,
    'directory': str(d), 'attempt': 1}))
'''
        with tempfile.TemporaryDirectory() as td:
            p, result = self._run(td, 'independent', 3, source)
            job = p / 'job'
            self.assertEqual(result['stop_reason'], 'call_budget_exhausted')
            self.assertFalse(result['recovered'])
            self.assertEqual(result['generation_requests'], 3)
            self.assertTrue((job / 'raw/sample-002/transient_failure.json').exists())
            marker = read(job / 'raw/sample-002/result.json')
            self.assertEqual(marker['status'], 'generation_failed')
            self.assertEqual(marker['error_type'], 'connection')
            self.assertTrue((job / 'raw/sample-003/attempt-001/result.json').exists())

    def test_greedy_transient_failure_relaunches_with_resume(self):
        source = r'''
import argparse, json, pathlib, sys
p = argparse.ArgumentParser(); p.add_argument('--output'); p.add_argument('--max-calls', type=int)
a, _ = p.parse_known_args()
root = pathlib.Path(a.output); root.mkdir(parents=True, exist_ok=True)
counter = root / '..' / 'invocations.txt'
n = int(counter.read_text()) if counter.exists() else 0
counter.write_text(str(n + 1))
if n == 0:
    d = root / 'attempt-001'; d.mkdir(parents=True, exist_ok=True)
    (d / 'model_requests.json').write_text(json.dumps({'request_attempts': 1,
        'implicit_retries': 0, 'status': 'request_failed', 'error_type': 'timeout',
        'error': 'APITimeoutError: timeout'}))
    sys.exit(2)
d = root / ('attempt-%03d' % (n + 1)); o = d / 'predictions'; o.mkdir(parents=True, exist_ok=True)
for name in ['submission.csv', 'dev_predictions.csv']:
    (o / name).write_text('id,p\n1,0.5\n')
(d / 'model_requests.json').write_text(json.dumps({'request_attempts': 1, 'status': 'response_received'}))
(d / 'normalized_response.json').write_text(json.dumps({'input_tokens': 2, 'output_tokens': 3, 'reasoning_tokens': 1}))
(d / 'result.json').write_text(json.dumps({'status': 'valid', 'dev_auc': .7,
    'directory': str(d), 'attempt': n + 1}))
'''
        with tempfile.TemporaryDirectory() as td:
            p, result = self._run(td, 'greedy', 30, source)
            job = p / 'job'
            self.assertEqual(result['stop_reason'], 'call_budget_exhausted')
            self.assertTrue((job / 'raw/agent/relaunch_1.json').exists())
            self.assertTrue((job / 'agent_001_relaunch_1.log').exists())
            argv = read(job / 'command_001_relaunch_1.json')['argv']
            self.assertIn('--resume', argv)
