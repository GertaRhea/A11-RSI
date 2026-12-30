"""Two-round, recoverable policy selection using development evidence only."""
import argparse
import json
import os
from pathlib import Path

from .group import PREDICTIONS
from .manifest import P0, RELEASE, validate_policy
from .storage import digest, file_at, finite_score, lock, read, save, sha, utc
from .tasks import INSULTS, NOMAD, TASKS
from .transport import ModelError, official, redact

DEV_TASKS = (INSULTS, NOMAD)
TOLERANCE = 1e-8
STATUSES = {'valid', 'generation_failed', 'truncated', 'unknown_request', 'execution_timeout',
            'execution_failed', 'format_failed', 'deadline_unfinished', 'unauthorized',
            'forbidden', 'rate_limited', 'http_error'}


def project_trace(group, policy, validation_only):
    manifest = read(group / 'manifest.json')
    result = read(group / 'group_result.json')
    checkpoint = read(group / 'checkpoint.json')
    frozen = read(group / 'frozen.json')
    task = manifest['task']
    signature = digest(policy)
    if (task not in DEV_TASKS or manifest['arm'] != 'M0' or manifest['validation_only'] != validation_only
            or signature != digest(manifest['policy']) or result['policy_sha256'] != signature
            or checkpoint['phase'] != 'done' or len({item['protocol_sha256'] for item in
                    (manifest, result, checkpoint, frozen)}) != 1):
        raise ValueError('RSI evidence must be a completed M0 development group using the requested policy')
    if not validation_only and (manifest['seconds'], manifest['max_calls']) != (5400, 12):
        raise ValueError('RSI development requires 90 minutes and 12 requests')
    if frozen['valid']:
        for name in PREDICTIONS:
            if sha(file_at(group / 'final', name)) != frozen['prediction_sha256'][name]:
                raise ValueError('RSI development prediction changed')
    if (frozen['prediction_sha256'] != result['prediction_sha256']
            or frozen['valid'] != result['valid'] or result['dev_score'] != (
                frozen['attempt']['score'] if frozen['valid'] else None)):
        raise ValueError('RSI evidence disagrees with the freeze')
    job = manifest['run_id']
    attempts = []
    best = None
    for row in checkpoint['history']:
        status = row['status'] if row['status'] in STATUSES else 'execution_failed'
        score = row['score'] if status == 'valid' and finite_score(row['score']) else None
        wall = row.get('execution_seconds')
        if score is not None and (best is None or (score < best if TASKS[task].lower else score > best)):
            best = score
        attempts.append({'ref': f'{job}/attempt-{row["attempt"]:03d}', 'status': status,
                         'execution_seconds': wall if finite_score(wall) else None, 'best_dev': best})
    if best != result['dev_score']:
        raise ValueError('Development history and result disagree')
    requests = result['requests_reserved']
    dev_trace = {'run_id': job, 'valid': result['valid'], 'dev_score': best, 'attempts': attempts,
                 'valid_fraction': result['valid_candidates'] / requests if requests else None,
                 'execution_budget_fraction': sum(row['execution_seconds'] or 0 for row in attempts) / manifest['seconds']}
    controls = {field: manifest[field] for field in ('task', 'machine', 'repeat', 'data_sha256',
                'model_sha256', 'code_sha256', 'max_calls', 'threads', 'seconds', 'candidate_timeout')}
    return task, {'trace': dev_trace, 'controls': controls, 'result_sha256': sha(group / 'group_result.json')}


def development(groups, policy, validation_only):
    items = [project_trace(group, policy, validation_only) for group in groups]
    if tuple(sorted(task for task, _ in items)) != tuple(sorted(DEV_TASKS)):
        raise ValueError('Require one completed Insults group and one completed Nomad group')
    return dict(items)


def start(root, groups, validation_only):
    with lock(root / '.lock'):
        path = root / 'rsi.json'
        if path.exists():
            raise ValueError('RSI campaign already initialized')
        traces = development(groups, P0, validation_only)
        if any(not row['trace']['valid'] for row in traces.values()):
            raise ValueError('Both P0 baselines must be valid before proposing changes')
        baseline = {'version': 'P0', 'policy': P0, 'policy_sha256': digest(P0), 'evidence': traces}
        save(path, {'baseline': baseline, 'parent': baseline, 'rounds': [], 'proposal': None,
                    'tolerance': TOLERANCE, 'validation_only': validation_only})


def proposal_input(state):
    current = state['parent']
    previous = state['rounds'][-1] if state['rounds'] else None
    return {'policy': current['policy'], 'parent_sha256': current['policy_sha256'],
            'development': {key: row['trace'] for key, row in current['evidence'].items()},
            'previous_decision': previous['decision'] if previous else None,
            'previous_reason': previous['reason'] if previous else None}


def validate_proposal(state, proposal):
    expected = {'hypothesis', 'evidence', 'change', 'expected_benefit', 'risk', 'rollback_sha256'}
    if not isinstance(proposal, dict) or proposal.keys() != expected:
        raise ValueError('Proposal must contain exactly the prescribed structural fields')
    for key in ('hypothesis', 'expected_benefit', 'risk'):
        value = proposal[key]
        if not isinstance(value, str) or not 1 <= len(value) <= 500:
            raise ValueError(f'Invalid proposal {key}')
    parent = state['parent']
    if proposal['rollback_sha256'] != parent['policy_sha256']:
        raise ValueError('Rollback target must be the retained parent hash')
    refs = {attempt['ref'] for row in parent['evidence'].values() for attempt in row['trace']['attempts']}
    evidence = proposal['evidence']
    if not isinstance(evidence, list) or not evidence or any(not isinstance(ref, str) or ref not in refs for ref in evidence):
        raise ValueError('Evidence must reference allowlisted development attempts')
    change = proposal['change']
    if not isinstance(change, dict) or len(change) != 1:
        raise ValueError('Exactly one policy option may change per round')
    candidate = validate_policy({**parent['policy'], **change})
    if candidate == parent['policy']:
        raise ValueError('Candidate duplicates the parent policy')
    return candidate


def persist_decision(path, state, decision, reason, evidence=None, gains=None):
    proposal = state['proposal']
    parent = state['parent']
    version = f'C{len(state["rounds"]) + 1}'
    if decision == 'accepted':
        state['parent'] = {'version': version, 'policy': proposal['policy'],
                           'policy_sha256': proposal['policy_sha256'], 'evidence': evidence}
    state['rounds'].append({'version': version, 'parent_sha256': parent['policy_sha256'],
                            'retained_version': state['parent']['version'],
                            'retained_sha256': state['parent']['policy_sha256'],
                            'proposal': proposal, 'comparison': evidence, 'gains': gains,
                            'decision': decision, 'reason': reason, 'utc': utc()})
    state['proposal'] = None
    if len(state['rounds']) == 2:
        state['Pstar'] = {k: state['parent'][k] for k in ('version', 'policy', 'policy_sha256')}
        state['external_comparison'] = 'two_arms' if state['Pstar']['policy_sha256'] != digest(P0) else 'P0_only'
    save(path, state)


def propose(root, supplied=None, *, online=False, transport=official):
    with lock(root / '.lock'):
        path = root / 'rsi.json'
        state = read(path)
        index = len(state['rounds']) + 1
        if index > 2 or state['proposal']:
            raise ValueError('No pending proposal slot; finish the candidate validation first')
        if online == state['validation_only']:
            raise ValueError('Use a local proposal in validation mode, or explicit --online in formal mode')
        payload = proposal_input(state)
        round_dir = root / f'round-{index}'
        request_file = round_dir / 'proposal_request.json'
        response_file = round_dir / 'proposal_response.json'
        profile = read(RELEASE / 'profile_official.json')
        if online and not request_file.exists() and not os.environ.get(profile['api_key_env']):
            raise ValueError('Missing model API environment variable')
        if not request_file.exists():
            save(request_file, {'request_id': digest([index, payload]), 'utc': utc(),
                                'validation_only': state['validation_only'], 'input': payload,
                                'parent_sha256': state['parent']['policy_sha256']})
            if online:
                prompt = ('Return one JSON object. Required keys hypothesis,evidence,change,expected_benefit,risk,'
                          'rollback_sha256. Use a single predefined option change: feedback=best_then_latest|compact, '
                          'guidance=standard|cheap_first, or on_timeouts=continue|simplify. Evidence must be attempt refs. '
                          'Never request access to private inputs or modify budgets or scoring.\n' + json.dumps(payload))
                try:
                    response = transport(profile, prompt, profile['generation']['model_timeout'], index)
                    response = redact(response, os.environ.get(profile['api_key_env']))
                except ModelError as error:
                    response = {'error': error.category}
            else:
                response = {'local_proposal': supplied}
            save(response_file, response)
        state['proposal'] = {'request_sha256': sha(request_file), 'response_sha256': None}
        if not response_file.exists():
            persist_decision(path, state, 'technical_incomplete', 'proposal_request_outcome_unknown')
            return read(path)
        response = read(response_file)
        state['proposal']['response_sha256'] = sha(response_file)
        if 'error' in response:
            persist_decision(path, state, 'technical_incomplete', response['error'])
            return read(path)
        try:
            entry = response['local_proposal'] if not online else json.loads(response['content'])
            policy = validate_proposal(state, entry)
        except (ValueError, KeyError) as error:
            persist_decision(path, state, 'validation_rejected', str(error))
        else:
            state['proposal'].update(policy=policy, policy_sha256=digest(policy), proposal=entry)
            save(path, state)
        return state


def decide(root, groups):
    with lock(root / '.lock'):
        path = root / 'rsi.json'
        state = read(path)
        proposal = state['proposal']
        if not proposal:
            raise ValueError('No validated proposal is awaiting development results')
        candidate = development(groups, proposal['policy'], state['validation_only'])
        parent = state['parent']['evidence']
        if any(candidate[task]['controls'] != parent[task]['controls'] for task in DEV_TASKS):
            raise ValueError('Candidate changed budget, split, model, machine or another frozen condition')
        if not all(candidate[task]['trace']['valid'] for task in DEV_TASKS):
            persist_decision(path, state, 'rolled_back', 'invalid_candidate_group', candidate)
        else:
            gains = {task: (candidate[task]['trace']['dev_score'] - parent[task]['trace']['dev_score'])
                     * (-1 if TASKS[task].lower else 1) for task in DEV_TASKS}
            tol = state['tolerance']
            accepted = min(gains.values()) >= -tol and max(gains.values()) > tol
            persist_decision(path, state, 'accepted' if accepted else 'rolled_back',
                             'paired_improvement' if accepted else 'no_qualifying_improvement', candidate, gains)
        return read(path)


def task_manifest(root, baseline_path, target, output):
    state = read(root / 'rsi.json')
    if not state['proposal']:
        raise ValueError('No validated proposal to schedule')
    if target.exists():
        raise ValueError('Candidate manifest already exists')
    baseline = read(baseline_path)
    if baseline['validation_only'] != state['validation_only']:
        raise ValueError('Candidate validation mode differs')
    n = len(state['rounds']) + 1
    jobs = []
    for group in baseline['groups']:
        job = {**group, 'run_id': f'{group["run_id"]}-C{n}', 'requires': [],
               'policy': state['proposal']['policy'], 'policy_sha256': state['proposal']['policy_sha256'],
               'data': str((baseline_path.parent / group['data']).resolve())}
        jobs.append(job)
    save(target, {**baseline, 'output_root': str(output.absolute()), 'groups': jobs,
                  'model_profile': str((baseline_path.parent / baseline['model_profile']).resolve())})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('action', choices=('init', 'propose', 'schedule', 'decide', 'status'))
    parser.add_argument('paths', type=Path, nargs='*')
    parser.add_argument('--online', action='store_true')
    parser.add_argument('--formal', action='store_true')
    args = parser.parse_args()
    counts = {'init': 2, 'propose': 0 if args.online else 1, 'schedule': 3, 'decide': 2, 'status': 0}
    if len(args.paths) != counts[args.action]:
        parser.error(f'{args.action} expects {counts[args.action]} path arguments')
    if args.action == 'init':
        start(args.root, args.paths, not args.formal)
    elif args.action == 'propose':
        propose(args.root, read(args.paths[0]) if args.paths else None, online=args.online)
    elif args.action == 'schedule':
        task_manifest(args.root, *args.paths)
    elif args.action == 'decide':
        decide(args.root, args.paths)
    state = read(args.root / 'rsi.json')
    print(json.dumps({'rounds': len(state['rounds']), 'retained': state['parent']['version'],
                      'pending_candidate': bool(state['proposal']), 'Pstar': state.get('Pstar')}, indent=2))


if __name__ == '__main__':
    main()
