"""Replay a local Nomad solve.py through the candidate executor and development scorer."""
import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--candidate-script', type=Path)
    opts = parser.parse_args()
    project = opts.project.resolve(strict=True)
    sys.path.insert(0, str(project))
    from task_config import TaskConfig
    from week2_agent import TaskAgent

    task = TaskConfig.load(project / 'tasks/nomad/task_formal_v01.json')
    trial = task.resource(task.settings['trial'])
    prompt = task.resource(task.settings['prompt'])
    source = opts.candidate_script or prompt.with_name('reference_solve.py')
    source = source.resolve(strict=True)
    output = opts.output.resolve()
    attempt = output / 'attempt-001'
    output.mkdir(parents=True, exist_ok=False)
    attempt.mkdir()
    shutil.copyfile(source, attempt / 'solve.py')
    args = SimpleNamespace(
        trial=trial, output=output, python=Path(sys.executable), mode='oneshot',
        candidate_threads=2, candidate_timeout_seconds=900, run_timeout=900, max_calls=1,
    )
    os.environ.pop('A11_FORMAL_DEADLINE', None)
    agent = TaskAgent(args, prompt.read_text(encoding='utf-8'), task.protected_files(trial, prompt), task=task)
    state = {'calls': 0, 'latest': {'attempt': 1, 'directory': str(attempt),
             'status': 'generated', task.metric_key: None}, 'history': [], 'best': None}
    state.update(agent.execute(state))
    state.update(agent.evaluate(state))
    report = {'validation_only': True, 'model_requests': 0, 'source': str(source),
              'candidate_threads': 2, 'candidate_timeout_seconds': 900, 'result': state['latest']}
    (output / 'validation_result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                                   encoding='utf-8')
    print(json.dumps({k: report[k] for k in ('validation_only', 'model_requests')},
                     ensure_ascii=False), flush=True)
    return 0 if state['best'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
