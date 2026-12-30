import re
from pathlib import Path

from .storage import digest, file_at, finite_score, read, sha
from .tasks import TASKS, public_hashes, read_csv, by_id

RELEASE = Path(__file__).resolve().parents[1]
P0 = {'feedback': 'best_then_latest', 'guidance': 'standard', 'on_timeouts': 'continue'}
SAFE = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,119}')


def name(value, field):
    if not isinstance(value, str) or not SAFE.fullmatch(value) or value.endswith('.'):
        raise ValueError(f'Invalid {field}: {value!r}')
    return value


def code_identity():
    paths = sorted((RELEASE / 'a11v08').glob('*.py'))
    paths.extend(RELEASE / rel for rel in ('campaign.py', 'common/cross_memory.py',
                 'common/process_control.py', 'common/io_utils.py', 'common/agent_checkpoint.py'))
    return digest({p.relative_to(RELEASE).as_posix(): sha(p) for p in paths})


def validate_policy(policy):
    allowed = {'feedback': {'best_then_latest', 'compact'}, 'guidance': {'standard', 'cheap_first'},
               'on_timeouts': {'continue', 'simplify'}}
    if (not isinstance(policy, dict) or policy.keys() != allowed.keys()
            or any(not isinstance(policy[k], str) or policy[k] not in v for k, v in allowed.items())):
        raise ValueError('Policy must use the fixed search-rule options')
    return policy


def load_manifest(path):
    path = Path(path).absolute()
    config = read(path)
    if config['schema_version'] != 8 or type(config['validation_only']) is not bool:
        raise ValueError('Expected v08 manifest and a boolean validation_only')
    campaign = name(config['campaign'], 'campaign')
    model = (path.parent / config['model_profile']).resolve()
    if read(model) != read(RELEASE / 'profile_official.json'):
        raise ValueError('Use the frozen v08 official model profile')
    root = (path.parent / config['output_root']).resolve()
    protected_roots = {'03_records', '05_releases', '90_legacy'}
    if root == path.parent or protected_roots.intersection(p.lower() for p in root.parts):
        raise ValueError('Use an independent work output root, outside frozen archives')
    if not isinstance(config['groups'], list) or not config['groups']:
        raise ValueError('Manifest must contain groups')
    jobs, seen, sequences, cells, controls, banks, live_controls = [], set(), set(), set(), {}, {}, {}
    for raw in config['groups']:
        job = dict(raw)
        run_id = name(job['run_id'], 'run_id')
        if run_id.lower() in seen:
            raise ValueError(f'Duplicate run_id/output: {run_id}')
        if job['task'] not in TASKS:
            raise ValueError(f"Unknown task: {job['task']}")
        seen.add(run_id.lower())
        name(job['machine'], 'machine')
        if any(type(job[k]) is not int or job[k] < 1 for k in ('repeat', 'order', 'max_calls')):
            raise ValueError(f'Missing or invalid repeat/order/request budget: {run_id}')
        if any(not finite_score(job[k]) or job[k] <= 0 for k in ('seconds', 'candidate_timeout')):
            raise ValueError(f'Invalid time budget: {run_id}')
        if type(job['threads']) is not int or job['threads'] < 1:
            raise ValueError(f'Invalid candidate threads: {run_id}')
        sequence = (job['machine'].lower(), job['order'])
        if sequence in sequences:
            raise ValueError(f'Duplicate machine order: {sequence}')
        sequences.add(sequence)
        if job['arm'] not in ('M0', 'M2', 'MK') or not isinstance(job['requires'], list):
            raise ValueError(f'Invalid arm or dependencies: {run_id}')
        if any(dep not in {item['run_id'] for item in jobs} for dep in job['requires']):
            raise ValueError(f'Dependencies must reference preceding groups: {run_id}')
        job['policy'] = validate_policy(job['policy'])
        data = (path.parent / job['data']).resolve()
        if root.is_relative_to(data) or data.is_relative_to(root):
            raise ValueError(f'Data and output roots overlap: {run_id}')
        task = TASKS[job['task']]
        public = data / 'public'
        hashes = public_hashes(public, task)
        labels = file_at(data / 'evaluator', 'dev_labels.csv')
        dev_columns, dev = read_csv(file_at(public, 'dev.csv'))
        _, y = read_csv(labels)
        if set(dev_columns) & set(task.targets) or by_id(dev, task.id_column).keys() != by_id(y, task.id_column).keys():
            raise ValueError(f'Dev labels must be separate with matching IDs: {run_id}')
        if set(read_csv(file_at(public, 'test.csv'))[0]) & set(task.targets):
            raise ValueError(f'Test features contain targets: {run_id}')
        hashes['dev_labels'] = sha(labels)
        split = data / 'folds.csv'
        if split.is_file():
            hashes['folds'] = sha(file_at(data, 'folds.csv'))
        if task.kind == 'live' and 'folds' not in hashes:
            raise ValueError('Live input requires frozen folds')
        if task.kind == 'live':
            from .live import validate_folds
            validate_folds(public, split)
        if 'data_sha256' in job and job['data_sha256'] != hashes:
            raise ValueError(f'Data hash mismatch: {run_id}')
        job['data_sha256'] = hashes
        job['policy_sha256'] = digest(job['policy'])
        if raw.get('policy_sha256', job['policy_sha256']) != job['policy_sha256']:
            raise ValueError(f'Policy hash mismatch: {run_id}')
        job['bank_sha256'] = None
        if job['arm'] != 'M0':
            bank = (path.parent / job['bank']).resolve()
            job['bank_sha256'] = sha(bank)
            if raw.get('bank_sha256', job['bank_sha256']) != job['bank_sha256']:
                raise ValueError(f'Memory bank hash mismatch: {run_id}')
            job['bank'] = str(bank)
            expected_bank = banks.setdefault(job['arm'], job['bank_sha256'])
            if expected_bank != job['bank_sha256']:
                raise ValueError('Memory arm must use one frozen bank across the batch')
            if not config['validation_only'] and job['arm'] == 'M2' and job['bank_sha256'] != sha(
                    RELEASE / 'memory/distilled_v1/bank.json'):
                raise ValueError('M2 must use the original v07 distilled bank')
        elif 'bank' in job:
            raise ValueError(f'M0 must have no memory bank: {run_id}')
        job['data'] = str(data)
        pair = (job['task'], job['repeat'], job['policy_sha256'])
        cell = (*pair, job['arm'])
        if cell in cells:
            raise ValueError(f'Duplicate task, repeat, policy and arm: {run_id}')
        cells.add(cell)
        condition = tuple(job[key] for key in ('data_sha256', 'machine', 'seconds', 'max_calls',
                                                'candidate_timeout', 'threads'))
        if controls.setdefault(pair, condition) != condition:
            raise ValueError(f'Comparison changed a paired condition: {run_id}')
        if task.kind == 'lite' and job['policy'] != P0:
            raise ValueError('Lite memory experiments require P0')
        if task.kind == 'live' and job['arm'] != 'M0':
            raise ValueError('Live policy comparison requires M0')
        if task.kind == 'live':
            condition = tuple(job[key] for key in ('data_sha256', 'seconds', 'max_calls',
                                                   'candidate_timeout', 'threads'))
            if live_controls.setdefault(job['repeat'], condition) != condition:
                raise ValueError('Live policy arms require identical folds and budgets')
        jobs.append(job)
    code = code_identity()
    model_sha = sha(model)
    if config.get('model_sha256', model_sha) != model_sha or config.get('code_sha256', code) != code:
        raise ValueError('Frozen model or code hash mismatch')
    return {'campaign': campaign, 'validation_only': config['validation_only'],
            'model_profile': str(model), 'model_sha256': model_sha, 'output_root': str(root),
            'code_sha256': code, 'groups': jobs}
