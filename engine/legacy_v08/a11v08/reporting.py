"""Grade immutable predictions independently and summarize campaign evidence."""
import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path

from .manifest import P0
from .storage import digest, file_at, finite_score, read, save, sha, utc
from .tasks import LIVE, TASKS, hidden_score, read_csv, validate_submission


def snapshot_path(group, phase):
    receipt = read(group / phase / 'snapshot.json')
    predictions = group / phase
    for name, checksum in receipt['prediction_sha256'].items():
        if sha(file_at(predictions, name)) != checksum:
            raise ValueError(f'Frozen {phase} prediction changed: {name}')
    return receipt


def historical_metrics(value, history, lower):
    scores = history['scores']
    if not scores or not all(finite_score(item) for item in scores):
        raise ValueError('Historical rank requires finite benchmark scores')
    count = sum((value < other if lower else value > other) for other in scores)
    ties = sum(value == other for other in scores)
    thresholds = history['thresholds']
    if not all(key in ('gold', 'silver', 'bronze') and finite_score(line) for key, line in thresholds.items()):
        raise ValueError('Invalid historical medal thresholds')
    medal = next((key for key in ('gold', 'silver', 'bronze') if key in thresholds and (
        value <= thresholds[key] if lower else value >= thresholds[key])), 'none')
    return {'history_percentile': (count + .5 * ties) / len(scores), 'historical_medal': medal}


def grade(protocol, task_id, private_labels, expected_sha, output, benchmark=None):
    if task_id == LIVE:
        raise ValueError('A live competition has no locally scoreable hidden labels')
    root = Path(protocol['output_root'])
    identity = digest(protocol)
    selected = [job for job in protocol['groups'] if job['task'] == task_id]
    if not selected:
        raise ValueError('Task is absent from this batch')
    frozen = []
    task = TASKS[task_id]
    for job in selected:
        group = root / job['run_id']
        result = read(file_at(group, 'group_result.json'))
        if result['protocol_sha256'] != identity:
            raise ValueError('Complete all scheduled arms against the same frozen protocol first')
        for phase in ('first', 'final'):
            receipt = snapshot_path(group, phase)
            expected = result['first_prediction_sha256' if phase == 'first' else 'prediction_sha256']
            if receipt['protocol_sha256'] != identity or receipt['prediction_sha256'] != expected:
                raise ValueError('Snapshot and frozen group result disagree')
            if receipt['valid']:
                data = Path(job['data']) / 'public'
                estimates = validate_submission(task, file_at(data, 'sample_submission.csv'),
                                                file_at(group / phase, 'submission.csv'))
                frozen.append((job, phase, receipt, estimates))
    if output.exists():
        raise ValueError('Use an independent grading output')
    if not frozen:
        save(output, {'task': task_id, 'protocol_sha256': identity, 'rows': [],
                      'reason': 'no_valid_freeze', 'label_sha256': None})
        return
    if sha(private_labels) != expected_sha:
        raise ValueError('Hidden label file hash mismatch')
    _, answers = read_csv(private_labels)
    rows = []
    scores = {}
    history = read(benchmark) if benchmark else None
    if history and (history['task'] != task_id or history['metric'] != task.metric or not history['source']):
        raise ValueError('Historical benchmark identity or source mismatch')
    for job, phase, receipt, estimates in frozen:
        key = receipt['prediction_sha256']['submission.csv']
        if key not in scores:
            scores[key] = hidden_score(task, answers, estimates)
        value = scores[key]
        dev = receipt['attempt']['score']
        row = {'run_id': job['run_id'], 'phase': phase, 'hidden_score': value, 'dev_score': dev,
                     'generalization_gap': (value - dev) if task.lower else (dev - value),
                     'prediction_sha256': key}
        if history:
            row.update(historical_metrics(value, history, task.lower))
        rows.append(row)
    save(output, {'task': task_id, 'protocol_sha256': identity, 'rows': rows,
                  'label_sha256': expected_sha, 'scorer': 'v08-' + task.metric, 'graded_utc': utc(),
                  'benchmark_sha256': sha(benchmark) if benchmark else None})


def write_csv(path, columns, rows):
    with path.open('x', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def summarize(protocol, states, output, *, grading=(), billing=(), policies=(), inboxes=()):
    root = Path(protocol['output_root'])
    results, firsts, costs, gaps, pairs, receipts, decisions = [], [], [], [], [], [], []
    indexes = defaultdict(dict)
    live_versions = defaultdict(dict)
    receipts_by_run = defaultdict(list)
    by_phase, invoices = {}, {}
    for file in grading:
        record = read(file)
        if record['protocol_sha256'] != digest(protocol):
            raise ValueError('Grading protocol differs from campaign')
        for item in record['rows']:
            key = item['run_id'], item['phase']
            if key in by_phase and by_phase[key] != item:
                raise ValueError('Conflicting independent grades')
            by_phase[key] = item
    for source in billing:
        for row in read(source):
            if (row['request_id'] in invoices and invoices[row['request_id']] != row
                    or not finite_score(row['actual_cost']) or row['actual_cost'] < 0
                    or not row['currency']):
                raise ValueError('Conflicting or invalid billed request')
            invoices[row['request_id']] = row
    for policy in policies:
        state = read(policy)
        for n, decision in enumerate(state['rounds'], start=1):
            decisions.append({'rsi_file': str(policy), 'round': n, **decision})
    for inbox in inboxes:
        for path in inbox.glob('*/entry.json'):
            entry = read(path)
            if sha(file_at(path.parent, 'submission.csv')) != entry['submission_sha256']:
                raise ValueError('Archived live submission changed')
            for receipt in sorted(path.parent.glob('receipts/*.json')):
                item = {**entry, **read(receipt)}
                receipts.append(item)
                receipts_by_run[entry['run_id']].append(item)
    for job in protocol['groups']:
        key = job['run_id']
        machine = job['machine']
        group = root / key
        state = states[key]
        task = TASKS[job['task']]
        grade_result = by_phase.get((key, 'final'), {})
        result = read(group / 'group_result.json') if state == 'completed' else {}
        summary = {'run_id': key, 'task': task.id, 'arm': job['arm'], 'machine': machine, 'repeat': job['repeat'],
                   'metric': task.metric, 'lower': task.lower, 'state': state, 'dev_score': result.get('dev_score'),
                   'valid': result.get('valid'), 'model_requests': result.get('model_requests'),
                   'requests_reserved': result.get('requests_reserved'), 'stop_reason': result.get('stop_reason'),
                   'validation_only': protocol['validation_only'], 'hidden_score': grade_result.get('hidden_score'),
                   'generalization_gap': grade_result.get('generalization_gap'), 'public_auc': None,
                   'policy_sha256': job['policy_sha256'], 'wall_seconds': result.get('wall_seconds'),
                   'history_percentile': grade_result.get('history_percentile'),
                   'historical_medal': grade_result.get('historical_medal')}
        if result:
            final = snapshot_path(group, 'final')
            if final['prediction_sha256'] != result['prediction_sha256']:
                raise ValueError(f'Result disagrees with final freeze: {key}')
            if grade_result and grade_result['prediction_sha256'] != final['prediction_sha256'].get('submission.csv'):
                raise ValueError(f'Independent grade is stale: {key}')
            first = snapshot_path(group, 'first')
            if first['prediction_sha256'] != result['first_prediction_sha256']:
                raise ValueError(f'Result disagrees with first freeze: {key}')
            item = first['attempt'] or {}
            first_grade = by_phase.get((key, 'first'), {})
            if first_grade and first_grade['prediction_sha256'] != first['prediction_sha256'].get('submission.csv'):
                raise ValueError(f'First-attempt grade is stale: {key}')
            firsts.append({'run_id': key, 'task': task.id, 'arm': job['arm'], 'status': first['reason'],
                           'dev_score': item.get('score'), 'hidden_score': first_grade.get('hidden_score'),
                           'request_id': item.get('request_id'),
                           'same_prediction_as_final': bool(first['valid'] and first['prediction_sha256'] ==
                                                            final['prediction_sha256'])})
            matched = [row for row in receipts_by_run[key] if row['status'] == 'scored'
                       and row['submission_sha256'] == final['prediction_sha256'].get('submission.csv')]
            if matched and task.id == LIVE:
                summary['public_auc'] = matched[-1]['public_auc']
                summary['generalization_gap'] = result['dev_score'] - summary['public_auc']
        if summary['hidden_score'] is None and task.id != LIVE:
            gaps.append({'run_id': key, 'missing': 'independent_hidden_grade'})
        ledger = read(group / 'checkpoint.json')['requests'] if (group / 'checkpoint.json').exists() else []
        unique = {row['request_id']: row for row in ledger}
        if len(unique) != len(ledger):
            raise ValueError(f'Duplicate request accounting: {key}')
        for request in unique.values():
            bill = invoices.get(request['request_id'], {})
            usage = request.get('usage') or {}
            cost = {'run_id': key, 'request_id': request['request_id'], 'attempt': request['attempt'],
                    'status': request['status'], 'validation_only': protocol['validation_only'],
                    'input_tokens': usage.get('prompt_tokens'), 'output_tokens': usage.get('completion_tokens'),
                    'reasoning_tokens': (usage.get('completion_tokens_details') or {}).get('reasoning_tokens'),
                    'cache_hit_tokens': usage.get('prompt_cache_hit_tokens'),
                    'cache_miss_tokens': usage.get('prompt_cache_miss_tokens'),
                    'actual_cost': bill.get('actual_cost'), 'currency': bill.get('currency')}
            costs.append(cost)
            if not bill and not protocol['validation_only']:
                gaps.append({'run_id': key, 'missing': f'billing:{request["request_id"]}'})
        results.append(summary)
        indexes[(task.id, job['repeat'], job['policy_sha256'])][job['arm']] = summary
        if task.id == LIVE:
            live_versions[job['repeat']][job['policy_sha256']] = summary
    for (task_id, repeat, policy), rows in indexes.items():
        for base, experiment in [('M0', 'MK'), ('M0', 'M2'), ('M2', 'MK')]:
            a, b = rows.get(base), rows.get(experiment)
            if not a and not b:
                continue
            paired = {'task': task_id, 'repeat': repeat, 'policy_sha256': policy, 'base': base,
                      'experiment': experiment, 'base_run_id': a and a['run_id'],
                      'experiment_run_id': b and b['run_id']}
            paired['pair_status'] = ('missing_arm' if not (a and b) else
                'both_valid' if a['valid'] and b['valid'] else 'one_valid' if a['valid'] or b['valid'] else 'neither_valid')
            paired['dev_gain'] = paired['hidden_gain'] = None
            if paired['pair_status'] == 'both_valid':
                direction = -1 if TASKS[task_id].lower else 1
                paired['dev_gain'] = direction * (b['dev_score'] - a['dev_score'])
                if a['hidden_score'] is not None and b['hidden_score'] is not None:
                    paired['hidden_gain'] = direction * (b['hidden_score'] - a['hidden_score'])
            pairs.append(paired)
    for repeat, versions in live_versions.items():
        base = versions.get(digest(P0))
        for policy, experiment in versions.items():
            if policy == digest(P0):
                continue
            valid = bool(base and base['valid'] and experiment['valid'])
            pairs.append({'task': LIVE, 'repeat': repeat, 'policy_sha256': policy, 'base': 'P0',
                          'experiment': 'candidate_policy', 'base_run_id': base and base['run_id'],
                          'experiment_run_id': experiment['run_id'],
                          'pair_status': 'both_valid' if valid else 'unpaired',
                          'dev_gain': experiment['dev_score'] - base['dev_score'] if valid else None,
                          'public_gain': experiment['public_auc'] - base['public_auc'] if valid
                          and experiment['public_auc'] is not None and base['public_auc'] is not None else None})
    output.mkdir(parents=True, exist_ok=False)
    files = {
        'results.csv': (results, ('run_id', 'task', 'arm', 'machine', 'repeat', 'metric', 'state', 'valid',
                        'dev_score', 'hidden_score', 'public_auc', 'generalization_gap', 'history_percentile',
                        'historical_medal', 'policy_sha256', 'wall_seconds', 'requests_reserved',
                        'model_requests', 'stop_reason', 'validation_only')),
        'pairs.csv': (pairs, ('task', 'repeat', 'policy_sha256', 'base', 'experiment', 'base_run_id',
                     'experiment_run_id', 'pair_status', 'dev_gain', 'hidden_gain', 'public_gain')),
        'first_attempts.csv': (firsts, ('run_id', 'task', 'arm', 'status', 'dev_score', 'hidden_score',
                              'request_id', 'same_prediction_as_final')),
        'policy_decisions.csv': (decisions, ('rsi_file', 'round', 'version', 'parent_sha256', 'retained_version',
                                 'retained_sha256', 'decision', 'reason')),
        'costs.csv': (costs, ('run_id', 'request_id', 'attempt', 'status', 'validation_only', 'actual_cost',
                     'currency', 'input_tokens', 'output_tokens', 'reasoning_tokens', 'cache_hit_tokens', 'cache_miss_tokens')),
        'live_submissions.csv': (receipts, ('run_id', 'submission_sha256', 'validation_only', 'submission_id',
                                'status', 'oof_auc', 'public_auc', 'observed_utc', 'observed_beijing')),
        'missing_evidence.csv': (gaps, ('run_id', 'missing')),
    }
    for name, (rows, columns) in files.items():
        write_csv(output / name, columns, rows)
    lifecycle = dict(Counter(row['state'] for row in results))
    started = sum(row['state'] in ('completed', 'interrupted') for row in results)
    valid = sum(row['valid'] is True for row in results)
    save(output / 'summary.json', {'campaign': protocol['campaign'], 'protocol_sha256': digest(protocol),
         'validation_only': protocol['validation_only'], 'lifecycle': lifecycle, 'valid_frozen_groups': valid,
         'started_groups': started, 'valid_group_rate': valid / started if started else None,
         'actual_model_requests': sum((row['model_requests'] or 0) for row in results) if not any(
             row['state'] == 'interrupted' for row in results) else None, 'historical_medal_cost': None,
         'missing_items': len(gaps), 'scored_live_receipts': len({row['submission_id'] for row in receipts
             if row['status'] == 'scored' and not row['validation_only']})})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('task', choices=TASKS)
    parser.add_argument('private_labels', type=Path)
    parser.add_argument('label_sha256')
    parser.add_argument('output', type=Path)
    parser.add_argument('--benchmark', type=Path)
    args = parser.parse_args()
    from .manifest import load_manifest
    grade(load_manifest(args.manifest), args.task, args.private_labels, args.label_sha256, args.output, args.benchmark)
