"""Frozen, evidence-backed cross-competition memory with deterministic retrieval."""
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@dataclass
class MemoryContext:
    report: dict
    text: str
    protected_files: list

    @classmethod
    def disabled(cls):
        return cls({'enabled': False, 'selected_ids': [], 'added_characters': 0,
                    'added_utf8_bytes': 0}, '', [])


def retrieve(bank_path, task, top_k=3, max_chars=3000, excluded_competitions=()):
    bank_path = Path(bank_path).resolve()
    bank = json.loads(bank_path.read_text(encoding='utf-8'))
    if bank.get('schema_version') != 1 or not bank.get('version'):
        raise ValueError('Memory bank must have schema_version=1 and a version')
    if top_k < 1 or max_chars < 0:
        raise ValueError('Memory top_k must be positive; max_chars must be nonnegative')
    target = task.settings['id']
    excluded = set(excluded_competitions) | {target}
    target_tags = set(task.settings.get('memory_tags', []))
    target_types = target_tags & {'classification', 'regression'}
    target_modalities = target_tags & {'text', 'tabular', 'image'}
    weights = {'text': 4, 'tabular': 4, 'probability_output': 3, 'budget': 2,
               'many_classes': 2, 'array_mapping': 3}
    candidates, skipped, ids = [], [], set()
    for entry in bank.get('entries', []):
        entry_id = entry['id']
        if entry_id in ids:
            raise ValueError('Duplicate memory id: '+entry_id)
        ids.add(entry_id)
        sources = entry.get('source_competitions')
        if not isinstance(sources, list) or not sources or not all(isinstance(x, str) and x for x in sources):
            raise ValueError('Memory entry must declare all source competitions')
        if excluded.intersection(sources):
            skipped.append({'id': entry_id, 'reason': 'excluded_source_competition'})
            continue
        if entry.get('evidence_status') != 'observed':
            skipped.append({'id': entry_id, 'reason': 'not_observed'})
            continue
        tags = set(entry['tags'])
        constraints = entry.get('retrieval_constraints', {})
        required_types = set(constraints.get('task_types', []))
        required_modalities = set(constraints.get('modalities', []))
        if required_types and not required_types.intersection(target_types):
            skipped.append({'id': entry_id, 'reason': 'incompatible_task_type'})
            continue
        if required_modalities and not required_modalities.intersection(target_modalities):
            skipped.append({'id': entry_id, 'reason': 'incompatible_data_modality'})
            continue
        if entry['kind'] == 'model_observation' and (
            ('text' in tags and 'tabular' in target_tags) or
            ('tabular' in tags and 'text' in target_tags)
        ):
            skipped.append({'id': entry_id, 'reason': 'incompatible_data_modality'})
            continue
        score = sum(weights.get(tag, 1) for tag in tags & target_tags)
        if constraints.get('generic_engineering'):
            score = max(1, score)
        if not score:
            skipped.append({'id': entry_id, 'reason': 'no_matching_tags'})
            continue
        evidence = entry['evidence']
        evidence_path = (bank_path.parent/evidence['file']).resolve()
        if not evidence_path.is_relative_to(bank_path.parent):
            raise ValueError('Memory evidence path must stay inside the bank directory')
        if sha(evidence_path) != evidence['sha256']:
            raise ValueError('Memory evidence checksum mismatch: '+entry_id)
        candidates.append((score, entry_id, entry, evidence_path))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    prefix = ('\n\n<cross_competition_memory>\n以下是其他比赛中已观察到的经验，'
              '仅供参考；适用条件可能不同。本题的输入输出协议和数据使用规则优先。\n')
    suffix = '\n</cross_competition_memory>\n'
    selected, rendered, protected = [], [], [bank_path]
    selected_families = set()
    for score, entry_id, entry, evidence_path in candidates:
        if len(selected) >= top_k:
            break
        family = entry.get('retrieval_constraints', {}).get('family')
        if family and family in selected_families:
            skipped.append({'id': entry_id, 'reason': 'duplicate_experience_family'})
            continue
        public = {key: entry[key] for key in ['id', 'source_competitions', 'kind', 'statement', 'conditions']}
        block = json.dumps(public, ensure_ascii=False, sort_keys=True)
        proposed = prefix+'\n'.join([*rendered, block])+suffix
        if len(proposed) > max_chars:
            skipped.append({'id': entry_id, 'reason': 'character_budget'})
            continue
        rendered.append(block)
        if family:
            selected_families.add(family)
        selected.append({**public, 'retrieval_score': score, 'evidence': entry['evidence']})
        protected.append(evidence_path)
    text = prefix+'\n'.join(rendered)+suffix if rendered else ''
    return MemoryContext({
        'enabled': True, 'bank_version': bank['version'], 'bank_sha256': sha(bank_path),
        'bank_path': str(bank_path), 'target_competition': target,
        'excluded_competitions': sorted(excluded), 'retrieval': 'weighted-tags-task-scope-v2',
        'top_k': top_k, 'max_chars': max_chars, 'selected_ids': [e['id'] for e in selected],
        'selected': selected, 'skipped': skipped, 'added_characters': len(text),
        'added_utf8_bytes': len(text.encode('utf-8')),
        'token_accounting': 'Actual total input tokens are recorded by Ollama prompt_eval_count; no token estimate is used.',
    }, text, protected)
