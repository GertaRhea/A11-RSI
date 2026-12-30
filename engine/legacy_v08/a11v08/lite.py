"""Prepare local Lite inputs from MLE-bench public inputs or preserved v07 splits."""
import argparse
import hashlib
import random
from collections import defaultdict
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from .live import write_rows
from .storage import file_at, save, sha
from .tasks import DOGS, JIGSAW, PLANT, TASKS, by_id, read_csv


def split(task, rows, fraction):
    buckets = defaultdict(list)
    for row in rows:
        buckets[tuple(row[c] for c in task.targets)].append(row[task.id_column])
    for seed in range(42, 106):
        rng = random.Random(seed)
        selected = set()
        for ids in buckets.values():
            ids.sort()
            rng.shuffle(ids)
            if len(ids) > 1:
                selected.update(ids[:min(len(ids) - 1, max(1, round(len(ids) * fraction)))])
        train = [row for row in rows if row[task.id_column] not in selected]
        dev = [row for row in rows if row[task.id_column] in selected]
        if dev and all({row[c] for row in dev} == {row[c] for row in train} == {'0', '1'}
                       for c in task.targets) and task.metric in ('auc', 'logloss'):
            return train, dev, seed
        if dev and task.metric == 'accuracy' and set(task.classes) == {row[task.targets[0]] for row in train}:
            return train, dev, seed
        # Rare multilabel combinations can fall in singleton buckets.
        if task.id == JIGSAW:
            ids = sorted(row[task.id_column] for row in rows)
            rng.shuffle(ids)
            selected = set(ids[:max(1, round(len(ids) * fraction))])
            train = [row for row in rows if row[task.id_column] not in selected]
            dev = [row for row in rows if row[task.id_column] in selected]
            if all({row[c] for row in dev} == {row[c] for row in train} == {'0', '1'} for c in task.targets):
                return train, dev, seed
    raise ValueError('Cannot create a development split with the required classes')


def zip_entries(archive):
    paths = {}
    for item in archive.infolist():
        path = PurePosixPath(item.filename)
        if (path.is_absolute() or '..' in path.parts or '\\' in item.filename
                or (item.external_attr >> 16) & 0o170000 == 0o120000):
            raise ValueError('Unsafe image ZIP path')
        if item.is_dir():
            continue
        if path.suffix.lower() not in ('.jpg', '.jpeg', '.png') or path.name in paths:
            raise ValueError('Unexpected or duplicate image ZIP member')
        paths[path.name] = item
    return paths


def pack_images(path, splits):
    seen = {}
    with ZipFile(path, 'x', allowZip64=True) as archive:
        for split_name, entries in splits.items():
            for public_name, load in entries:
                blob = load()
                checksum = hashlib.sha256(blob).hexdigest()
                if checksum in seen and seen[checksum] != split_name:
                    raise ValueError('Exact image duplicate across data partitions')
                seen[checksum] = split_name
                archive.writestr(public_name, blob)


def dogs_input(source, target, fraction):
    task = TASKS[DOGS]
    _, sample = read_csv(file_at(source, 'sample_submission.csv'))
    with ZipFile(file_at(source, 'train.zip')) as train_zip, ZipFile(file_at(source, 'test.zip')) as test_zip:
        train_paths, test_paths = zip_entries(train_zip), zip_entries(test_zip)
        rows = []
        for idx, filename in enumerate(sorted(train_paths)):
            label = filename.split('.')[0]
            if label not in ('cat', 'dog'):
                raise ValueError('Expected MLE-bench cat.* or dog.* training files')
            rows.append({'id': f'labeled-{idx}', 'label': str(int(label == 'dog')), 'source': filename})
        train, dev, seed = split(task, rows, fraction)
        test = [{'id': key, 'source': f'{key}.jpg'} for key in by_id(sample, 'id')]
        partitions = {'train': (train, train_zip, train_paths), 'dev': (dev, train_zip, train_paths),
                      'test': (test, test_zip, test_paths)}
        target.mkdir(parents=True, exist_ok=False)
        public = target / 'public'
        write_rows(public / 'train.csv', ('id', 'label'), train)
        write_rows(public / 'dev.csv', ('id',), dev)
        write_rows(public / 'test.csv', ('id',), test)
        write_rows(public / 'sample_submission.csv', ('id', 'label'), sample)
        write_rows(target / 'evaluator/dev_labels.csv', ('id', 'label'), dev)
        packs = {}
        for partition, (part_rows, archive, paths) in partitions.items():
            if any(row['source'] not in paths for row in part_rows):
                raise ValueError('Missing expected Dogs image in the public archives')
            packs[partition] = [(f'{row["id"]}.jpg', lambda f=paths[row['source']], z=archive: z.read(f))
                                for row in part_rows]
        pack_images(public / 'images.zip', packs)
        return seed, ('train.zip', 'test.zip', 'sample_submission.csv')


def prepare(task_id, source, target, fraction=.2):
    task = TASKS[task_id]
    if task.kind != 'lite' or not 0 < fraction < 1:
        raise ValueError('Expected a Lite task and a valid development fraction')
    if task.id == DOGS:
        seed, source_files = dogs_input(source, target, fraction)
    else:
        source_files = ('train.csv', 'test.csv', 'sample_submission.csv')
        train_cols, original = read_csv(file_at(source, 'train.csv'))
        test_cols, test = read_csv(file_at(source, 'test.csv'))
        sample_cols, samples = read_csv(file_at(source, 'sample_submission.csv'))
        keys = by_id(original, task.id_column)
        test_keys = by_id(test, task.id_column)
        features = tuple(col for col in train_cols if col not in task.targets)
        if (not set(task.targets).issubset(train_cols) or set(test_cols) != set(features)
                or set(sample_cols) != set(task.test_columns) or keys.keys() & test_keys.keys()
                or test_keys.keys() != by_id(samples, task.id_column).keys()):
            raise ValueError('MLE-bench public input contract mismatch')
        if task.id == JIGSAW:
            original = [row for row in original if any(row[c] != '-1' for c in task.targets)]
        train, dev, seed = split(task, original, fraction)
        target.mkdir(parents=True, exist_ok=False)
        public = target / 'public'
        write_rows(public / 'train.csv', train_cols, train)
        write_rows(public / 'dev.csv', features, dev)
        write_rows(public / 'test.csv', features, test)
        write_rows(public / 'sample_submission.csv', task.test_columns, samples)
        write_rows(target / 'evaluator/dev_labels.csv', (task.id_column, *task.targets), dev)
        if task.id == PLANT:
            partitions = {}
            for tag, rows in [('train', train), ('dev', dev), ('test', test)]:
                paths = [file_at(source / 'images', f'{row[task.id_column]}.jpg') for row in rows]
                partitions[tag] = [(path.name, path.read_bytes) for path in paths]
            pack_images(public / 'images.zip', partitions)
    record = {'competition': task.id, 'seed': seed, 'dev_fraction_requested': fraction,
              'source_sha256': {name: sha(file_at(source, name)) for name in source_files},
              'frozen_csv_sha256': {name: sha(target / name) for name in (
                  'public/train.csv', 'public/dev.csv', 'public/test.csv', 'public/sample_submission.csv',
                  'evaluator/dev_labels.csv')}, 'official_metric': task.metric,
              'review_required': ['data_and_contest_permission', 'upstream_known_leakage',
                                  'near_duplicate_images'] if task.assets else [
                                  'data_and_contest_permission', 'upstream_known_leakage']}
    if task.assets:
        record['image_archive_sha256'] = sha(target / 'public/images.zip')
    save(target / 'data_manifest.json', record)
    return record


def import_v07(task_id, source, target):
    """Copy the original v07 split and its evaluator files, preserving byte identity."""
    import shutil
    task = TASKS[task_id]
    if task.kind != 'history':
        raise ValueError('Expected a v07 development task')
    files = {name: file_at(source / 'agent_task', name)
             for name in ('train.csv', 'dev.csv', 'test.csv', 'sample_submission.csv')}
    labels = file_at(source / 'evaluator', 'dev_labels.csv')
    target.mkdir(parents=True, exist_ok=False)
    (target / 'public').mkdir()
    (target / 'evaluator').mkdir()
    for name, path in files.items():
        shutil.copyfile(path, target / 'public' / name)
    shutil.copyfile(labels, target / 'evaluator/dev_labels.csv')
    save(target / 'data_manifest.json', {'competition': task.id, 'source': 'v07-fixed-split',
         'original_sha256': {name: sha(path) for name, path in {**files, 'dev_labels': labels}.items()}})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('task', choices=[key for key, value in TASKS.items() if value.kind in ('lite', 'history')])
    parser.add_argument('source', type=Path)
    parser.add_argument('target', type=Path)
    parser.add_argument('--dev-fraction', type=float, default=.2)
    args = parser.parse_args()
    if TASKS[args.task].kind == 'history':
        import_v07(args.task, args.source, args.target)
    else:
        print(prepare(args.task, args.source, args.target, args.dev_fraction))
