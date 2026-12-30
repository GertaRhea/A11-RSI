"""Default is a read-only v08 campaign preflight."""
import argparse
import json
import os
import sys
from pathlib import Path

from a11v08 import demo, sandbox
from a11v08.group import execute_group, memory_for
from a11v08.manifest import load_manifest
from a11v08.storage import digest, lock, read, save
from a11v08.tasks import TASKS
from a11v08.transport import official


def state_of(root, run_id, protocol_sha):
    group = root / run_id
    if (group / 'group_result.json').is_file():
        result = read(group / 'group_result.json')
        if result['protocol_sha256'] != protocol_sha:
            raise ValueError(f'Existing output protocol differs: {run_id}')
        return 'completed'
    if (group / 'checkpoint.json').is_file():
        if read(group / 'checkpoint.json')['protocol_sha256'] != protocol_sha:
            raise ValueError(f'Existing checkpoint protocol differs: {run_id}')
        return 'interrupted'
    if group.exists() and any(group.iterdir()):
        receipt = group / 'manifest.json'
        if receipt.is_file() and read(receipt).get('protocol_sha256') == protocol_sha:
            return 'initializing'
        raise ValueError(f'Existing output conflicts with {run_id}')
    return 'planned'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('action', nargs='?', default='check',
                        choices=('check', 'status', 'run', 'resume', 'demo', 'freeze', 'summarize'))
    parser.add_argument('--run-id')
    parser.add_argument('--machine')
    parser.add_argument('--online', action='store_true')
    parser.add_argument('--out', type=Path)
    for name in ('grading', 'billing', 'policies', 'inboxes'):
        parser.add_argument('--' + name, action='append', type=Path, default=[])
    args = parser.parse_args(argv)
    if args.action == 'demo':
        print(demo.make_demo(args.manifest))
        return
    protocol = load_manifest(args.manifest)
    root = Path(protocol['output_root'])
    fingerprint = digest(protocol)
    jobs = protocol['groups']
    states = {}
    for job in jobs:
        memory_for(job, TASKS[job['task']])
        states[job['run_id']] = state_of(root, job['run_id'], fingerprint)
    if args.action in ('check', 'status'):
        print(json.dumps({'protocol_sha256': fingerprint, 'groups': states}, indent=2))
        return
    if args.action == 'freeze':
        if not args.out or args.out.exists():
            parser.error('freeze requires a new --out path')
        save(args.out, {**protocol, 'schema_version': 8})
        return
    if args.action == 'summarize':
        from a11v08.reporting import summarize
        if not args.out:
            parser.error('summarize requires --out')
        summarize(protocol, states, args.out, grading=args.grading, billing=args.billing,
                  policies=args.policies, inboxes=args.inboxes)
        return
    selected = [job for job in jobs if job['run_id'] == args.run_id and job['machine'] == args.machine]
    if len(selected) != 1:
        parser.error('run/resume requires matching --run-id and --machine')
    job = selected[0]
    if not protocol['validation_only']:
        config = read(args.manifest)
        if not args.online or ('code_sha256' not in config or 'model_sha256' not in config
                              or any('data_sha256' not in item or 'policy_sha256' not in item
                                     for item in config['groups'])):
            parser.error('Formal execution requires a frozen manifest and explicit --online')
        if not os.environ.get(read(protocol['model_profile'])['api_key_env']):
            parser.error('Missing model API environment variable')
        sandbox.probe()
        transport, executor = official, sandbox.execute
    else:
        if args.online:
            parser.error('Validation mode cannot call a real model')
        transport, executor = demo.transport, demo.executor
    with lock(root / '.locks' / f'machine-{job["machine"].lower()}.lock'):
        required = set(job['requires'])
        required.update(item['run_id'] for item in jobs if item['machine'] == job['machine']
                        and item['order'] < job['order'])
        if any(state_of(root, run_id, fingerprint) != 'completed' for run_id in required):
            raise ValueError('A group dependency or an earlier machine slot is incomplete')
        result = execute_group(protocol, job, transport, executor, resume=args.action == 'resume')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, OSError) as error:
        sys.exit(str(error))
