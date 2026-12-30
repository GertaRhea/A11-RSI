"""Cactus outer split matches bundled MLE-bench (test_size=.19, random_state=0)."""
import io
import json
import zipfile
from pathlib import Path


def prepare(archive, trial, private):
    import pandas as pd
    from sklearn.model_selection import train_test_split
    from io_utils import write, sha
    archive, trial, private = map(Path, (archive, trial, private))
    if trial.exists():
        if (trial / 'manifest.json').exists():
            m = json.loads((trial / 'manifest.json').read_text())
            if m['archive_sha256'] != sha(archive):
                raise ValueError('Cactus archive changed')
            for key, digest in m['public_and_dev_sha256'].items():
                if sha(trial / key) != digest:
                    raise ValueError('Cactus prepared file changed: ' + key)
            if sha(private / 'test.csv') != m['hidden_answers_sha256']:
                raise ValueError('Cactus hidden data changed')
            return m
        raise ValueError('Refusing to overwrite existing Cactus preparation')
    with zipfile.ZipFile(archive) as z:
        if z.testzip() is not None:
            raise ValueError('Cactus ZIP CRC failed')
        original = pd.read_csv(z.open('train.csv'))
        outer_train, hidden = train_test_split(original, test_size=.19, random_state=0)
        train, dev = train_test_split(outer_train, test_size=.2, random_state=42,
                                     stratify=outer_train.has_cactus)
        for a, b in [(train, dev), (train, hidden), (dev, hidden)]:
            if set(a.id) & set(b.id):
                raise ValueError('Cactus partitions overlap')
        reuse_private = private.exists()
        if reuse_private:
            if not (private / 'test.csv').is_file():
                raise ValueError('Existing private directory is incomplete')
            pd.testing.assert_frame_equal(pd.read_csv(private / 'test.csv').reset_index(drop=True),
                                          hidden.reset_index(drop=True))
        agent = trial / 'agent_task'
        agent.mkdir(parents=True)
        (trial / 'evaluator').mkdir()
        private.mkdir(parents=True,exist_ok=True)
        train.to_csv(agent / 'train.csv', index=False)
        dev[['id']].to_csv(agent / 'dev.csv', index=False)
        hidden[['id']].to_csv(agent / 'test.csv', index=False)
        hidden[['id']].assign(has_cactus=.5).to_csv(agent / 'sample_submission.csv', index=False)
        dev.to_csv(trial / 'evaluator/dev_labels.csv', index=False)
        if not reuse_private:
            hidden.to_csv(private / 'test.csv', index=False)
        # The original unlabeled Kaggle test.zip is deliberately not used as MLE-bench test.
        with zipfile.ZipFile(io.BytesIO(z.read('train.zip'))) as images:
            members = {Path(n).name: n for n in images.namelist() if not n.endswith('/')}
            if len(members) != len(set(original.id)):
                raise ValueError('Unexpected Cactus image inventory')
            with zipfile.ZipFile(agent / 'images.zip', 'w', zipfile.ZIP_STORED) as out:
                for name in original.id:
                    if Path(name).name != name or name not in members:
                        raise ValueError('Invalid or missing image id')
                    out.writestr(name, images.read(members[name]))
    m = {'task': 'aerial-cactus-identification', 'version': 'formal-cactus-v01',
         'archive_sha256': sha(archive), 'outer_split': 'test_size=.19, random_state=0, no stratify',
         'dev_split': '20% of outer_train, random_state=42, stratify has_cactus',
         'rows': {'train': len(train), 'dev': len(dev), 'test': len(hidden)},
         'hidden_answers_sha256': sha(private / 'test.csv'),
         'public_and_dev_sha256': {str(f.relative_to(trial)): sha(f)
                                  for f in trial.rglob('*') if f.is_file()}}
    write(trial / 'manifest.json', m)
    return m


def score(trial, predictions):
    import numpy as np
    import pandas as pd
    from sklearn.metrics import roc_auc_score
    trial, predictions = Path(trial), Path(predictions)
    gold = pd.read_csv(trial / 'evaluator/dev_labels.csv')
    dev = pd.read_csv(predictions / 'dev_predictions.csv')
    for name in ['dev_predictions.csv', 'submission.csv']:
        frame = pd.read_csv(predictions / name)
        if list(frame) != ['id', 'has_cactus'] or frame.id.duplicated().any():
            raise ValueError('Cactus output schema or duplicate IDs')
        values = frame.has_cactus.to_numpy(dtype=float)
        if not np.isfinite(values).all() or ((values < 0) | (values > 1)).any():
            raise ValueError('Cactus probabilities must be finite and within [0,1]')
    if list(dev.id) != list(gold.id):
        raise ValueError('Cactus development ID order differs')
    return {'dev_auc': round(float(roc_auc_score(gold.has_cactus, dev.has_cactus)), 8)}
