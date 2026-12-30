from __future__ import annotations
import hashlib, json, os, re, shutil, stat, tempfile, datetime
from pathlib import Path, PurePosixPath
from contextlib import contextmanager

class ConfigError(ValueError): pass
class IntegrityError(ValueError): pass
class AdmissionError(ValueError): pass
class IsolationUnavailable(ValueError): pass
class BudgetExhausted(ValueError): pass
class Incomparable(ValueError): pass
class RestoreConflict(ValueError): pass

def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def safe_id(s):
    if not isinstance(s, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', s) or s.upper() in {
        'CON','PRN','AUX','NUL',*[f'COM{i}' for i in range(1,10)],*[f'LPT{i}' for i in range(1,10)]}:
        raise ConfigError('Unsafe ID')
    return s

def rel(s):
    p = PurePosixPath(s)
    if not s or '\\' in s or ':' in s or p.is_absolute() or any(x in ('..','.') for x in s.split('/')) or any(not x or x.rstrip(' .') != x for x in s.split('/')):
        raise IntegrityError('Unsafe relative path')
    for x in p.parts:
        if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}',x): raise IntegrityError('Unsafe filename')
        if x.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*[f'COM{i}' for i in range(1,10)],*[f'LPT{i}' for i in range(1,10)]}: raise IntegrityError('Reserved filename')
    return p

def inventory(root, exclude=()):
    root=Path(root)
    out={}
    seen=set()
    if root.is_symlink(): raise IntegrityError('Linked root')
    for p in sorted(root.rglob('*')):
        name=p.relative_to(root).as_posix()
        if any(x in p.relative_to(root).parts for x in exclude): continue
        if p.is_symlink(): raise IntegrityError('Linked path: '+name)
        rel(name)
        if name.casefold() in seen: raise IntegrityError("Case collision: "+name)
        seen.add(name.casefold())
        if p.is_dir(): continue
        if not stat.S_ISREG(p.stat().st_mode) or p.stat().st_nlink != 1:
            raise IntegrityError('Non-regular or hard-linked file: '+name)
        out[name]={'size':p.stat().st_size,'sha256':sha(p)}
    return out

def atomic(path, data):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    fd, name=tempfile.mkstemp(prefix='tmp-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f: f.write(data); f.flush(); os.fsync(f.fileno())
        os.replace(name,path)
        if os.name!='nt':
            fd=os.open(path.parent,os.O_RDONLY); os.fsync(fd); os.close(fd)
    finally:
        if os.path.exists(name): os.unlink(name)

def save(path,obj): atomic(path,(json.dumps(obj,ensure_ascii=False,sort_keys=True,indent=2,allow_nan=False)+'\n').encode())
def read(path): return json.loads(Path(path).read_text(encoding='utf-8'))
MASK = "[REDACTED]"
PRIVATE_FIELDS = re.compile(
    r"(?:api[-_ ]?key|authorization|password|secret|access[-_ ]?token|session[-_ ]?token"
    r"|private[-_ ]?(?:labels|rows|text)|hidden[-_ ]?labels|policy[-_ ]?labels)",
    re.IGNORECASE,
)
NAMED_VALUES = re.compile(
    r"""(?P<prefix>\b(?:[a-z0-9]+[_-])?(?:api[-_ ]?key|authorization|password|secret"""
    r"""|(?:access|session)[-_ ]?token|token|private[-_ ]?(?:label|row|text)s?"""
    r"""|(?:hidden|policy)[-_ ]?labels)\b["']?\s*[:=]\s*)"""
    r"""(?P<value>"[^"\r\n]*"|'[^'\r\n]*'|(?:(?:bearer|basic)\s+)?[^\s,;}]+)""",
    re.IGNORECASE,
)
TOKEN_VALUES = re.compile(r"\b(?:Bearer\s+[^\s,;\]}\"']+|sk-[A-Za-z0-9_-]{12,})", re.IGNORECASE)


def redact(value):
    if isinstance(value, dict):
        return {key: MASK if isinstance(key, str) and PRIVATE_FIELDS.search(key) and item is not None else redact(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if not isinstance(value, str):
        return value

    def named(match):
        item = match["value"]
        if item.strip("\"'") == MASK:
            return match[0]
        quote = item[0] if item[:1] in ("'", '"') else ""
        return match["prefix"] + quote + MASK + quote

    return TOKEN_VALUES.sub(MASK, NAMED_VALUES.sub(named, value))


def reject_private(value):
    if redact(value) != value:
        raise IntegrityError("Credential-like content or private data field blocked")


def checked_shareable(name, contents):
    """Guard archiveable work files without rewriting versioned bytes or hashes."""
    kind = Path(name).suffix.lower()
    if kind not in {".json", ".jsonl", ".csv", ".py", ".md", ".txt", ".log", ".diff", ".html"}:
        raise IntegrityError("Unsupported work artifact for backup")
    try:
        decoded = contents.decode("utf-8-sig")
        if kind == ".json":
            reject_private(json.loads(decoded))
        elif kind == ".jsonl":
            for line in decoded.splitlines():
                reject_private(json.loads(line))
        else:
            reject_private(decoded)
    except (UnicodeError, json.JSONDecodeError) as error:
        raise IntegrityError("Invalid work artifact for backup") from error
    return contents

@contextmanager
def lock(path):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('a+b') as f:
        if not f.tell(): f.write(b'0'); f.flush()
        f.seek(0)
        try:
            if os.name=='nt':
                import msvcrt; msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl; fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as e: raise RestoreConflict('Active writer') from e
        yield

class CheckpointStore:
    def __init__(self,path): self.path=Path(path)
    def restore(self, expected_hashes=None):
        s=read(self.path)
        if digest(s['state'])!=s['sha256']: raise IntegrityError('Checkpoint checksum')
        if expected_hashes and s['state']['identity']!=expected_hashes: raise RestoreConflict('Identity changed')
        return s
    def commit(self, expected_seq, state):
        current=self.restore()['seq'] if self.path.exists() else 0
        if current!=expected_seq: raise RestoreConflict('Checkpoint sequence conflict')
        if self.path.exists(): atomic(self.path.with_suffix('.previous.json'),self.path.read_bytes())
        obj={'seq':current+1,'sha256':digest(state),'state':state}
        save(self.path,obj); return obj

LOGS=('api','experiment','evaluation','decision','modification','tool','evolution')
def event(root, category, event_id, **fields):
    if category not in LOGS: raise ConfigError('Unknown log')
    p=Path(root)/'logs'/f'{category}.jsonl'; p.parent.mkdir(parents=True,exist_ok=True)
    old=p.read_bytes() if p.exists() else b''
    if old and not old.endswith(b'\n'): raise IntegrityError('Partial log; manual reconciliation required')
    rows=[json.loads(x) for x in old.splitlines()]
    if any(x['event_id']==event_id for x in rows): return
    rec=dict(utc=utc(),event_id=event_id,sequence=len(rows)+1,campaign='s1_fixture_01',
             version=None,evaluation=None,level=None,attempt=None,execution=None,status=None,
             elapsed_seconds=None,error_type=None,source='offline_fixture',artifact_refs=[],**{})
    rec.update(fields)
    atomic(p,old+(json.dumps(redact(rec),ensure_ascii=False,allow_nan=False)+'\n').encode())

def engine_hash():
    root=Path(__file__).parent
    return digest({p.name:sha(p) for p in sorted(root.glob('*.py'))})
