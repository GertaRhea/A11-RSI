"""Stage checkpoints: resume without silently repeating a model request."""
import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def checkpoint(output, state, next_stage):
    code = Path(state['latest'].get('directory', output)) / 'solve.py'
    save(output / 'checkpoint.json', {'next_stage': next_stage, 'state': state,
         'solve_sha256': hashlib.sha256(code.read_bytes()).hexdigest() if code.is_file() else None})


def restore(args, agent, fingerprint):
    output = args.output
    config = read(output / 'config.json')
    for key in ['mode', 'max_calls', 'task_config', 'trial', 'prompt', 'model_config',
                'context', 'max_output_tokens', 'think', 'temperature', 'seed',
                'run_timeout', 'model_timeout', 'tree_min_drafts', 'tree_max_debug_depth', 'python',
                'memory_bank', 'memory_top_k', 'memory_max_chars',
                'memory_exclude_competitions', 'candidate_threads', 'candidate_timeout_seconds']:
        value = getattr(args, key)
        if isinstance(value, Path): value = str(value)
        if config.get(key) != value:
            raise ValueError(f'Resume condition changed: {key}')
    if config['source_sha256'] != fingerprint(agent.protected_files):
        raise ValueError('Protected task inputs, labels, prompt, evaluator or model profile changed')
    if bool(config['memory'].get('enabled')) != bool(args.memory):
        raise ValueError('Memory switch changed during resume')
    saved_memory = read(output / 'memory_context.json')
    if saved_memory != {**agent.memory.report, 'injected_text': agent.memory.text}:
        raise ValueError('Frozen memory retrieval or injected text changed during resume')
    item = read(output / 'checkpoint.json')
    state, phase = item['state'], item['next_stage']
    latest_code = Path(state['latest'].get('directory', output)) / 'solve.py'
    if item.get('solve_sha256') and (not latest_code.is_file() or hashlib.sha256(latest_code.read_bytes()).hexdigest() != item['solve_sha256']):
        raise ValueError('Saved candidate code changed')
    session = output / 'resume_history' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    session.mkdir(parents=True)
    for name in ['config.json', 'summary.json', 'checkpoint.json', 'langsmith.json', 'runner_error.json', 'progress.json']:
        if (output / name).is_file(): shutil.copy2(output / name, session / name)
    agent.started -= read(output / 'summary.json').get('total_seconds', 0)
    # evaluate() may have committed the result just before the stage checkpoint.
    summary = read(output / 'summary.json')
    if len(summary['history']) > len(state['history']):
        state = {'calls': summary['model_calls'], 'history': summary['history'],
                 'best': summary['best'], 'latest': summary['history'][-1]}
        phase = 'generate'
    if phase == 'generate' and state['calls'] < args.max_calls:
        pending = output / f"attempt-{state['calls'] + 1:03d}"
        if pending.exists():
            transport = pending / 'model_requests.json'
            if not transport.exists():
                # No request was started. Preserve the abandoned pre-request folder.
                pending.rename(session / pending.name)
            else:
                # A response could have been lost during interruption. Charge the
                # attempt conservatively and never issue that same request again.
                candidate = {'attempt': state['calls'] + 1, 'directory': str(pending),
                    'parent_attempt': None,
                    'status': 'generation_failed', agent.task.metric_key: None,
                    'failure_type': 'interrupted_generation', 'request_outcome_uncertain': True,
                    'error': 'Interrupted before generation checkpoint; request budget consumed, no automatic retry.',
                    'model_seconds': read(transport).get('elapsed_seconds')}
                if (pending / 'selection.json').exists():
                    selection = read(pending / 'selection.json')
                    parent = next((n for n in state['history'] if n['attempt'] == selection['parent_attempt']), None)
                    candidate.update(selection=selection, action=selection['action'],
                        parent_attempt=selection['parent_attempt'], depth=parent.get('depth', 0) + 1 if parent else 0,
                        debug_depth=parent.get('debug_depth', 0) + 1 if parent and selection['action'] == 'repair' else 0)
                state = {**state, 'calls': candidate['attempt'], 'latest': candidate}
                phase = 'evaluate'
    if phase == 'execute':
        attempt = Path(state['latest']['directory'])
        # Re-execution of an interrupted training stage uses the same frozen code
        # and consumes zero model requests. Keep its earlier partial outputs.
        for name in ['data', 'predictions', 'work', 'run.log', 'execution.json']:
            if (attempt / name).exists():
                (attempt / name).rename(session / (attempt.name + '-' + name))
        save(session / 'execution_replay.json', {'validation_only': False, 'new_model_requests': 0,
             'reason': 'Resume interrupted execution of unchanged saved candidate; partial outputs preserved.'})
    checkpoint(output, state, phase)
    return state, phase
