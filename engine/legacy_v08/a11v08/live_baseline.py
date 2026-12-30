"""A local fixed-fold reference for pipeline checks, using the Python standard library."""
import argparse
import math
import statistics
from collections import Counter
from pathlib import Path

from .live import run_folds, write_rows
from .storage import file_at, save, sha
from .tasks import LIVE, TASKS, evaluate, read_csv


def fit_fold(code, data, output, log, timeout, threads):
    columns, train = read_csv(data / 'train.csv')
    classes = [[row for row in train if row['attrition'] == label] for label in ('0', '1')]
    features = []
    for key in columns:
        if key in ('id', 'attrition'):
            continue
        values = [[row[key] for row in group] for group in classes]
        try:
            numeric = [[float(value) for value in group] for group in values]
            if not all(math.isfinite(value) for group in numeric for value in group):
                raise ValueError('Missing numeric values')
            means = [statistics.mean(group) for group in numeric]
            variances = [max(1e-4, statistics.pvariance(group)) for group in numeric]
        except (ValueError, OverflowError):
            counts = [Counter(group) for group in values]
            vocab = len(counts[0].keys() | counts[1].keys()) + 1
            features.append((key, 'category', counts, [len(group) + vocab for group in values]))
        else:
            features.append((key, 'numeric', means, variances))

    def predict(row):
        estimates = [math.log(len(group) / len(train)) for group in classes]
        for key, kind, first, second in features:
            if kind == 'numeric':
                try:
                    value = float(row[key])
                except ValueError:
                    continue
                if not math.isfinite(value):
                    continue
                for i in range(2):
                    z = max(-100, min(100, (value - first[i]) / math.sqrt(second[i])))
                    estimates[i] -= .5 * (math.log(second[i]) + z * z)
            else:
                for i in range(2):
                    estimates[i] += math.log((first[i][row[key]] + 1) / second[i])
        delta = max(-40, min(40, estimates[1] - estimates[0]))
        return 1 / (1 + math.exp(-delta))

    for source, target in [('dev.csv', 'dev_predictions.csv'), ('test.csv', 'submission.csv')]:
        _, rows = read_csv(data / source)
        estimates = {row['id']: predict(row) for row in rows}
        if source == 'test.csv':
            _, rows = read_csv(data / 'sample_submission.csv')
        write_rows(output / target, ('id', 'attrition'),
                   ({'id': row['id'], 'attrition': estimates[row['id']]} for row in rows))
    return {'status': 'executed'}


def baseline(data, output):
    import shutil
    output.mkdir(parents=True, exist_ok=False)
    staging = output / 'inputs'
    staging.mkdir()
    for name in ('train.csv', 'dev.csv', 'test.csv', 'sample_submission.csv'):
        shutil.copyfile(file_at(data / 'public', name), staging / name)
    shutil.copyfile(file_at(data, 'folds.csv'), staging / 'folds.csv')
    predictions = output / 'predictions'
    result = run_folds(fit_fold, None, staging, predictions, output / 'fold_logs', 900, 2)
    if result['status'] != 'executed':
        raise ValueError(f'Local baseline did not produce OOF predictions: {result["status"]}')
    auc = evaluate(TASKS[LIVE], staging, file_at(data / 'evaluator', 'dev_labels.csv'), predictions)
    record = {'validation_only': True, 'model_requests': 0, 'oof_auc': auc,
              'fold_sha256': sha(staging / 'folds.csv'), 'completed_folds': result['completed_folds']}
    save(output / 'baseline.json', record)
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('data', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    print(baseline(args.data, args.output))
