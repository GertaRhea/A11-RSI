import ast
import os
import platform
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from common.cross_memory import MemoryContext, retrieve
from .manifest import code_identity
from .storage import atomic, copy_verified, digest, file_at, lock, read, save, sha, utc
from .tasks import TASKS, evaluate, public_hashes
from .transport import ModelError

PREDICTIONS = ('dev_predictions.csv', 'submission.csv')


def memory_for(job, task):
    if job['arm'] == 'M0':
        return MemoryContext.disabled()
    bank = Path(job['bank'])
    entries = read(bank)['entries']
    if any(task.id in item['source_competitions'] for item in entries):
        raise ValueError('Memory bank contains target competition provenance')
    sources = {source for item in entries for source in item['source_competitions']
               if item['evidence_status'] == 'observed'}
    if (job['arm'] == 'M2' and len(sources) != 2) or (job['arm'] == 'MK' and len(sources) <= 2):
        raise ValueError('Memory condition and contributing source count differ')
    if sha(bank) != job['bank_sha256']:
        raise ValueError('Memory bank changed')
    return retrieve(bank, task, 3, 3000)


def prompt_for(job, task, memory, state, group, public):
    from .tasks import read_csv
    columns, _ = read_csv(file_at(public, 'train.csv'))
    prompt = (f'Write one Python script for {task.id}. Metric: {task.metric}. Training columns: {columns}. '
              f'Use only --data-dir and --output-dir, offline. No installs, downloads, raw rows in logs, '
              f'or filesystem access outside these paths. Candidate CPU limit: {job["threads"]}. '
              f'Write dev_predictions.csv with columns {(task.id_column, *task.targets)}, '
              f'and submission.csv with columns {task.test_columns} in sample order. '
              'Use train.csv for training, dev.csv and test.csv for prediction. Use training seed 42 when supported. '
              'Return exactly one Python script.')
    if task.kind == 'live':
        prompt += (' The controller invokes the same script on five separate fold datasets. Train only '
                   'on the current train.csv and predict dev.csv and test.csv. The controller computes OOF and averages test predictions.')
    prompt += memory.text
    if memory.text:
        prompt += (
            '\nAt the top of the same Python script, add a short comment block headed '
            '"# Memory decisions:". Give one line for each retrieved entry, using its exact ID: '
            '"# <id>: adopted - <concrete choice in this script>" or '
            '"# <id>: rejected - <short reason>". Evaluate each entry for this task and use any '
            'that helps. Adopted means the submitted script implements that choice and the entry '
            'informed it. If none helped, mark every entry rejected. Keep the rest of the reply '
            'to the single Python script.\n'
        )
    policy = job['policy']
    if policy['guidance'] == 'cheap_first':
        prompt += '\nStart with a simple, low-cost model and leave time for writing outputs.'
    history = state['history']
    if policy['on_timeouts'] == 'simplify' and len(history) >= 2 and all(
            row['status'] == 'execution_timeout' for row in history[-2:]):
        prompt += '\nTwo consecutive timeouts occurred. Use a lower-cost model and fewer features.'
    latest = history[-1] if history else None
    parent = state['best'] if latest and latest['status'] == 'valid' else latest
    if parent:
        best_score = state['best']['score'] if state['best'] else None
        prompt += (f'\nDevelopment feedback: last status {latest["status"]}, last dev metric {latest["score"]}, '
                   f'best dev metric {best_score}. Repair a failed draft before continuing with a valid one.')
        code = group / 'raw' / f'attempt-{parent["attempt"]:03d}' / 'solve.py'
        if code.is_file() and policy['feedback'] != 'compact':
            if sha(code) != parent.get('code_sha256'):
                raise ValueError('Parent candidate code hash mismatch')
            prompt += '\nPrevious code:\n' + code.read_text(encoding='utf-8')[:24000]
    return prompt, parent['attempt'] if parent else None


def parse_code(response):
    if response.get('finish_reason') in {'length', 'max_tokens', 'max_output_tokens'}:
        return 'truncated', None
    content = response['content'].strip()
    blocks = re.findall(r'^\x60{3}(?:python|py)?[ \t]*\n(.*?)^\x60{3}\s*$', content, re.M | re.S)
    if not content or len(blocks) > 1:
        return 'generation_failed', None
    code = blocks[0] if blocks else content
    try:
        ast.parse(code)
    except (SyntaxError, ValueError):
        return 'generation_failed', None
    return 'generated', code


def verify_inputs(job, protocol, public, labels, task, memory):
    actual = public_hashes(public, task)
    actual['dev_labels'] = sha(labels)
    if 'folds' in job['data_sha256']:
        actual['folds'] = sha(file_at(public.parent, 'folds.csv'))
    if actual != job['data_sha256'] or sha(protocol['model_profile']) != protocol['model_sha256']:
        raise ValueError('Frozen data, folds or model changed')
    if job['arm'] != 'M0' and memory_for(job, task).report != memory.report:
        raise ValueError('Frozen memory retrieval changed')


def record_snapshot(group, name, row, protocol_id):
    dest = group / name
    dest.mkdir(exist_ok=True)
    files = {}
    if row and row['status'] == 'valid':
        source = group / 'raw' / f'attempt-{row["attempt"]:03d}' / 'predictions'
        for file in PREDICTIONS:
            data = file_at(source, file).read_bytes()
            if digest_bytes(data) != row['prediction_sha256'][file]:
                raise ValueError('Candidate prediction hash mismatch')
            path = dest / file
            if not path.exists():
                atomic(path, data)
            if sha(path) != row['prediction_sha256'][file]:
                raise ValueError('Snapshot prediction hash mismatch')
            files[file] = sha(path)
    summary = {'protocol_sha256': protocol_id, 'attempt': row, 'prediction_sha256': files,
               'valid': bool(files), 'reason': row['status'] if row else 'no_completed_attempt'}
    receipt = dest / 'snapshot.json'
    if receipt.exists():
        old = read(receipt)
        if {k: old[k] for k in summary} != summary:
            raise ValueError(f'Frozen snapshot changed: {name}')
        return old
    summary['frozen_utc'] = utc()
    save(receipt, summary)
    return summary


def digest_bytes(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


def execute_group(protocol, job, transport, executor, *, resume=False, clock=time.time,
                  hook=lambda stage: None):
    group = Path(protocol['output_root']) / job['run_id']
    protocol_id = digest(protocol)
    task = TASKS[job['task']]
    public = Path(job['data']) / 'public'
    labels = file_at(Path(job['data']) / 'evaluator', 'dev_labels.csv')
    profile = read(protocol['model_profile'])
    memory = memory_for(job, task)
    checkpoint = group / 'checkpoint.json'
    with lock(group.parent / '.locks' / (job['run_id'] + '.lock')):
        verify_inputs(job, protocol, public, labels, task, memory)
        if protocol['code_sha256'] != code_identity():
            raise ValueError('Frozen code changed')
        if checkpoint.exists():
            if not resume:
                raise ValueError('Existing output requires explicit resume')
            state = read(checkpoint)
            if state['protocol_sha256'] != protocol_id:
                raise ValueError('Resume protocol or inputs changed')
            if clock() < max(state['started'], state['last_clock']) - 1:
                raise ValueError('Clock moved backwards across checkpoint')
            if state['phase'] != 'done':
                save(group / 'resume_history' / f'{time.time_ns()}.json', state)
        else:
            if resume:
                raise ValueError('No checkpoint to resume')
            if group.exists() and any(group.iterdir()):
                receipt = group / 'manifest.json'
                if not receipt.is_file() or read(receipt).get('protocol_sha256') != protocol_id:
                    raise ValueError('Existing output belongs to another run')
            group.mkdir(parents=True, exist_ok=True)
            started = clock()
            state = {'protocol_sha256': protocol_id, 'started': started, 'last_clock': started,
                     'deadline': started + job['seconds'], 'phase': 'ready', 'requests': [],
                     'history': [], 'best': None, 'stop_reason': None, 'attempt': None}
            save(group / 'manifest.json', {**job, 'protocol_sha256': protocol_id,
                 'campaign': protocol['campaign'], 'validation_only': protocol['validation_only'],
                 'model_sha256': protocol['model_sha256'], 'code_sha256': protocol['code_sha256']})
            save(group / 'environment.json', {'platform': platform.platform(), 'machine': platform.node(),
                 'python': sys.version, 'executable': sys.executable, 'started_utc': utc(),
                 'training_seed_requested': 42, 'training_seed_verified': False, 'provider_seed': None})
            save(group / 'memory_usage.json', {**memory.report, 'injected_text': memory.text,
                                              'injected_tokens': None})
            save(checkpoint, state)
        def commit(phase):
            state.update(phase=phase, last_clock=clock())
            save(checkpoint, state)
            save(group / 'request_ledger.json', state['requests'])
            save(group / 'progress.json', {'phase': phase, 'attempt': (state['attempt'] or {}).get('attempt'),
                 'elapsed_seconds': max(0, clock() - state['started']),
                 'remaining_seconds': max(0, state['deadline'] - clock()),
                 'remaining_requests': job['max_calls'] - len(state['requests']), 'utc': utc()})
            hook(phase)

        while state['phase'] != 'done':
            phase = state['phase']
            left = state['deadline'] - clock()
            if phase == 'paused':
                if left <= 0:
                    state['stop_reason'] = 'deadline'
                    commit('done')
                elif clock() < state['resume_after']:
                    raise ValueError('Rate-limit backoff is still active; resume later')
                else:
                    state['pause_reason'] = None
                    commit('ready')
                continue
            if phase == 'ready':
                if left <= 0 or len(state['requests']) >= job['max_calls'] or state['stop_reason']:
                    state['stop_reason'] = state['stop_reason'] or ('deadline' if left <= 0 else 'request_budget')
                    commit('done')
                    break
                verify_inputs(job, protocol, public, labels, task, memory)
                index = len(state['requests']) + 1
                attempt = group / 'raw' / f'attempt-{index:03d}'
                attempt.mkdir(parents=True, exist_ok=True)
                prompt, parent = prompt_for(job, task, memory, state, group, public)
                atomic(attempt / 'prompt.txt', prompt.encode())
                save(attempt / 'memory_usage.json', memory.report)
                hook('before_reserve')
                timeout = min(profile['generation']['model_timeout'], state['deadline'] - clock())
                if timeout <= 0:
                    continue
                request_id = digest([protocol_id, job['run_id'], index])
                state['attempt'] = {'attempt': index, 'request_id': request_id, 'parent_attempt': parent,
                                    'score': None, 'status': 'reserved'}
                ledger = {'request_id': request_id, 'attempt': index, 'utc': utc(), 'status': 'unknown',
                          'prompt_sha256': sha(attempt / 'prompt.txt'), 'actual_api_cost': None,
                          'requested_model': profile['model'], 'validation_only': protocol['validation_only']}
                state['requests'].append(ledger)
                commit('request_reserved')
                request_started = clock()
                try:
                    remaining = state['deadline'] - request_started
                    if remaining <= 0:
                        raise ModelError('deadline_unfinished')
                    response = transport(profile, prompt, min(timeout, remaining), index)
                except ModelError as error:
                    response = {'error': error.category, 'retry_after_seconds': error.retry_after}
                if not protocol['validation_only']:
                    from .transport import redact
                    response = redact(response, os.environ.get(profile['api_key_env']))
                response['model_seconds'] = max(0, clock() - request_started)
                save(attempt / 'response.json', response)
                hook('response_written')
                continue
            row = state['attempt']
            attempt = group / 'raw' / f'attempt-{row["attempt"]:03d}'
            ledger = state['requests'][-1]
            if phase == 'request_reserved':
                response_path = attempt / 'response.json'
                if not response_path.is_file():
                    row['status'] = 'unknown_request'
                else:
                    response = read(response_path)
                    ledger.update(response_sha256=sha(response_path), returned_model=response.get('returned_model'),
                                  service_fingerprint=response.get('service_fingerprint'),
                                  usage=response.get('usage'), finish_reason=response.get('finish_reason'),
                                  model_seconds=response.get('model_seconds'))
                    if 'error' in response:
                        error = response['error']
                        ledger.update(status='unknown' if error == 'unknown_transport' else 'request_failed',
                                      error_type=error)
                        row['status'] = 'unknown_request' if error == 'unknown_transport' else error
                        if error in {'unauthorized', 'forbidden', 'rate_limited'}:
                            state['pause_reason'] = error
                            delay = response.get('retry_after_seconds')
                            state['resume_after'] = clock() + max(60, delay or 0) if error == 'rate_limited' else clock()
                    else:
                        ledger['status'] = 'response_received'
                        row['status'], code = parse_code(response)
                        if code is not None:
                            atomic(attempt / 'solve.py', code.encode())
                            row['code_sha256'] = sha(attempt / 'solve.py')
                commit('execute' if row['status'] == 'generated' else 'persist')
            elif phase == 'execute':
                if sha(attempt / 'solve.py') != row['code_sha256']:
                    raise ValueError('Saved candidate code hash mismatch')
                if left <= 0:
                    row['status'] = 'deadline_unfinished'
                    commit('persist')
                    continue
                data = attempt / 'data'
                output = attempt / 'predictions'
                if output.exists():
                    previous = group / 'resume_history' / f'partial-{row["attempt"]}-{time.time_ns()}'
                    output.rename(previous)
                output.mkdir()
                data.mkdir(exist_ok=True)
                for name in public_hashes(public, task):
                    target = data / name
                    if copy_verified(file_at(public, name), target) != job['data_sha256'][name]:
                        raise ValueError('Staged public input hash mismatch')
                if 'folds' in job['data_sha256']:
                    # Candidates receive fold assignments, not evaluator labels.
                    target = data / 'folds.csv'
                    if copy_verified(file_at(public.parent, 'folds.csv'), target) != job['data_sha256']['folds']:
                        raise ValueError('Staged fold hash mismatch')
                timeout = min(job['candidate_timeout'], state['deadline'] - clock())
                hook('execution_started')
                log = attempt / f'execution-{time.time_ns()}.log'
                if timeout > 0:
                    if task.kind == 'live':
                        from .live import run_folds
                        row.update(run_folds(executor, attempt / 'solve.py', data, output, log, timeout, job['threads']))
                    else:
                        row.update(executor(attempt / 'solve.py', data, output, log, timeout, job['threads']))
                else:
                    row['status'] = 'deadline_unfinished'
                if row['status'] == 'executed':
                    try:
                        row['prediction_sha256'] = {name: sha(file_at(output, name)) for name in PREDICTIONS}
                    except (ValueError, OSError):
                        row['status'] = 'format_failed'
                commit('score' if row['status'] == 'executed' else 'persist')
            elif phase == 'score':
                output = attempt / 'predictions'
                if {file: sha(file_at(output, file)) for file in PREDICTIONS} != row['prediction_sha256']:
                    raise ValueError('Predictions changed before scoring')
                verify_inputs(job, protocol, public, labels, task, memory)
                if left <= 0:
                    row['status'] = 'deadline_unfinished'
                else:
                    try:
                        value = evaluate(task, public, labels, output)
                    except (ValueError, OSError, KeyError, ArithmeticError):
                        row['status'] = 'format_failed'
                    else:
                        row.update(status='valid', score=value)
                commit('persist')
            elif phase == 'persist':
                save(attempt / 'result.json', row)
                if row['attempt'] == 1:
                    record_snapshot(group, 'first', row, protocol_id)
                best = state['best']
                if row['status'] == 'valid' and (not best or (
                        row['score'] < best['score'] if task.lower else row['score'] > best['score'])):
                    state['best'] = row
                state['history'].append(row)
                state['attempt'] = None
                commit('paused' if state.get('pause_reason') else 'ready')
                if state['phase'] == 'paused':
                    return {'run_id': job['run_id'], 'paused': True, 'stop_reason': state['pause_reason'],
                            'requests_reserved': len(state['requests']), 'valid': False,
                            'resume_after_utc': datetime.fromtimestamp(state['resume_after'], timezone.utc).isoformat()}
            else:
                raise ValueError(f'Unknown checkpoint phase: {phase}')
        save(group / 'request_ledger.json', state['requests'])
        save(group / 'tree.json', state['history'])
        first = record_snapshot(group, 'first', state['history'][0] if state['history'] else None, protocol_id)
        final = record_snapshot(group, 'final', state['best'], protocol_id)
        result = {'run_id': job['run_id'], 'task': task.id, 'arm': job['arm'], 'repeat': job['repeat'],
                  'machine': job['machine'], 'policy_sha256': job['policy_sha256'],
                  'protocol_sha256': protocol_id, 'metric': task.metric, 'lower': task.lower,
                  'dev_score': final['attempt']['score'] if final['valid'] else None,
                  'valid': final['valid'], 'first_status': first['reason'], 'stop_reason': state['stop_reason'],
                  'requests_reserved': len(state['requests']), 'model_requests': 0 if protocol['validation_only']
                  else len(state['requests']), 'valid_candidates': sum(r['status'] == 'valid' for r in state['history']),
                  'first_prediction_sha256': first['prediction_sha256'], 'prediction_sha256': final['prediction_sha256'],
                  'validation_only': protocol['validation_only'], 'actual_api_cost': None,
                  'started_utc': datetime.fromtimestamp(state['started'], timezone.utc).isoformat(),
                  'deadline_utc': datetime.fromtimestamp(state['deadline'], timezone.utc).isoformat(),
                  'wall_seconds': min(state['last_clock'], state['deadline']) - state['started']}
        save(group / 'frozen.json', final)
        save(group / 'group_result.json', result)
        return result
