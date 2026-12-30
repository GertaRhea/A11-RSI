import argparse, sys, tempfile, shutil, platform, signal, zipfile
from pathlib import Path
from .core import *
from .harness import create_template,fixture_extensions,probe
from .runtime import Controller,comparison
from .archive import evaluations,export,pack,verify,restore,seal,incremental
from .backup_media import enroll
from .process import raise_cancel
from .versions import VersionManager
from .local_preflight import evaluate_local
from .sandbox import qualify
from .manual import run_manual
from .t26 import qualify_t26
from .weight_qualification import verify_real_weight

class InjectedInterruption(Exception): pass

def demo(work):
    work=Path(work); c=Controller(work, auto_backup=True)
    task='spooky-author-identification'
    templates=work/'templates'
    if not (templates/'base').exists(): create_template(templates/'base')
    if not (templates/'prompt').exists():
        shutil.copytree(templates/'base',templates/'prompt')
        atomic(templates/'prompt/prompts/generate.md',b'Generate a robust candidate. Parent: {parent}. Dev: {dev}. {context}')
    if not (templates/'extension').exists():
        shutil.copytree(templates/'base',templates/'extension'); fixture_extensions(templates/'extension')
    ids=c.vm.list()
    v0=c.vm.get('V000') if 'V000' in ids else c.vm.create(templates/'base')
    a=c.evaluate('V000',task,'L1',.1)
    c.evaluate('V000',task,'L1',.3,mode='replay',source=a)
    v1=c.vm.create(templates/'prompt','V000','Change Generate prompt')
    b=c.evaluate(v1['version_id'],task,'L1',.1)
    c.evaluate(v1['version_id'],task,'L1',.3,mode='replay',source=b)
    v2=c.vm.create(templates/'extension','V000','Simulate tool and hook',refs=[v1['version_id']])
    vid=v2['version_id']
    marker=work/'interruption.json'
    if not marker.exists():
        def inject(stage):
            if stage=='executing': raise InjectedInterruption(stage)
        try: Controller(work,fault=inject).evaluate(vid,task,'L1',.1)
        except InjectedInterruption: save(marker,{'stage':'executing','injected':True})
    d=c.evaluate(vid,task,'L1',.1)
    c.evaluate(vid,task,'L1',.3,mode='replay',source=d)
    c.evaluate(vid,'leaf-classification','L1',.5,strategy='independent')
    base=c.evaluate('V000',task,'L2',1.)
    child=c.evaluate(vid,task,'L2',1.)
    save(work/'selected_comparison.json',comparison(base,child))
    c.vm.activate(vid,'fixture activation'); c.vm.activate('V000','fixture rollback')
    seal(work); export(work)
    bundle=pack(work,work.parent/(work.name+'_backups'))
    return {'versions':c.vm.list(),'evaluation_count':len(evaluations(work)),'bundle':str(bundle),'mode':'simulation','real_requests':0,'real_submissions':0}

def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == 's2':
        from .s2.cli import dispatch
        return dispatch(arguments[1:])
    p=argparse.ArgumentParser(description='A11 v09.1 offline foundation')
    sub=p.add_subparsers(dest='command',required=True)
    for cmd in ('doctor','init-demo','check','demo','status','resume','render','backup','backup-enroll','create-root','fork','validate','evaluate','evaluate-pending','promote','compare','rollback','verify-backup','restore','test','local-preflight','sandbox-qualify','sandbox-t26','sandbox-manual-run','sandbox-weight-qualify'):
        q=sub.add_parser(cmd); q.add_argument('--offline',action='store_true')
        if cmd not in ('doctor','verify-backup','restore','test','backup-enroll','local-preflight','sandbox-qualify','sandbox-t26','sandbox-manual-run','sandbox-weight-qualify'): q.add_argument('--work',type=Path,required=True)
        if cmd in ('sandbox-qualify', 'sandbox-t26', 'sandbox-manual-run', 'sandbox-weight-qualify'):
            q.add_argument('--dest', type=Path, required=True)
        if cmd == 'sandbox-weight-qualify':
            q.add_argument('--source', type=Path, required=True)
            q.add_argument('--weights', type=Path, required=True)
        if cmd == 'sandbox-manual-run':
            for item in ('source', 'spec', 'fixtures', 'payload', 'qualification'):
                q.add_argument('--' + item, type=Path, required=True)
        if cmd == 'local-preflight':
            q.add_argument('--source', type=Path, required=True)
            q.add_argument('--dest', type=Path, required=True)
            q.add_argument('--task', required=True)
        if cmd in ('create-root','fork'): q.add_argument('--source',type=Path,required=True); q.add_argument('--notes',default='human edit')
        if cmd=='fork': q.add_argument('--parent',required=True); q.add_argument('--ref',action='append',default=[]); q.add_argument('--repair-of')
        if cmd in ('validate','evaluate','promote','rollback'): q.add_argument('--version',required=True)
        if cmd in ('evaluate','promote'): q.add_argument('--task',default='spooky-author-identification'); q.add_argument('--tier',choices=['L1','L2'],default='L1'); q.add_argument('--ratio',type=float,required=True)
        if cmd=='init-demo': q.add_argument('--synthetic-memory-fixture', type=Path)
        if cmd=='evaluate-pending': q.add_argument('--version')
        if cmd=='promote':
            q.add_argument('--source-evaluation', required=True)
            q.add_argument('--mode', choices=['replay', 'refine'], default='replay')
        if cmd=='evaluate':
            q.add_argument('--fixture-responses', type=Path)
            q.add_argument('--acknowledge', help='Paused offline request ID to acknowledge')
        if cmd=='compare': q.add_argument('--left',required=True); q.add_argument('--right',required=True)
        if cmd=='backup':
            kind = q.add_mutually_exclusive_group(required=True)
            kind.add_argument('--full', action='store_true')
            kind.add_argument('--incremental', action='store_true')
            q.add_argument('--dest', type=Path, required=True)
            q.add_argument('--enrollment', type=Path)
            q.add_argument('--volume-bytes', type=int)
        if cmd=='backup-enroll':
            q.add_argument('--mount', type=Path, required=True)
            q.add_argument('--record', type=Path, required=True)
        if cmd in ('verify-backup','restore'): q.add_argument('--bundle',type=Path,required=True)
        if cmd=='restore': q.add_argument('--dest',type=Path,required=True)
    args=p.parse_args(argv); cmd=args.command
    previous_handler = None
    if cmd in ('evaluate', 'evaluate-pending', 'demo', 'resume', 'promote'):
        previous_handler = signal.signal(signal.SIGTERM, raise_cancel)
    try:
        if cmd=='doctor': result={'python':sys.version,'platform':platform.platform(),'isolation':probe(),'mode':'offline_fixture'}
        elif cmd=='test':
            import unittest
            suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromName('tests.'+item.stem) for item in sorted(Path('tests').glob('test_*.py')))
            return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1
        elif cmd == 'sandbox-qualify': result = qualify(args.dest)
        elif cmd == 'sandbox-t26': result = qualify_t26(args.dest)
        elif cmd == 'sandbox-weight-qualify': result = verify_real_weight(args.source, args.weights, args.dest)
        elif cmd == 'sandbox-manual-run':
            result = run_manual(args.dest, args.source, args.spec, args.fixtures, args.payload, args.qualification)
        elif cmd == 'local-preflight': result = evaluate_local(args.source, args.task, args.dest)
        elif cmd=='init-demo':
            memory_fixture = read(args.synthetic_memory_fixture) if args.synthetic_memory_fixture else None
            result = Controller.init(args.work, memory_fixture=memory_fixture).preflight()
        elif cmd=='verify-backup': result=verify(args.bundle)
        elif cmd=='backup-enroll': result=enroll(args.mount, args.record)
        elif cmd=='restore': result=restore(args.bundle,args.dest)
        else:
            c=Controller(args.work, auto_backup=cmd in ('evaluate','evaluate-pending','promote')); vm=c.vm
            if cmd=='check': result=c.preflight()
            elif cmd=='status': result={'versions':vm.list(),'evaluations':evaluations(args.work)}
            elif cmd in ('demo','resume'): result=demo(args.work)
            elif cmd=='render': result={'nodes':len(export(args.work)['nodes'])}
            elif cmd=='backup':
                if args.incremental:
                    if args.volume_bytes is not None:
                        raise ConfigError('Split volumes are for a full backup')
                    result = incremental(args.work, args.dest, enrollment=args.enrollment)
                else:
                    result = {'bundle': str(pack(args.work, args.dest, enrollment=args.enrollment,
                                                 volume_bytes=args.volume_bytes))}
            elif cmd=='create-root': result=vm.create(args.source,notes=args.notes)
            elif cmd=='fork': result=vm.create(args.source,args.parent,args.notes,args.ref,args.repair_of)
            elif cmd=='validate': result=read(vm.root/vm.get(args.version)['version_id']/'admission.json')
            elif cmd=='rollback': vm.activate(args.version,'human rollback'); result={'active':args.version}
            elif cmd=='evaluate-pending': result={'evaluations':c.evaluate_pending(args.version)}
            elif cmd=='evaluate':
                responses = read(args.fixture_responses) if args.fixture_responses else None
                result = c.evaluate(args.version, args.task, args.tier, args.ratio,
                                    responses=responses, acknowledge=args.acknowledge)
            elif cmd=='promote':
                src=next(e for e in evaluations(args.work) if e['evaluation_id']==args.source_evaluation)
                result=c.evaluate(args.version,args.task,args.tier,args.ratio,args.mode,src)
            elif cmd=='compare':
                by_id={e['evaluation_id']:e for e in evaluations(args.work)}; result=comparison(by_id[args.left],by_id[args.right])
        print(json.dumps(redact(result),ensure_ascii=False,indent=2,allow_nan=False)); return 0
    except KeyboardInterrupt:
        print('Evaluation cancelled. Resume the saved evaluation from the same work root.', file=sys.stderr)
        return 130
    except (ValueError,OSError,KeyError,StopIteration,zipfile.BadZipFile) as e:
        print(redact(f'{type(e).__name__}: {e}'),file=sys.stderr); return 2
    finally:
        if previous_handler is not None:
            signal.signal(signal.SIGTERM, previous_handler)

if __name__=='__main__': raise SystemExit(main())
