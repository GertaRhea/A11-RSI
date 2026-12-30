"""Audit immutable development traces and build a versioned evidence-backed bank."""
import argparse
import shutil
from pathlib import Path

from .manifest import RELEASE
from .storage import digest, file_at, finite_score, read, save, sha
from .tasks import INSULTS, NOMAD

CACTUS = 'aerial-cactus-identification'
SPOOKY = 'spooky-author-identification'
LEAF = 'leaf-classification'
DEFAULT_PATHS = (
    '03_RECORDS/runs/api_agent/20261204/A11_20261204_first_v01_PC01_spooky_r01_greedy',
    '03_RECORDS/runs/api_agent/20261204/A11_20261204_leaf_shared_v02_PC02_leaf_r01_greedy',
    '03_RECORDS/runs/api_agent/20261204/A11_20261204_first_v01_PC03_insults_r01_greedy',
    '03_RECORDS/runs/nomad/20261211/A11_20261208_nomad_limits_v02_PC04_nomad_r02_greedy',
    '03_RECORDS/runs/api_agent/20261207/A11_20261204_first_v01_PC05_cactus_r01_greedy',
)


def audit(root, relative_groups):
    evidence, missing, seen = {}, [], {}
    for relative in relative_groups:
        name = Path(relative).name
        try:
            source = file_at(root, f'{relative}/raw/agent/summary.json')
            summary = read(source)
        except (OSError, ValueError):
            missing.append({'run_id': name, 'reason': 'missing_or_invalid_summary'})
            continue
        checksum = sha(source)
        if name in seen:
            if seen[name] != checksum:
                raise ValueError(f'Conflicting preserved summaries: {name}')
            continue
        seen[name] = checksum
        task, metric = summary['task_id'], summary['metric_key']
        if summary['mode'] != 'greedy' or summary.get('memory', {}).get('enabled') is not False:
            missing.append({'run_id': name, 'reason': 'requires_greedy_memory_off'})
            continue
        if task not in {SPOOKY, LEAF, INSULTS, NOMAD, CACTUS}:
            raise ValueError(f'Unknown memory source: {task}')
        attempts = []
        for row in summary['history']:
            attempt = row['attempt']
            result = source.parent / f'attempt-{attempt:03d}' / 'result.json'
            finish_reason = row.get('done_reason')
            status = row.get('status')
            record = {'attempt': attempt, 'status': status, 'finish_reason': finish_reason,
                      'dev_score': row.get(metric) if finite_score(row.get(metric)) else None,
                      'execution_seconds': row.get('execution_seconds'),
                      'result_relative': None, 'result_sha256': None}
            if result.is_file():
                verified = read(file_at(root, result.relative_to(root).as_posix()))
                if verified.get('status') == status and verified.get('attempt') == attempt:
                    record.update(result_relative=result.relative_to(root).as_posix(), result_sha256=sha(result))
            attempts.append(record)
        evidence.setdefault(task, []).append({'run_id': name, 'relative': source.relative_to(root).as_posix(),
            'sha256': checksum, 'metric': metric, 'attempts': attempts})
    return {'sources': evidence, 'missing': missing}


# Each rule records an observed failure and a bounded response. The action and
# counterexamples are engineering guidance, never reported as measured gains.
RULES = {
    INSULTS: ('generation_failed', 'length', 'review_incomplete_generation',
              'A text classification generation ended at the output limit before usable code. '
              'Preserve the failed attempt and ask for a shorter, complete candidate in the next search step.',
              ['generation stops at its output ceiling', 'no usable candidate code'],
              ['text', 'classification', 'budget'], 'A shorter draft may omit useful validation.',
              'A successful complete response at the limit can still be evaluated under its protocol.'),
    NOMAD: ('execution_timeout', None, 'candidate_wall_budget',
            'A numeric regression candidate timed out. Reserve time for prediction and CSV writing before adding training stages.',
            ['candidate wall deadline', 'runtime-limited training'],
            ['tabular', 'regression', 'budget'], 'Early stopping can reduce validation score.',
            'When model fitting is already fast, measure output cost before reducing training.'),
    CACTUS: ('grading_failed', None, 'verify_image_prediction_outputs',
             'An image classification attempt failed during grading. Verify both output files, IDs, and expected columns before ending a candidate.',
             ['image classification', 'CSV prediction contract'],
             ['image', 'classification', 'probability_output'], 'Format checks do not improve model accuracy.',
             'A valid output can still score poorly; use separate development validation.'),
}


def build(exp_results, original, destination, excluded=()):
    current = read(original)
    destination.mkdir(parents=True, exist_ok=False)
    entries = list(current['entries'])
    seen_statements = {' '.join(item['statement'].lower().split()) for item in entries}
    for entry in entries:
        original_evidence = file_at(original.parent, entry['evidence']['file'])
        if sha(original_evidence) != entry['evidence']['sha256']:
            raise ValueError('Original M2 evidence hash mismatch')
        evidence_file = destination / entry['evidence']['file']
        evidence_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original_evidence, evidence_file)
    for task, (status, finish, family, statement, conditions, tags, risk, counterexample) in RULES.items():
        examples = [(r, a) for r in exp_results['sources'].get(task, []) for a in r['attempts']
                    if a['status'] == status and (finish is None or a['finish_reason'] == finish)
                    and a['result_sha256']]
        marker = ' '.join(statement.lower().split())
        if not examples or marker in seen_statements:
            continue
        seen_statements.add(marker)
        run, attempt = examples[0]
        payload = {'competition': task, 'run_id': run['run_id'], 'summary_relative': run['relative'],
                   'summary_sha256': run['sha256'], **attempt, 'observation_only': True}
        entry_id = 'v08-' + digest([task, family])[:16]
        relative = f'evidence/{entry_id}.json'
        save(destination / relative, payload)
        entries.append({'id': entry_id, 'source_competitions': [task], 'kind': 'engineering_observation',
                        'statement': statement, 'conditions': conditions, 'tags': tags,
                        'risk': risk, 'counterexample': counterexample, 'evidence_status': 'observed',
                        'distiller': 'deterministic-reviewed-rules-v08', 'model': None,
                        'retrieval_constraints': {'family': family, 'modalities': tags[:1]},
                        'evidence': {'file': relative, 'sha256': sha(destination / relative)}})
    sources = sorted({source for item in entries for source in item['source_competitions']})
    if set(sources) & set(excluded):
        raise ValueError('Bank source pollution: excluded competitions contribute entries')
    counts = {task: sum(task in entry['source_competitions'] for entry in entries) for task in sources}
    bank = {'schema_version': 1, 'version': f'v08-M{len(sources)}', 'entries': entries}
    save(destination / 'bank.json', bank)
    index = {'bank_sha256': sha(destination / 'bank.json'), 'entries': len(entries), 'K': len(sources),
             'source_counts': counts, 'excluded_competitions': sorted(excluded),
             'base_bank_sha256': sha(original), 'distillation_model_requests': 0,
             'missing': [task for task in RULES if task not in sources]}
    save(destination / 'memory_manifest.json', index)
    return index


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--exclude', nargs='*', default=[])
    args = parser.parse_args()
    result = audit(args.archive.resolve(), DEFAULT_PATHS)
    index = build(result, RELEASE / 'memory/distilled_v1/bank.json', args.output, args.exclude)
    save(args.output / 'source_audit.json', result)
    print(index)
