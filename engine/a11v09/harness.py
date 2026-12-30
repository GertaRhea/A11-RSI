import ast, re, string, shutil, sys
from contextvars import ContextVar
from pathlib import Path
from .core import *

EVENTS=('before_plan','before_generate','before_execute','after_execute','after_evaluate','on_finish')
STRATEGIES=('oneshot','independent','greedy','tree')
CONTEXT={'task','parent','dev','error','context'}
FIXTURE_TOOL = 'def run(payload):\n    return {"columns": payload["columns"]}\n'
FIXTURE_HOOK = 'def handle(view):\n    return {"tool": "summary"}\n'
_dispatching = ContextVar("dispatching", default=False)


def known_fixture(root, spec):
    expected = FIXTURE_TOOL if spec["kind"] == "tools" and spec["id"] == "summary" else (
        FIXTURE_HOOK if spec["kind"] == "hooks" else None
    )
    return expected is not None and sha(root / spec["kind"] / spec["code"]) == spec["sha256"] == hashlib.sha256(expected.encode()).hexdigest()

def probe():
    # No real candidate runner is enabled until target-machine isolation is qualified.
    return {'status':'blocked','platform':sys.platform,'bwrap':bool(shutil.which('bwrap')),
            'reason':'Real dynamic execution disabled pending target Linux sandbox qualification'}

def validate(root):
    files=inventory(root)
    if len(files)>64 or sum(v['size'] for v in files.values())>512000: raise AdmissionError('Harness size limit')
    for name in files:
        p=Path(name)
        if len(p.parts)!=2 or p.parts[0] not in ('prompts','tools','hooks','policy'):
            raise AdmissionError('Forbidden harness path: '+name)
        if p.suffix not in {'prompts':{'.md'},'tools':{'.json','.py'},'hooks':{'.json','.py'},'policy':{'.json','.py'}}[p.parts[0]]:
            raise AdmissionError('Forbidden file type')
    for kind in ('system','generate','debug'):
        p=root/'prompts'/f'{kind}.md'
        if not p.is_file(): raise AdmissionError('Missing prompt')
        s=p.read_text(encoding='utf-8')
        if not s.strip(): raise AdmissionError('Empty prompt')
        for _,key,fmt,conv in string.Formatter().parse(s):
            if key is not None and (key not in CONTEXT or fmt or conv): raise AdmissionError('Unknown placeholder')
    policy=read(root/'policy'/'strategy.json')
    if not isinstance(policy, dict) or set(policy) - {"strategy", "actions"} or policy.get("strategy") not in STRATEGIES:
        raise AdmissionError("Unknown policy strategy")
    actions = policy.get("actions", [])
    if not isinstance(actions, list) or any(action not in STRATEGIES for action in actions):
        raise AdmissionError("Unknown policy action")
    if actions and (policy["strategy"] == "oneshot" or "oneshot" in actions):
        raise AdmissionError("One-shot cannot be combined with an action sequence")
    specs=[]
    for folder,entry in [('tools','run'),('hooks','handle')]:
        declared=set()
        for path in sorted((root/folder).glob('*.json')):
            s=read(path); safe_id(s['id'])
            if s['id']!=path.stem or s['code']!=path.stem+'.py' or not (path.parent/s['code']).is_file():
                raise AdmissionError('Undeclared extension')
            if folder == "hooks":
                if s["event"] not in EVENTS:
                    raise AdmissionError("Unknown hook")
                if type(s.get("priority", 0)) is not int or type(s.get("required", True)) is not bool:
                    raise AdmissionError("Invalid hook priority or required flag")
            if set(s.get('resources',[]))-{'train_summary'} or not 0<s.get('timeout',0)<=10 or not 0<s.get('max_output',0)<=8192:
                raise AdmissionError('Extension capability limit')
            if s.get('input_schema')!='object' or s.get('output_schema')!='object': raise AdmissionError('Schema required')
            source=(path.parent/s['code']).read_text(encoding='utf-8')
            tree=ast.parse(source)
            if not any(isinstance(n,ast.FunctionDef) and n.name==entry and len(n.args.args)==1 for n in tree.body):
                raise AdmissionError('Missing extension entry')
            # Only known fixture behavior can be simulated; arbitrary Python is never imported.
            if any(isinstance(n,(ast.Import,ast.ImportFrom,ast.Attribute,ast.With,ast.Global,ast.Nonlocal)) for n in ast.walk(tree)):
                raise AdmissionError('Unsafe fixture extension syntax')
            declared.add(s['code']); specs.append(dict(s,kind=folder,sha256=sha(path.parent/s['code'])))
        if {p.name for p in (root/folder).glob('*.py')}!=declared: raise AdmissionError('Undeclared Python')
    from .s2.search_policy import IDS,spec_for
    for path in sorted((root/'policy').iterdir()):
        if path.name=='strategy.json':continue
        if path.suffix!='.py' or path.stem not in IDS:raise AdmissionError('unknown policy entry')
        source=path.read_text(encoding='utf8');tree=ast.parse(source)
        if not any(isinstance(n,ast.FunctionDef) and n.name=='run' and len(n.args.args)==1 for n in tree.body):raise AdmissionError('missing policy entry run(payload)')
        if any(isinstance(n,(ast.Import,ast.ImportFrom,ast.Attribute,ast.With,ast.Global,ast.Nonlocal)) for n in ast.walk(tree)):raise AdmissionError('unsafe policy syntax')
        specs.append(spec_for(path))
    return policy,specs

def render(root,kind,context):
    if kind not in ('generate','debug'): raise AdmissionError('Prompt kind')
    parts=[]
    for k in ('system',kind):
        p=root/'prompts'/f'{k}.md'
        s=p.read_text(encoding='utf-8').format_map({key:str(redact(context.get(key,''))) for key in CONTEXT})
        parts.append({'role':'system' if k=='system' else 'user','content':s,
                      'source':f'prompts/{k}.md','sha256':sha(p)})
    parts.append({'role':'system','content':'Offline fixture only. Train labels only; no policy/hidden feedback.'})
    if len(str(parts))>64000: raise AdmissionError('Prompt too long')
    return {'messages':parts,'prompt_hash':digest(parts)}

def create_template(root):
    root=Path(root)
    for d in ('prompts','tools','hooks','policy'): (root/d).mkdir(parents=True,exist_ok=True)
    for k,s in {'system':'Solve the task {task}.','generate':'Generate candidate. Parent: {parent}. Dev: {dev}. {context}',
                'debug':'Repair previous candidate {parent}. Error: {error}.'}.items():
        atomic(root/'prompts'/f'{k}.md',s.encode())
    save(root/'policy'/'strategy.json',{'strategy':'greedy'})

def fixture_extensions(root):
    # Data-driven simulator recognizes these exact source bytes, never executes Python.
    for folder,name,source,extra in [
        ('tools','summary','def run(payload):\n    return {"columns": payload["columns"]}\n',{}),
        ('hooks','summary','def handle(view):\n    return {"tool": "summary"}\n',{'event':'before_generate','priority':10})]:
        atomic(root/folder/f'{name}.py',source.encode())
        save(root/folder/f'{name}.json',dict(id=name,code=name+'.py',timeout=2,max_output=1024,
              resources=['train_summary'],input_schema='object',output_schema='object',**extra))

def dispatch(root, work, version, eid, stage, event_id, view):
    if stage not in EVENTS or _dispatching.get():
        raise AdmissionError("Unknown or recursive hook dispatch")
    view = redact(view)
    identity = digest([version, eid, stage, view])
    log = Path(work) / "logs/tool.jsonl"
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines():
            existing = json.loads(line)
            if existing["event_id"] == event_id:
                if existing.get("dispatch_identity") != identity:
                    raise RestoreConflict("Hook event identity changed")
                return existing["effects"]

    token = _dispatching.set(True)
    try:
        _, specs = validate(root)
        hooks = sorted(
            (spec for spec in specs if spec["kind"] == "hooks" and spec["event"] == stage),
            key=lambda spec: (spec.get("priority", 0), spec["id"]),
        )
        tool = next((spec for spec in specs if spec["kind"] == "tools" and spec["id"] == "summary"), None)
        effects = []
        for hook in hooks:
            status = "simulated_applied"
            reason = None
            if not known_fixture(root, hook):
                status, reason = "blocked", "Unknown dynamic hook"
            elif tool is None or not known_fixture(root, tool):
                status, reason = "blocked", "Unknown or unregistered dynamic tool"
            elif type(view.get("columns", 0)) is not int or view.get("columns", 0) < 0:
                status, reason = "failed", "Invalid summary tool input"
            elif effects:
                status, reason = "conflict", "Earlier hook selected the same summary tool"
            else:
                effects.append({"columns": view.get("columns", 0)})
            event(work, "tool", event_id + "-hook-" + hook["id"], version=version,
                  evaluation=eid, status=status, hook=hook["id"], tool="summary", trigger=stage,
                  reason=reason, result=effects[0] if status == "simulated_applied" else None,
                  actual_python_execution=False)
            if status in ("blocked", "failed") and hook.get("required", True):
                error = IsolationUnavailable if status == "blocked" else AdmissionError
                raise error(reason)
        event(work, "tool", event_id, version=version, evaluation=eid, status="dispatched",
              trigger=stage, effects=effects, dispatch_identity=identity)
        return effects
    finally:
        _dispatching.reset(token)
