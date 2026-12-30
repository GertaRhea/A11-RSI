"""Fixed-fold live validation and review-only submission receipts."""
import argparse
import csv
import random
import shutil
import time
from pathlib import Path
from zoneinfo import ZoneInfo
from datetime import datetime

from .storage import copy_verified, file_at, lock, read, save, sha, utc
from .tasks import LIVE, TASKS, by_id, read_csv, validate_submission


def write_rows(path, columns, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def split_rows(rows, group_col=None):
    rng = random.Random(42)
    if group_col:
        entities = {}
        for row in rows:
            if not row.get(group_col):
                raise ValueError('Grouping column has missing IDs')
            entities.setdefault(row[group_col], []).append(row)
        buckets = [[], []]
        for entity in sorted(entities):
            group = entities[entity]
            outcomes = {row['attrition'] for row in group}
            if len(outcomes) != 1:
                raise ValueError('An entity has mixed labels; supply a reviewed grouped split')
            buckets[int(group[0]['attrition'])].append(group)
    else:
        buckets = [[[row] for row in rows if row['attrition'] == label] for label in ('0', '1')]
    result = {}
    for bucket in buckets:
        if len(bucket) < 5:
            raise ValueError('Five stratified folds require at least five independent units per class')
        bucket.sort(key=lambda group: group[0]['id'])
        rng.shuffle(bucket)
        for index, group in enumerate(bucket):
            result.update({row['id']: index % 5 for row in group})
    return result


def prepare(raw, target, positive='1', negative='0', group_col=None):
    source = {name: file_at(raw, name) for name in ('train.csv', 'test.csv', 'sample_submission.csv')}
    train_columns, train = read_csv(source['train.csv'])
    test_columns, test = read_csv(source['test.csv'])
    sample_columns, sample = read_csv(source['sample_submission.csv'])
    features = tuple(name for name in train_columns if name != 'attrition')
    if ('attrition' not in train_columns or test_columns != features
            or sample_columns != ('id', 'attrition')):
        raise ValueError('Unexpected train, test or sample columns')
    train_ids, test_ids, sample_ids = by_id(train, 'id'), by_id(test, 'id'), by_id(sample, 'id')
    if train_ids.keys() & test_ids.keys() or test_ids.keys() != sample_ids.keys():
        raise ValueError('Train-test IDs overlap or sample IDs differ from test')
    if positive == negative or {row['attrition'] for row in train} != {positive, negative}:
        raise ValueError('Positive and negative class mapping must match the observed labels')
    for row in train:
        row['attrition'] = '1' if row['attrition'] == positive else '0'
    folds = split_rows(train, group_col)
    target.mkdir(parents=True, exist_ok=False)
    public = target / 'public'
    write_rows(public / 'train.csv', train_columns, train)
    write_rows(public / 'dev.csv', features, train)
    write_rows(public / 'test.csv', test_columns, test)
    write_rows(public / 'sample_submission.csv', sample_columns, sample)
    write_rows(target / 'evaluator/dev_labels.csv', ('id', 'attrition'), train)
    write_rows(target / 'folds.csv', ('id', 'fold'), [{'id': key, 'fold': idx} for key, idx in folds.items()])
    record = {'task': LIVE, 'seed': 42, 'fold_count': 5, 'group_column': group_col,
              'positive_label': positive, 'negative_label': negative, 'train_rows': len(train),
              'test_rows': len(test), 'feature_columns': features, 'input_sha256': {
                  name: sha(path) for name, path in source.items()},
              'fold_sha256': sha(target / 'folds.csv'), 'candidate_cv': 'five held-out model fits',
              'final_test_rule': 'mean of five held-out model test predictions'}
    save(target / 'data_manifest.json', record)
    validate_folds(public, target / 'folds.csv')
    return record


def validate_folds(public, folds_path):
    _, train = read_csv(file_at(public, 'train.csv'))
    columns, folds = read_csv(folds_path)
    if columns != ('id', 'fold'):
        raise ValueError('Fold contract requires id,fold')
    folds = {key: row['fold'] for key, row in by_id(folds, 'id').items()}
    expected = {str(i) for i in range(5)}
    if by_id(train, 'id').keys() != folds.keys() or set(folds.values()) != expected:
        raise ValueError('Fold IDs differ or folds must be numbered 0 through 4')
    for fold in expected:
        if {row['attrition'] for row in train if folds[row['id']] == fold} != {'0', '1'}:
            raise ValueError(f'Fold {fold} has a single class')
    return folds


def run_folds(executor, code, data, output, log, timeout, threads):
    started = time.monotonic()
    columns, train = read_csv(file_at(data, 'train.csv'))
    _, sample = read_csv(file_at(data, 'sample_submission.csv'))
    test_totals = {row['id']: 0.0 for row in sample}
    folds = validate_folds(data, file_at(data, 'folds.csv'))
    oof = {}
    for index in range(5):
        work = output.parent / log.stem / f'fold-{index}'
        inputs, predictions = work / 'public', work / 'predictions'
        predictions.mkdir(parents=True)
        dev = [row for row in train if folds[row['id']] == str(index)]
        write_rows(inputs / 'train.csv', columns, (row for row in train if folds[row['id']] != str(index)))
        write_rows(inputs / 'dev.csv', tuple(c for c in columns if c != 'attrition'), dev)
        for name in ('test.csv', 'sample_submission.csv'):
            shutil.copyfile(data / name, inputs / name)
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            return {'status': 'execution_timeout', 'execution_seconds': time.monotonic() - started}
        result = executor(code, inputs, predictions, work / 'run.log', remaining, threads)
        if result['status'] != 'executed':
            return {**result, 'execution_seconds': time.monotonic() - started}
        try:
            actual_columns, rows = read_csv(file_at(predictions, 'dev_predictions.csv'))
            matrix = by_id(rows, 'id')
            if actual_columns != ('id', 'attrition') or matrix.keys() != by_id(dev, 'id').keys():
                raise ValueError('OOF fold does not match held-out IDs')
            estimates = validate_submission(TASKS[LIVE], inputs / 'sample_submission.csv',
                                            file_at(predictions, 'submission.csv'), preserve_order=True)
            oof.update(matrix)
            for row in estimates:
                test_totals[row['id']] += float(row['attrition']) / 5
            save(work / 'fold_result.json', {'fold': index, 'held_out': len(dev),
                 'dev_sha256': sha(predictions / 'dev_predictions.csv'),
                 'test_sha256': sha(predictions / 'submission.csv')})
        except (ValueError, OSError, KeyError):
            return {'status': 'format_failed', 'execution_seconds': time.monotonic() - started}
    write_rows(output / 'dev_predictions.csv', ('id', 'attrition'), (oof[row['id']] for row in train))
    write_rows(output / 'submission.csv', ('id', 'attrition'),
               ({'id': key, 'attrition': value} for key, value in test_totals.items()))
    return {'status': 'executed', 'execution_seconds': time.monotonic() - started, 'completed_folds': 5}


def enqueue(group, inbox):
    manifest, result, frozen = [read(group / name) for name in ('manifest.json', 'group_result.json', 'frozen.json')]
    if manifest['task'] != LIVE or not result['valid'] or not frozen['valid']:
        raise ValueError('Only a valid live freeze can enter the inbox')
    if len({item['protocol_sha256'] for item in (manifest, result, frozen)}) != 1:
        raise ValueError('Live freeze protocol mismatch')
    source = file_at(group / 'final', 'submission.csv')
    provisional = file_at(group / 'final', 'dev_predictions.csv')
    key = sha(source)
    hashes = frozen['prediction_sha256']
    if hashes != result['prediction_sha256'] or key != hashes['submission.csv'] or sha(provisional) != hashes['dev_predictions.csv']:
        raise ValueError('Live prediction hash mismatch')
    receipt = inbox / key
    with lock(inbox / '.locks' / (key + '.lock')):
        entry_file = receipt / 'entry.json'
        if entry_file.exists():
            return read(entry_file)
        copy_verified(source, receipt / 'submission.csv')
        copy_verified(provisional, receipt / 'oof.csv')
        entry = {'state': 'pending_review', 'submission_sha256': key, 'oof_sha256': sha(provisional),
                 'run_id': result['run_id'], 'oof_auc': result['dev_score'],
                 'policy_sha256': result['policy_sha256'], 'model_sha256': manifest['model_sha256'],
                 'fold_sha256': manifest['data_sha256']['folds'], 'queued_utc': utc(),
                 'validation_only': manifest['validation_only']}
        save(entry_file, entry)
        return entry


def record_receipt(entry, observation):
    """Store observations supplied from a mock or previously acquired official receipt."""
    with lock(entry.parent / '.locks' / (entry.name + '.lock')):
        provenance = read(entry / 'entry.json')
        if sha(file_at(entry, 'submission.csv')) != provenance['submission_sha256']:
            raise ValueError('Inbox submission changed')
        status = observation['status']
        allowed = {'timeout', 'forbidden', 'pending', 'scored'}
        if status not in allowed:
            raise ValueError('Unknown receipt status')
        receipt = {'status': status, 'message': str(observation.get('message', ''))[:500],
                   'observed_utc': utc(), 'observed_beijing': datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(),
                   'submission_id': observation.get('submission_id'), 'public_auc': None,
                   'validation_only': provenance['validation_only']}
        if status == 'scored':
            value = observation.get('public_auc')
            if not receipt['submission_id'] or type(value) not in (int, float) or not 0 <= value <= 1:
                raise ValueError('Scored receipts require an ID and valid public AUC')
            receipt['public_auc'] = value
        receipt['next_action'] = {'scored': 'none', 'timeout': 'query_existing_history',
                                  'forbidden': 'review_permissions', 'pending': 'query_existing_history'}[status]
        path = entry / 'receipts' / f'{time.time_ns()}.json'
        save(path, receipt)
        return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('prepare', 'enqueue', 'receipt'))
    parser.add_argument('source', type=Path)
    parser.add_argument('target', type=Path)
    parser.add_argument('--positive', default='1')
    parser.add_argument('--negative', default='0')
    parser.add_argument('--group-column')
    args = parser.parse_args()
    if args.action == 'prepare':
        print(prepare(args.source, args.target, args.positive, args.negative, args.group_column))
    elif args.action == 'enqueue':
        print(enqueue(args.source, args.target))
    else:
        print(record_receipt(args.source, read(args.target)))


if __name__ == '__main__':
    main()
