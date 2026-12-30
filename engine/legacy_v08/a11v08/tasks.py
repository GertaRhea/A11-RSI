import csv
import math
from dataclasses import dataclass

from .storage import file_at, sha


@dataclass(frozen=True)
class Task:
    id: str
    kind: str
    id_column: str
    targets: tuple
    metric: str
    tags: tuple
    submission_columns: tuple = ()
    submission_id: str = ''
    assets: tuple = ()
    classes: tuple = ()

    @property
    def lower(self):
        return self.metric in {'rmsle', 'logloss'}

    @property
    def settings(self):
        return {'id': self.id, 'memory_tags': self.tags}

    @property
    def test_columns(self):
        return self.submission_columns or (self.id_column, *self.targets)


INSULTS = 'detecting-insults-in-social-commentary'
NOMAD = 'nomad2018-predict-transparent-conductors'
LIVE = 'playground-series-s6e12'
MAY = 'tabular-playground-series-may-2022'
JIGSAW = 'jigsaw-toxic-comment-classification-challenge'
PLANT = 'plant-pathology-2020-fgvc7'
DEC = 'tabular-playground-series-dec-2021'
DOGS = 'dogs-vs-cats-redux-kernels-edition'
TASKS = {
    INSULTS: Task(INSULTS, 'history', 'id', ('Insult',), 'auc',
                  ('text', 'classification', 'auc', 'probability_output'),
                  ('Insult', 'Date', 'Comment'), 'Comment'),
    NOMAD: Task(NOMAD, 'history', 'id', ('formation_energy_ev_natom', 'bandgap_energy_ev'),
                'rmsle', ('tabular', 'regression', 'budget')),
    LIVE: Task(LIVE, 'live', 'id', ('attrition',), 'auc',
               ('tabular', 'classification', 'auc', 'probability_output')),
    MAY: Task(MAY, 'lite', 'id', ('target',), 'auc',
              ('tabular', 'classification', 'auc', 'probability_output')),
    JIGSAW: Task(JIGSAW, 'lite', 'id', ('toxic', 'severe_toxic', 'obscene', 'threat', 'insult', 'identity_hate'),
                 'auc', ('text', 'classification', 'auc', 'probability_output')),
    PLANT: Task(PLANT, 'lite', 'image_id', ('healthy', 'multiple_diseases', 'rust', 'scab'),
                'auc', ('image', 'classification', 'auc', 'probability_output'), assets=('images.zip',)),
    DEC: Task(DEC, 'lite', 'Id', ('Cover_Type',), 'accuracy',
              ('tabular', 'classification'), classes=tuple(map(str, range(1, 8)))),
    DOGS: Task(DOGS, 'lite', 'id', ('label',), 'logloss',
               ('image', 'classification', 'probability_output'), assets=('images.zip',)),
}


def read_csv(path):
    with path.open(encoding='utf-8-sig', newline='') as handle:
        reader = csv.DictReader(handle, strict=True)
        columns = tuple(reader.fieldnames or ())
        if not columns or len(set(columns)) != len(columns) or '' in columns:
            raise ValueError(f'Missing or duplicate columns: {path.name}')
        rows = list(reader)
    if not rows or any(None in row or None in row.values() for row in rows):
        raise ValueError(f'Empty or malformed CSV: {path.name}')
    return columns, rows


def by_id(rows, key):
    keyed = {}
    for row in rows:
        label = row.get(key)
        if not label or label in keyed:
            raise ValueError(f'Missing or repeated ID in {key}')
        keyed[label] = row
    return keyed


def number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError('Non-finite value')
    return value


def prediction_values(rows, task):
    for row in rows:
        for column in task.targets:
            if task.metric == 'accuracy':
                if row[column] not in task.classes:
                    raise ValueError(f'Invalid category in {column}')
                continue
            value = number(row[column])
            if value < 0 or (task.metric != 'rmsle' and value > 1):
                raise ValueError(f'Prediction out of range in {column}')


def auc(truth, scores):
    ones = sum(truth)
    zeros = len(truth) - ones
    if ones == 0 or zeros == 0 or set(truth) != {0, 1}:
        raise ValueError('ROC AUC requires both binary classes')
    pairs = sorted(zip(scores, truth))
    from itertools import groupby
    lower_negatives = 0
    concordant = 0.0
    for _, bucket in groupby(pairs, key=lambda row: row[0]):
        values = [label for _, label in bucket]
        positives = sum(values)
        negatives = len(values) - positives
        concordant += positives * (lower_negatives + negatives / 2)
        lower_negatives += negatives
    return concordant / (ones * zeros)


def score(task, expected, predictions):
    actual = by_id(expected, task.id_column)
    predicted = by_id(predictions, task.id_column)
    if actual.keys() != predicted.keys():
        raise ValueError('Prediction IDs differ from label IDs')
    prediction_values(predictions, task)
    scores = []
    for target in task.targets:
        truth = [actual[key][target] for key in actual]
        values = [predicted[key][target] for key in actual]
        if task.metric == 'accuracy':
            scores.append(sum(a == b for a, b in zip(truth, values)) / len(values))
            continue
        truth, values = list(map(number, truth)), list(map(number, values))
        if task.metric == 'auc':
            scores.append(auc(truth, values))
        elif task.metric == 'rmsle':
            scores.append(math.sqrt(sum((math.log1p(a) - math.log1p(b)) ** 2
                                         for a, b in zip(truth, values)) / len(values)))
        elif task.metric == 'logloss':
            epsilon = math.ulp(1.0)
            values = [min(1 - epsilon, max(epsilon, p)) for p in values]
            if set(truth) - {0, 1}:
                raise ValueError('Log loss requires binary labels')
            scores.append(-sum(math.log(p) if y else math.log1p(-p)
                               for y, p in zip(truth, values)) / len(values))
    return sum(scores) / len(scores)


def hidden_score(task, expected, predictions):
    if task.id == JIGSAW:
        actual = by_id(expected, task.id_column)
        predicted = by_id(predictions, task.id_column)
        if actual.keys() != predicted.keys():
            raise ValueError('Prediction IDs differ from hidden IDs')
        kept = set()
        for key, row in actual.items():
            labels = {row[column] for column in task.targets}
            if labels == {'-1'}:
                continue
            if '-1' in labels:
                raise ValueError('Inconsistent Jigsaw ignored-row labels')
            kept.add(key)
        expected = [row for key, row in actual.items() if key in kept]
        predictions = [row for key, row in predicted.items() if key in kept]
    if task.id == INSULTS:
        def align(rows):
            return [{**row, 'id': str(idx)} for idx, row in enumerate(rows)]
        keys = ('Date', 'Comment')
        if [tuple(row[k] for k in keys) for row in expected] != [tuple(row[k] for k in keys) for row in predictions]:
            raise ValueError('Hidden Insults Date/Comment sequence mismatch')
        expected, predictions = align(expected), align(predictions)
    return score(task, expected, predictions)


def public_hashes(public, task):
    names = ['train.csv', 'dev.csv', 'test.csv', 'sample_submission.csv']
    names.extend(getattr(task, 'assets', ()))
    return {name: sha(file_at(public, name)) for name in names}


def validate_submission(task, sample_path, prediction_path, preserve_order=False):
    _, samples = read_csv(sample_path)
    columns, predicted = read_csv(prediction_path)
    if columns != task.test_columns:
        raise ValueError('Submission columns differ from contract')
    if task.id == INSULTS:
        # The original contest can repeat comments; (Date, Comment) plus row order
        # preserves that contract without silently dropping duplicate comments.
        keys = ('Date', 'Comment')
        if [tuple(row[c] for c in keys) for row in samples] != [
                tuple(row[c] for c in keys) for row in predicted]:
            raise ValueError('Insults submission Date/Comment sequence differs from sample')
    else:
        id_col = task.submission_id or task.id_column
        expected, actual = by_id(samples, id_col), by_id(predicted, id_col)
        if expected.keys() != actual.keys() or (preserve_order and list(expected) != list(actual)):
            raise ValueError('Submission IDs or order differ from sample')
    prediction_values(predicted, task)
    return predicted


def evaluate(task, public, labels, output):
    columns, predicted = read_csv(file_at(output, 'dev_predictions.csv'))
    if columns != (task.id_column, *task.targets):
        raise ValueError('Development prediction columns differ from contract')
    validate_submission(task, file_at(public, 'sample_submission.csv'),
                        file_at(output, 'submission.csv'), preserve_order=task.kind == 'live')
    _, expected = read_csv(labels)
    return score(task, expected, predicted)
