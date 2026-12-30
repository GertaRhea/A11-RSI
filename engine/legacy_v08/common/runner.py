"""Run three independent, bounded strategy groups. Never runs without --max-calls."""
import argparse
import csv
import getpass
import importlib.metadata
import json
import math
import os
import platform
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from io_utils import read, write, sha, stamp, checked_copy


from process_control import stop_tree


def gpu_sample():
    fields = 'index,uuid,name,driver_version,memory.total,memory.used,utilization.gpu,power.draw'
    try:
        p = subprocess.run(['nvidia-smi', '--query-gpu=' + fields,
                            '--format=csv,noheader,nounits'], capture_output=True,
                           text=True, timeout=5)
        return {'time': stamp(), 'returncode': p.returncode,
                'gpu_rows': p.stdout.strip(), 'stderr': p.stderr.strip()}
    except (OSError, subprocess.TimeoutExpired) as e:
        return {'time': stamp(), 'error': type(e).__name__}


def launch(command, log_path, deadline, gpu_log):
    started = time.monotonic()
    with Path(log_path).open('w', encoding='utf-8') as log:
        env = dict(os.environ, A11_FORMAL_DEADLINE=str(deadline))
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                   env=env, start_new_session=os.name != 'nt')
        next_sample = 0.0
        try:
            while process.poll() is None:
                if time.monotonic() >= deadline:
                    stop_tree(process)
                    return {'reason': 'wall_budget_exhausted', 'returncode': process.returncode,
                            'seconds': time.monotonic() - started}
                if time.monotonic() >= next_sample:
                    # Sampling timeout is bounded by the remaining job budget.
                    if deadline - time.monotonic() > 6:
                        gpu_log.write(json.dumps(gpu_sample(), ensure_ascii=False) + '\n')
                        gpu_log.flush()
                    next_sample = time.monotonic() + 15
                time.sleep(min(.2, max(0, deadline - time.monotonic())))
        except BaseException:
            stop_tree(process)
            raise
    return {'reason': 'process_finished', 'returncode': process.returncode,
            'seconds': time.monotonic() - started}


def requests_in(root):
    rows = []
    for p in sorted(Path(root).rglob('model_requests.json')):
        transport = read(p)
        response = p.with_name('normalized_response.json')
        normalized = read(response) if response.exists() else {}
        result_path = p.with_name('result.json')
        result = read(result_path) if result_path.exists() else {}
        rows.append({'attempt_dir': str(p.parent), 'request_attempts': transport.get('request_attempts', 1),
                     'transport_status': transport.get('status'),
                     'candidate_status': result.get('status', 'interrupted_or_unfinished'),
                     'input_tokens': normalized.get('input_tokens'),
                     'output_tokens': normalized.get('output_tokens'),
                     'reasoning_tokens': normalized.get('reasoning_tokens'),
                     'finish_reason': normalized.get('finish_reason'),
                     'returned_model': normalized.get('returned_model'),
                     'actual_api_cost': None,
                     'outcome_uncertain': transport.get('status') == 'started'})
    return rows


def choose_best(root, lower, metric):
    valid = []
    for p in Path(root).rglob('result.json'):
        node = read(p)
        value = node.get(metric)
        if node.get('status') == 'valid' and isinstance(value, (int, float)) and math.isfinite(value):
            valid.append((value, str(p.parent), node))
    if not valid:
        return None
    return sorted(valid, key=lambda x: (x[0] if lower else -x[0], x[1]))[0][2]


def freeze(job, task, trial):
    best = choose_best(job / 'raw', task.settings['metric']['lower_is_better'], task.metric_key)
    frozen_path = job / 'frozen.json'
    if frozen_path.exists():
        frozen = read(frozen_path)
        for name, digest in frozen.get('prediction_sha256', {}).items():
            if sha(job / 'final' / name) != digest:
                raise ValueError('Frozen prediction changed: ' + name)
        if not best or (frozen.get('best') or {}).get('directory') == best.get('directory'):
            return frozen
        # Keep every previous freeze intact for audit when a resumed group improves.
        previous = job / 'freeze_history' / str(time.time_ns())
        previous.mkdir(parents=True)
        for name in ['frozen.json', 'final']:
            path = job / name
            if path.exists():
                path.rename(previous / name)
    frozen = {'selected_at': stamp(), 'selection': 'development metric only',
              'metric': task.settings['metric'], 'valid_final': False, 'best': best,
              'hidden_labels_loaded': False, 'prediction_sha256': {}}
    if best:
        prediction = Path(best['directory']) / 'predictions'
        score = task.evaluate(trial, prediction)
        if score[task.metric_key] != best[task.metric_key]:
            raise ValueError('Saved development score changed')
        for output in task.settings['outputs']:
            name = output['file']
            frozen['prediction_sha256'][name] = checked_copy(prediction / name, job / 'final' / name)
        frozen.update(valid_final=True, dev_metric=score[task.metric_key],
                      source_attempt=best['directory'])
    write(frozen_path, frozen)
    return frozen


def preflight(project, machine, package, max_calls, hours, candidate_threads=None,
              candidate_timeout_seconds=None, memory_args=None):
    if platform.system() != 'Linux' or platform.machine() not in ('x86_64', 'amd64'):
        raise ValueError('Formal runs require the restored Linux x86_64 environment')
    if max_calls is None or max_calls < 1:
        raise ValueError('Set a shared positive --max-calls before paid execution; no default is assumed')
    if not math.isfinite(hours) or hours <= 0:
        raise ValueError('hours must be positive')
    sys.path.insert(0, str(project))
    from task_config import TaskConfig
    from model_backends.base import ModelProfile
    task = TaskConfig.load(project / 'tasks' / machine['task'] / 'task_formal_v01.json')
    trial = task.resource(task.settings['trial'])
    prompt = task.resource(task.settings['prompt'])
    for f in task.protected_files(trial, prompt):
        if not f.is_file():
            raise ValueError('Missing task resource: ' + str(f))
    profile = ModelProfile.load(project / 'models/formal_profile_v01.json')
    profile.apply(argparse.Namespace(ollama_url='', context=32768, max_output_tokens=24576,
                                    think=None, temperature=None, seed=None, model_timeout=600))
    from cross_memory import retrieve, MemoryContext
    enabled = bool(getattr(memory_args, 'memory', False))
    bank = getattr(memory_args, 'memory_bank', None) or project / 'memory/distilled_v1/bank.json'
    memory = retrieve(bank, task, getattr(memory_args, 'memory_top_k', 3),
                      getattr(memory_args, 'memory_max_chars', 3000),
                      getattr(memory_args, 'memory_exclude_competitions', [])) if enabled else MemoryContext.disabled()
    gpu = gpu_sample()
    if gpu.get('returncode') != 0 or not gpu.get('gpu_rows'):
        raise ValueError('GPU preflight failed; run nvidia-smi on this computer')
    versions = {d.metadata['Name']: d.version for d in importlib.metadata.distributions()}
    if machine['task'] == 'cactus':
        import torch
        from PIL import Image
        if not torch.cuda.is_available():
            raise ValueError('PC05 requires a working CUDA PyTorch installation; old backup is CPU-only')
        torch.zeros(1, device='cuda').cpu()
    return task, trial, prompt, profile, {'time': stamp(), 'hostname': socket.gethostname(),
        'machine': machine, 'python': sys.executable, 'platform': platform.platform(),
        'cpu_count': os.cpu_count(),
        'cpu_affinity': sorted(os.sched_getaffinity(0)) if hasattr(os,'sched_getaffinity') else None,
        'memory_info': Path('/proc/meminfo').read_text() if Path('/proc/meminfo').exists() else None,
        'cuda_visible_devices': os.environ.get('CUDA_VISIBLE_DEVICES'),
        'gpu': gpu, 'packages': versions,
        'source_sha256': {str(f.relative_to(project)): sha(f) for f in project.rglob('*.py')
                          if not any(x in f.parts for x in ('.venv', 'runs', '__pycache__'))},
        'model_profile_sha256': sha(profile.path), 'agent_source_sha256': sha(project / 'week2_agent.py'),
        'runner_source_sha256': sha(Path(__file__)),
        'formal_install_sha256': sha(project / 'fivepc_install.json'),
        'task_input_sha256': {str(f): sha(f) for f in task.protected_files(trial, prompt)},
        'memory_context': {**memory.report, 'injected_text': memory.text},
        'memory_files_sha256': {str(f): sha(f) for f in memory.protected_files},
        'limits': {'hours': hours, 'max_calls': max_calls, 'memory': enabled,
                   'memory_bank_sha256': memory.report.get('bank_sha256'),
                   'memory_top_k': getattr(memory_args, 'memory_top_k', 3),
                   'memory_max_chars': getattr(memory_args, 'memory_max_chars', 3000),
                   'memory_exclude_competitions': sorted(getattr(memory_args, 'memory_exclude_competitions', [])),
                   'checkpoint_protocol': 2,
                   'candidate_timeout': ('remaining group wall budget' if candidate_timeout_seconds is None
                                         else 'minimum of configured timeout and remaining group wall budget'),
                   'candidate_timeout_seconds': candidate_timeout_seconds,
                   'candidate_threads': candidate_threads, 'implicit_retries': 0},
        'execution_isolation': 'credential-scrubbed child process; NOT an OS filesystem/network sandbox'}


def _has(path, name):
    return any(path.rglob(name)) if path.exists() else False


def _stale_dir(raw, name):
    directory = raw / '.stale'
    directory.mkdir(exist_ok=True)
    return directory / ('%s-%d' % (name, time.time_ns()))


def agent_command(project, strategy, task, trial, prompt_path, output, args, resume=False):
    """Build the week2_agent.py invocation. ``run_timeout`` is fixed to the whole
    planned budget so a resumed process matches the saved config.json exactly."""
    cmd = [sys.executable, '-X', 'utf8', str(project / 'week2_agent.py'),
           '--mode', 'oneshot' if strategy == 'independent' else strategy,
           '--task-config', str(task.path), '--trial', str(trial),
           '--prompt', str(prompt_path), '--output', str(output),
           '--model-config', str(project / 'models/formal_profile_v01.json'),
           '--max-calls', str(1 if strategy == 'independent' else args.max_calls),
           '--run-timeout', str(args.hours * 3600), '--no-langsmith']
    if getattr(args, 'memory', False):
        bank = getattr(args, 'memory_bank', None) or project / 'memory/distilled_v1/bank.json'
        cmd.extend(['--memory', '--memory-bank', str(bank),
                    '--memory-top-k', str(getattr(args, 'memory_top_k', 3)),
                    '--memory-max-chars', str(getattr(args, 'memory_max_chars', 3000))])
        excluded = getattr(args, 'memory_exclude_competitions', [])
        if excluded:
            cmd.extend(['--memory-exclude-competitions', *excluded])
    else:
        cmd.append('--no-memory')
    for name, value in (
        ('--candidate-threads', getattr(args, 'candidate_threads', None)),
        ('--candidate-timeout-seconds', getattr(args, 'candidate_timeout_seconds', None)),
    ):
        if value is not None:
            cmd.extend([name, str(value)])
    if resume:
        cmd.append('--resume')
    return cmd


TRANSIENT_ERROR_TYPES = {'connection', 'timeout', 'rate_limit', 'provider_server'}


def latest_request_failure(directory):
    """Return (status, error_type) of the most recent model request record."""
    latest = None
    for path in Path(directory).rglob('model_requests.json'):
        try:
            data = read(path)
        except Exception:
            continue
        latest = data
    if latest is None:
        return None, None
    return latest.get('status'), latest.get('error_type')


def independent_sample_state(sample_dir):
    """Classify an independent one-shot sample directory for resume.

    Returns one of ``done``, ``resume``, ``uncertain`` or ``fresh``. The model
    request ledger lives under ``attempt-001/model_requests.json``, so presence
    is checked with rglob."""
    if not sample_dir.exists():
        return 'fresh'
    if _has(sample_dir, 'result.json'):
        return 'done'
    if (sample_dir / 'checkpoint.json').exists():
        return 'resume'
    if _has(sample_dir, 'model_requests.json'):
        # A request may have been sent but no stage checkpoint survived: treat it
        # as consumed-with-unknown-outcome and never re-issue it.
        return 'uncertain'
    return 'fresh'


def greedy_tree_state(agent_dir):
    """Classify the single greedy/tree agent directory for resume."""
    if not agent_dir.exists():
        return 'fresh'
    checkpoint = agent_dir / 'checkpoint.json'
    summary = agent_dir / 'summary.json'
    if summary.exists():
        status = read(summary).get('status')
        if status == 'completed':
            return 'done'
        # A failed process can still resume from its stage checkpoint: the agent
        # charges the interrupted request instead of re-issuing it.
        if checkpoint.exists():
            return 'resume'
        return 'fresh'
    if checkpoint.exists():
        return 'resume'
    return 'fresh'


def run_group(project, job, strategy, args, task, trial, prompt, environment):
    meta = job / 'run_meta.json'
    if meta.exists():
        prior = read(meta)['environment']
        for key in ('memory_context', 'memory_files_sha256'):
            if prior.get(key) != environment.get(key):
                raise ValueError('Cannot resume with different frozen memory')
    if (job / 'group_result.json').exists():
        result = read(job / 'group_result.json')
        if result['protocol'] != environment['limits']:
            raise ValueError('Existing run uses a different protocol; use a new campaign')
        freeze(job, task, trial)
        return result
    if job.exists():
        # Resume the remaining wall budget and call budget. The absolute deadline
        # is stored in run_meta so a reboot does not reset the four-hour clock.
        recovered = True
        run_meta = read(job / 'run_meta.json')
        if run_meta['environment']['limits'] != environment['limits']:
            raise ValueError('Cannot recover a different protocol')
        wall_deadline_epoch = run_meta['wall_deadline_epoch']
    else:
        recovered = False
        job.mkdir(parents=True)
        wall_deadline_epoch = time.time() + args.hours * 3600
        write(job / 'run_meta.json', {'started_at': stamp(), 'strategy': strategy,
              'repeat': args.repeat, 'environment': environment,
              'planned_wall_seconds': args.hours * 3600,
              'wall_deadline_epoch': wall_deadline_epoch})
    raw = job / 'raw'
    raw.mkdir(exist_ok=True)
    remaining_wall = wall_deadline_epoch - time.time()
    started = time.monotonic()
    deadline = started + max(0.0, remaining_wall)
    processes = read(job / 'processes.json') if (job / 'processes.json').exists() else []
    outcome = 'call_budget_exhausted'
    if remaining_wall <= 0:
        # Budget already exhausted before this (re)start: only salvage, no new requests.
        outcome = 'wall_budget_exhausted'
    else:
        with (job / 'gpu_samples.jsonl').open('a', encoding='utf-8') as gpu_log:
            if strategy == 'independent':
                sample = 1
                while sample <= args.max_calls:
                    if time.monotonic() >= deadline:
                        outcome = 'wall_budget_exhausted'
                        break
                    sample_dir = raw / ('sample-%03d' % sample)
                    state = independent_sample_state(sample_dir)
                    if state == 'done':
                        sample += 1
                        continue
                    if state == 'uncertain':
                        write(sample_dir / 'resume_skip.json',
                              {'time': stamp(), 'new_requests_on_restart': 0,
                               'note': 'request outcome uncertain; skipped on resume, never re-issued'})
                        sample += 1
                        continue
                    resume = (state == 'resume')
                    if state == 'fresh' and sample_dir.exists():
                        # Partial directory created before any request: move it aside
                        # and start this sample fresh (zero paid requests lost).
                        sample_dir.rename(_stale_dir(raw, 'sample-%03d' % sample))
                    output = raw / ('sample-%03d' % sample)
                    effective_prompt = job / ('prompt_sample_%03d.txt' % sample)
                    if not resume:
                        effective_prompt.write_text(prompt.read_text(encoding='utf-8') +
                            '\n\n本次策略组总预算为 %.0f 秒；现在剩余约 %.0f 秒。'
                            '请为预测和写文件留出时间。首份方案应尽早产出有效基线。\n' %
                            (args.hours * 3600, max(0, deadline - time.monotonic())), encoding='utf-8')
                    cmd = agent_command(project, strategy, task, trial, effective_prompt, output, args, resume)
                    write(job / ('command_%03d.json' % sample), {'argv': cmd, 'resumed': resume})
                    try:
                        result = launch(cmd, job / ('agent_%03d.log' % sample), deadline, gpu_log)
                    except KeyboardInterrupt:
                        write(job / 'interrupted.json', {'time': stamp(), 'new_requests_on_restart': 0})
                        raise
                    processes.append(result)
                    write(job / 'processes.json', processes)
                    if result['reason'] == 'wall_budget_exhausted':
                        outcome = result['reason']
                        break
                    if result['returncode'] == 2:
                        status, error_type = latest_request_failure(sample_dir)
                        if status == 'request_failed' and error_type in TRANSIENT_ERROR_TYPES:
                            # Transport-level failure: this call is already counted, so
                            # record the sample as terminal and keep the remaining budget.
                            write(sample_dir / 'result.json', {
                                'attempt': 1, 'directory': str(sample_dir),
                                'status': 'generation_failed',
                                'failure_type': 'api_request_failed',
                                'request_outcome_uncertain': True,
                                'error_type': error_type, 'finished_at': stamp(),
                                'note': 'transport failure; call counted once, no retry'})
                            write(sample_dir / 'transient_failure.json',
                                  {'time': stamp(), 'error_type': error_type,
                                   'new_requests_issued': 0})
                            sample += 1
                            continue
                        outcome = 'runner_failed'
                        break
                    sample += 1
            else:
                agent_dir = raw / 'agent'
                state = greedy_tree_state(agent_dir)
                if state == 'done':
                    outcome = 'call_budget_exhausted'
                else:
                    resume = (state == 'resume')
                    if state == 'fresh' and agent_dir.exists():
                        agent_dir.rename(_stale_dir(raw, 'agent'))
                    effective_prompt = job / 'prompt_sample_001.txt'
                    if not resume:
                        effective_prompt.write_text(prompt.read_text(encoding='utf-8') +
                            '\n\n本次策略组总预算为 %.0f 秒；现在剩余约 %.0f 秒。'
                            '请为预测和写文件留出时间。首份方案应尽早产出有效基线。\n' %
                            (args.hours * 3600, max(0, deadline - time.monotonic())), encoding='utf-8')
                    relaunch = 0
                    while True:
                        tag = '' if relaunch == 0 else '_relaunch_%d' % relaunch
                        cmd = agent_command(project, strategy, task, trial, effective_prompt,
                                            agent_dir, args, resume)
                        write(job / ('command_001%s.json' % tag),
                              {'argv': cmd, 'resumed': resume, 'relaunch': relaunch})
                        try:
                            result = launch(cmd, job / ('agent_001%s.log' % tag), deadline, gpu_log)
                        except KeyboardInterrupt:
                            write(job / 'interrupted.json', {'time': stamp(), 'new_requests_on_restart': 0})
                            raise
                        processes.append(result)
                        write(job / 'processes.json', processes)
                        if result['reason'] == 'wall_budget_exhausted':
                            outcome = result['reason']
                            break
                        if result['returncode'] == 2:
                            status, error_type = latest_request_failure(agent_dir)
                            if (status == 'request_failed'
                                    and error_type in TRANSIENT_ERROR_TYPES
                                    and relaunch < 3 and time.monotonic() < deadline):
                                relaunch += 1
                                resume = True
                                write(agent_dir / ('relaunch_%d.json' % relaunch),
                                      {'time': stamp(), 'error_type': error_type,
                                       'note': 'relaunch with --resume; interrupted request is '
                                               'charged, not re-issued'})
                                continue
                            outcome = 'runner_failed'
                            break
                        outcome = 'call_budget_exhausted'
                        break
    frozen = freeze(job, task, trial)
    ledger = requests_in(raw)
    used = sum(r['request_attempts'] for r in ledger)
    if used > args.max_calls:
        raise ValueError('Call budget exceeded: %d > %d' % (used, args.max_calls))
    write(job / 'request_ledger.json', ledger)
    observed = read(job / 'processes.json') if (job / 'processes.json').exists() else []
    seconds = sum(p['seconds'] for p in observed if isinstance(p.get('seconds'), (int, float)))
    result = {'run_id': job.name, 'machine_id': args.machine['machine_id'], 'task': args.machine['task'],
        'competition_id': task.settings['id'], 'strategy': strategy, 'repeat': args.repeat,
        'finished_at': stamp(), 'stop_reason': outcome, 'protocol': environment['limits'],
        'model_profile_sha256': environment['model_profile_sha256'],
        'agent_source_sha256': environment['agent_source_sha256'],
        'group_wall_seconds_observed': seconds if observed else None,
        'gpu_allocated_hours': seconds / 3600 if observed else None,
        'resource_accounting': 'one GPU reserved for each running agent subprocess, including API waiting; not GPU busy hours',
        'timing_complete': not recovered,
        'generation_requests': used, 'final_valid_dev': frozen['valid_final'],
        'dev_metric': frozen.get('dev_metric'), 'metric': task.settings['metric'],
        'input_tokens_observed': sum(r['input_tokens'] or 0 for r in ledger),
        'output_tokens_observed': sum(r['output_tokens'] or 0 for r in ledger),
        'reasoning_tokens_observed': sum(r['reasoning_tokens'] or 0 for r in ledger),
        'usage_complete': all(r['input_tokens'] is not None and r['output_tokens'] is not None for r in ledger),
        'actual_api_cost': None, 'official_grading': 'pending_independent_post_batch_grading',
        'recovered': recovered, 'resumed_with_new_requests': recovered and remaining_wall > 0}
    write(job / 'group_result.json', result)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project', type=Path, required=True)
    p.add_argument('--machine-file', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--max-calls', type=int)
    p.add_argument('--hours', type=float, default=4)
    p.add_argument('--repeat', type=int, default=1)
    p.add_argument('--candidate-threads', type=int, help='limit CPU threads for candidate execution')
    p.add_argument('--candidate-timeout-seconds', type=float,
                   help='cap each candidate execution separately from the group deadline')
    p.add_argument('--memory', action=argparse.BooleanOptionalAction, default=False)
    p.add_argument('--memory-bank', type=Path)
    p.add_argument('--memory-top-k', type=int, default=3)
    p.add_argument('--memory-max-chars', type=int, default=3000)
    p.add_argument('--memory-exclude-competitions', nargs='*', default=[])
    p.add_argument('--check', action='store_true')
    args = p.parse_args()
    if args.candidate_threads is not None and args.candidate_threads < 1:
        p.error('candidate-threads must be positive')
    timeout = args.candidate_timeout_seconds
    if timeout is not None and (not math.isfinite(timeout) or timeout <= 0):
        p.error('candidate-timeout-seconds must be positive and finite')
    args.machine = read(args.machine_file)
    os.environ.setdefault('CUDA_VISIBLE_DEVICES','0')
    if ',' in os.environ['CUDA_VISIBLE_DEVICES'] or not os.environ['CUDA_VISIBLE_DEVICES'].strip():
        raise ValueError('Reserve exactly one GPU per worker using CUDA_VISIBLE_DEVICES')
    args.project = args.project.expanduser().absolute()
    if args.repeat < 1:
        p.error('repeat must be positive')
    task, trial, prompt, profile, environment = preflight(
        args.project, args.machine, Path(__file__).parent, args.max_calls, args.hours,
        args.candidate_threads, args.candidate_timeout_seconds, args)
    if args.check:
        write(args.output / 'preflight.json', environment)
        print('Preflight passed. No model requests made.')
        return
    active = []
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit() or int(proc.name) == os.getpid():
            continue
        try:
            argv = (proc / 'cmdline').read_bytes().decode('utf-8',errors='replace').split('\0')
        except (PermissionError, FileNotFoundError, ProcessLookupError):
            continue
        if str(args.project / 'week2_agent.py') in argv or any(
                x.endswith('/solve.py') and str(args.output) in x for x in argv):
            active.append(int(proc.name))
    if active:
        raise RuntimeError('Existing Agent/candidate still running; do not duplicate paid work. PIDs: ' + str(active))
    def interrupted(signum, frame):
        raise KeyboardInterrupt('termination requested')
    signal.signal(signal.SIGTERM, interrupted)
    env_name = profile.settings['api_key_env']
    if not os.environ.get(env_name):
        os.environ[env_name] = getpass.getpass('API key (not saved): ').strip()
    if not os.environ.get(env_name):
        raise ValueError('API key is empty')
    args.output.mkdir(parents=True, exist_ok=True)
    import fcntl
    with (args.output / 'worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        frozen_env = args.output / 'campaign_environment.json'
        stable = {k:v for k,v in environment.items() if k != 'time'}
        stable.pop('memory_info',None)
        stable['gpu'] = {'identity_rows': [row[:5] for row in csv.reader(
            environment['gpu'].get('gpu_rows','').splitlines())]}
        if frozen_env.exists():
            if read(frozen_env) != stable:
                raise ValueError('Environment/source/data/protocol changed during this campaign; start a new version')
        else:
            write(frozen_env, stable)
        for strategy in args.machine['strategies']:
            job_id = '%s_%s_%s_r%02d_%s' % (
                args.machine['campaign'], args.machine['machine_id'], args.machine['task'], args.repeat, strategy)
            result = run_group(args.project, args.output / job_id, strategy,
                               args, task, trial, prompt, environment)
            print(json.dumps(result, ensure_ascii=False), flush=True)
            if result['stop_reason'] == 'runner_failed':
                raise RuntimeError('Framework failure. Inspect logs before continuing; no automatic paid retry.')


if __name__ == '__main__':
    main()
