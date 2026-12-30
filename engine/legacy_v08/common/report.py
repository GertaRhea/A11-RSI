"""Offline collection, official-function grading, percentiles, and billing merge."""
import argparse
import csv
import importlib.util
import json
import math
import sys
from pathlib import Path

from io_utils import read, write, sha, stamp


def csv_write(path, rows):
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with Path(path).open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def metric_gap(dev, hidden, lower):
    return hidden - dev if lower else dev - hidden


def beat_ratio(score, scores, lower):
    values = [float(x) for x in scores if math.isfinite(float(x))]
    worse = sum(x > score if lower else x < score for x in values)
    tied = sum(x == score for x in values)
    return (worse + .5 * tied) / len(values) if values else None


def grade(result_dir, backup, private_root):
    """Freeze exists BEFORE any hidden answer is loaded. Uses upstream definitions."""
    import ast
    import inspect
    import logging
    import numpy as np
    import pandas as pd
    import sklearn.metrics as sm
    directory = Path(result_dir)
    frozen = read(directory / 'frozen.json')
    group = read(directory / 'group_result.json')
    if not frozen['valid_final']:
        return {'status': 'no_valid_final', 'valid_submission': False, 'any_medal': False}
    for name, digest in frozen['prediction_sha256'].items():
        if sha(directory / 'final' / name) != digest:
            raise ValueError('Frozen submission changed')
    repo = Path(backup) / '02_DATA/mle_agent/mle-bench'
    competition = repo / 'mlebench/competitions' / group['competition_id']
    answers = (Path(backup) / '02_DATA/mle_agent/data/mlebench' /
               group['competition_id'] / 'prepared/private/test.csv')
    if group['task'] in ('insults', 'nomad'):
        answers = Path(private_root) / group['competition_id'] / 'test.csv'
        if not answers.exists():
            answers = Path(private_root) / 'new_tasks_20261203/private' / group['competition_id'] / 'test.csv'
    elif group['task'] == 'cactus':
        answers = Path(private_root).parent / 'a11-evaluation-formal-v01' / group['competition_id'] / 'test.csv'
    if not answers.is_file():
        raise ValueError('Hidden answers not found: ' + str(answers))
    from scipy.special import softmax
    from typing import Tuple
    namespaces = {'np': np, 'pd': pd, 'inspect': inspect, '__name__': 'official_frozen_definitions',
                  'metrics': sm, 'Tuple': Tuple, 'Path': Path, 'ndarray': np.ndarray, 'softmax': softmax,
                  'Any': object, 'Optional': __import__('typing').Optional,
                  'get_logger': logging.getLogger, 'logger': logging.getLogger('official-grading'),
                  **{name: getattr(sm, name) for name in dir(sm) if not name.startswith('_')}}
    from sklearn.preprocessing import LabelBinarizer, label_binarize
    namespaces.update(LabelBinarizer=LabelBinarizer, label_binarize=label_binarize)
    provenance = {}

    def definitions(path, selected=None):
        # Extract original definitions without rewriting their bodies or importing
        # unrelated Kaggle downloader/registry dependencies. This is not the CLI.
        path = Path(path)
        tree = ast.parse(path.read_text(encoding='utf-8-sig'))
        nodes = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.Assign, ast.AnnAssign)):
                names = {node.name} if hasattr(node, 'name') else set()
                if isinstance(node, ast.Assign):
                    names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
                if selected is None or names & set(selected):
                    nodes.append(node)
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), namespaces)
        provenance[str(path)] = sha(path)

    definitions(repo / 'mlebench/grade_helpers.py', ['InvalidSubmissionError', 'Grader'])
    definitions(repo / 'mlebench/competitions/utils.py')
    if (competition / 'classes.py').exists():
        definitions(competition / 'classes.py')
    definitions(competition / 'grade.py')
    grader = namespaces['Grader'].__new__(namespaces['Grader'])
    grader.name = 'upstream'
    grader.grade_fn = namespaces['grade']
    submission = pd.read_csv(directory / 'final/submission.csv')
    gold = pd.read_csv(answers)
    raw_score = float(grader.grade_fn(submission, gold))
    official_score = grader(submission, gold)
    if official_score is None or not math.isfinite(official_score):
        return {'status': 'invalid_submission', 'valid_submission': False, 'any_medal': False}
    leaderboard_path = competition / 'leaderboard.csv'
    leaderboard = pd.read_csv(leaderboard_path)
    lower = grader.is_lower_better(leaderboard)
    ranking = grader.rank_score(official_score, leaderboard)
    provenance[str(answers)] = sha(answers)
    provenance[str(leaderboard_path)] = sha(leaderboard_path)
    return {'status': 'graded', 'valid_submission': True, 'score': official_score,
            'raw_hidden_score': raw_score, **ranking,
            'any_medal': any(ranking[k] for k in ['gold_medal', 'silver_medal', 'bronze_medal']),
            'historical_beat_ratio': beat_ratio(official_score, leaderboard.score, lower),
            'beat_ratio_ties': 'half credit for numerically equal historical scores; agent score uses official 5dp rounding',
            'dev_to_hidden_gap': metric_gap(group['dev_metric'], raw_score, lower),
            'method': 'unmodified bundled Grader and competition grade definitions loaded through AST',
            'full_mlebench_cli': False, 'actual_kaggle_medal': False,
            'frozen_prediction_sha256': frozen['prediction_sha256'],
            'source_and_answer_sha256': provenance, 'graded_at': stamp()}


def collect(roots, output, backup=None, private_root=None, billing=None, expected_repeats=1):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    billed = {}
    if billing:
        with Path(billing).open(encoding='utf-8-sig', newline='') as f:
            for row in csv.DictReader(f):
                if row['run_id'] in billed:
                    raise ValueError('Duplicate billing row')
                amount = float(row['actual_cost'])
                if not math.isfinite(amount) or amount < 0 or not row['currency'] or not row['evidence']:
                    raise ValueError('Billing needs finite nonnegative amount, currency and evidence')
                billed[row['run_id']] = {**row, 'actual_cost': amount}
    groups = {}
    rows = []
    for root in roots:
        for p in sorted(Path(root).rglob('group_result.json')):
            group = read(p)
            signature = sha(p)
            run_id = group['run_id']
            if run_id in groups:
                if groups[run_id] != signature:
                    raise ValueError('Conflicting duplicate run identity: ' + run_id)
                continue
            groups[run_id] = signature
            official = {'status': 'pending'}
            if backup is not None and private_root is not None:
                try:
                    official = grade(p.parent, backup, private_root)
                except Exception as e:
                    official = {'status': 'grading_blocked', 'error': type(e).__name__ + ': ' + str(e)}
                write(output / 'official' / (run_id + '.json'), official)
            bill = billed.get(run_id, {})
            row = {**group, 'source_run_dir': str(p.parent),
                   'official_status': official['status'], 'valid_submission': official.get('valid_submission'),
                   'hidden_score': official.get('score'), 'any_medal': official.get('any_medal'),
                   'historical_beat_ratio': official.get('historical_beat_ratio'),
                   'dev_to_hidden_gap': official.get('dev_to_hidden_gap'),
                   'actual_api_cost': bill.get('actual_cost'), 'currency': bill.get('currency'),
                   'billing_evidence': bill.get('evidence')}
            row = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k,v in row.items()}
            rows.append(row)
    protocols = {(r['protocol'], r['model_profile_sha256'], r.get('agent_source_sha256')) for r in rows}
    if len(protocols) > 1:
        raise ValueError('Different budgets/model profiles/executors cannot be pooled in one comparison')
    expected = {(t,s,n) for t in ['spooky','leaf','insults','nomad','cactus']
                for s in ['independent','greedy','tree'] for n in range(1, expected_repeats+1)}
    seen = {(r['task'],r['strategy'],r['repeat']) for r in rows}
    if not seen.issubset(expected):
        raise ValueError('Unexpected task/strategy/repeat in collection')
    if len(seen) != len(rows):
        raise ValueError('Multiple run identities for the same planned experimental cell')
    for task, strategy, repeat in sorted(expected - seen):
        rows.append({'task': task, 'strategy': strategy, 'repeat': repeat,
                     'official_status': 'not_received', 'valid_submission': None,
                     'actual_api_cost': None, 'currency': None, 'gpu_allocated_hours': None})
    csv_write(output / 'runs.csv', rows)
    summary = []
    for strategy in ['independent', 'greedy', 'tree']:
        subset = [r for r in rows if r['strategy'] == strategy]
        completed = [r for r in subset if r['official_status'] in ('graded', 'invalid_submission', 'no_valid_final')]
        medals = sum(bool(r.get('any_medal')) for r in completed)
        costs = [r['actual_api_cost'] for r in subset]
        currency = {r['currency'] for r in subset if r['currency']}
        cost_complete = bool(subset) and all(c is not None for c in costs) and len(currency) == 1
        card_complete = bool(subset) and all(r.get('timing_complete') and r['gpu_allocated_hours'] is not None for r in subset)
        card_hours = sum(r['gpu_allocated_hours'] for r in subset) if card_complete else None
        # A blocked grader is NOT an invalid Agent submission. Keep rates pending.
        all_graded = bool(subset) and len(completed) == len(subset)
        summary.append({'strategy': strategy, 'planned_runs': len(subset),
            'received_runs': sum(r['official_status'] != 'not_received' for r in subset),
            'official_graded_runs': len(completed), 'official_metrics_complete_for_received_runs': all_graded,
            'valid_submission_rate': sum(bool(r['valid_submission']) for r in completed) / len(subset) if all_graded else None,
            'any_medal_rate': medals / len(subset) if all_graded else None,
            'medal_runs': medals, 'gpu_allocated_hours': card_hours,
            'actual_api_cost': sum(costs) if cost_complete else None,
            'currency': next(iter(currency)) if len(currency) == 1 else None,
            'gpu_hours_per_medal': card_hours / medals if all_graded and medals and card_complete else None,
            'api_cost_per_medal': sum(costs) / medals if all_graded and medals and cost_complete else None})
    csv_write(output / 'strategy_summary.csv', summary)
    write(output / 'collection.json', {'created_at': stamp(), 'runs': rows, 'summary': summary,
          'deduplicated_run_sha256': groups, 'paid_requests': 0,
          'expected_cells': len(expected), 'received_cells': len(seen),
          'missing_cells': [list(x) for x in sorted(expected - seen)],
          'scope': 'fixed five-task roster; unreceived/blocked grading stays pending, not failed',
          'missing_billing_is_null': True, 'raw_metrics_not_averaged_across_tasks': True})
    return summary


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--roots', type=Path, nargs='+', required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--backup', type=Path)
    p.add_argument('--private-root', type=Path)
    p.add_argument('--billing', type=Path)
    p.add_argument('--expected-repeats', type=int, default=1)
    a = p.parse_args()
    print(json.dumps(collect(a.roots, a.output, a.backup, a.private_root, a.billing, a.expected_repeats), ensure_ascii=False))
