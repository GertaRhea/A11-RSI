"""Deterministic validation fixtures. No model code is executed by the mock executor."""
import csv
import shutil
from pathlib import Path

from .manifest import P0, RELEASE
from .storage import save
from .tasks import INSULTS, NOMAD, TASKS, read_csv


def csv_write(path, columns, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', newline='', encoding='utf-8') as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows(rows)


def write_data(root, task):
    public = root / 'public'
    ids = [str(i) for i in range(6)]
    labels = [[i, *([int(i) % 2] * len(task.targets))] for i in ids]
    csv_write(public / 'train.csv', (task.id_column, 'feature', *task.targets),
              [[i, int(i) % 2, *target] for i, *target in labels])
    for split in ('dev', 'test'):
        csv_write(public / f'{split}.csv', (task.id_column, 'feature'),
                  [[i, int(i) % 2] for i in ids])
    if task.id == INSULTS:
        samples = [[0, '2026', f'comment {i}'] for i in ids]
    else:
        samples = [[i, *([0] * len(task.targets))] for i in ids]
    csv_write(public / 'sample_submission.csv', task.test_columns, samples)
    csv_write(root / 'evaluator/dev_labels.csv', (task.id_column, *task.targets), labels)


def make_demo(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=False)
    groups = []
    for index, task_id in enumerate((INSULTS, NOMAD), start=1):
        write_data(root / f'data-{index}', TASKS[task_id])
        groups.append({'run_id': f'demo-{index}', 'task': task_id, 'machine': f'PC0{index}',
                       'repeat': 1, 'order': 1, 'arm': 'M0', 'requires': [], 'policy': P0,
                       'data': f'data-{index}', 'max_calls': 3, 'seconds': 120,
                       'candidate_timeout': 10, 'threads': 2})
    shutil.copyfile(RELEASE / 'profile_official.json', root / 'profile.json')
    manifest = root / 'campaign.json'
    save(manifest, {'schema_version': 8, 'campaign': 'synthetic-offline', 'validation_only': True,
                    'model_profile': 'profile.json', 'output_root': 'runs', 'groups': groups})
    return manifest


def transport(profile, prompt, timeout, attempt):
    return {'finish_reason': 'length' if attempt == 1 else 'stop',
            'content': 'pass\n', 'returned_model': 'offline-fixture', 'usage': None}


def executor(code, data, output, log, timeout, threads):
    columns, source = read_csv(data / 'sample_submission.csv')
    _, dev = read_csv(data / 'dev.csv')
    task = next(task for task in TASKS.values() if columns == task.test_columns)
    rows = [[row[task.id_column], *([row['feature']] * len(task.targets))] for row in dev]
    csv_write(output / 'dev_predictions.csv', (task.id_column, *task.targets), reversed(rows))
    csv_write(output / 'submission.csv', columns, [[row[c] for c in columns] for row in source])
    return {'status': 'executed', 'execution_seconds': 0}
