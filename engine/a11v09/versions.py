import difflib, tempfile
from pathlib import Path
from .core import *
from .harness import known_fixture, validate

DEFAULT_EVALUATION = {"tier": "L1", "task": "spooky-author-identification", "ratio": .1, "repeat": 1}


class VersionManager:
    def __init__(self,work):
        self.work=Path(work); self.root=self.work/'versions'
    def engine_identity(self): return engine_hash()
    METADATA = {"changes.json", "changes.diff", "rationale.json", "admission.json"}

    def _record(self, vid):
        safe_id(vid)
        if not re.fullmatch(r'V[0-9]{3,}', vid):
            raise IntegrityError('Invalid version ID: ' + vid)
        p = self.root / vid
        expected = self.METADATA | {"version.json", "harness"}
        if p.is_symlink() or not p.is_dir() or {child.name for child in p.iterdir()} != expected:
            raise IntegrityError("Missing or unexpected version members: " + vid)
        for name in expected - {"harness"}:
            member = p / name
            if member.is_symlink() or not member.is_file() or member.stat().st_nlink != 1:
                raise IntegrityError("Invalid version member: " + name)
        v = read(p / "version.json")
        if v["version_id"] != vid or not (p / "harness").is_dir():
            raise IntegrityError("Snapshot identity: " + vid)
        if digest(inventory(p / "harness")) != v["harness_hash"]:
            raise IntegrityError("Snapshot integrity: " + vid)
        if v["engine_hash"] != self.engine_identity():
            raise IntegrityError("Engine changed")
        if set(v["metadata_hashes"]) != self.METADATA:
            raise IntegrityError("Version metadata manifest changed")
        for name, value in v["metadata_hashes"].items():
            if sha(p / name) != value:
                raise IntegrityError("Version metadata changed: " + name)
        return v

    def get(self, vid):
        ids = self.list()
        if len({name.casefold() for name in ids}) != len(ids):
            raise IntegrityError("Case collision in version IDs")
        records = {}

        def record(name):
            if not isinstance(name, str) or name not in ids:
                raise IntegrityError(f"Unknown version reference: {name!r}")
            if name not in records:
                records[name] = self._record(name)
            return records[name]

        def lineage(name):
            chain = []
            seen = set()
            while name is not None:
                current = record(name)
                if name in seen:
                    raise IntegrityError("Parent cycle: " + name)
                seen.add(name)
                chain.append(current)
                name = current["parent_id"]
            for generation, item in enumerate(reversed(chain)):
                if type(item["generation"]) is not int or item["generation"] != generation:
                    raise IntegrityError("Generation conflict: " + item["version_id"])
            return chain

        chain = lineage(vid)
        if chain[-1]["version_id"] != "V000":
            raise IntegrityError("Unexpected root: " + chain[-1]["version_id"])
        for item in chain:
            refs = item["reference_ids"]
            if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
                raise IntegrityError("Invalid reference IDs: " + item["version_id"])
            if len(refs) != len(set(refs)) or item["version_id"] in refs:
                raise IntegrityError("Duplicate or self reference: " + item["version_id"])
            for ref in refs:
                if lineage(ref)[-1]["version_id"] != "V000":
                    raise IntegrityError("Reference has an unexpected root: " + ref)
        return chain[0]

    def list(self):
        return sorted(p.name for p in self.root.iterdir()
                      if p.name.upper().startswith("V")) if self.root.exists() else []

    def create(self,source,parent=None,notes=None,refs=(),repair_of=None, *, extension=None):
        refs = list(refs)
        if len(refs) != len(set(refs)):
            raise IntegrityError('Duplicate reference IDs')
        self.root.mkdir(parents=True,exist_ok=True)
        with lock(self.work/'version-lock'), tempfile.TemporaryDirectory(prefix='candidate-', dir=self.root) as temporary:
            ids=self.list()
            if parent is None and ids: raise ConfigError('Root exists')
            pv=self.get(parent) if parent else None
            for ref in refs: self.get(ref)
            repair_count=0
            if repair_of:
                orig=self.get(repair_of)
                if orig['parent_id']!=parent or read(self.root/repair_of/'admission.json')['status']=='passed':
                    raise AdmissionError('Repair must reference rejected sibling')
                rationale=read(self.root/repair_of/'rationale.json')
                repair_count=rationale.get('repair_count',0)+1
                if repair_count>2: raise AdmissionError('Repair limit exhausted')
            source=Path(source); inv=inventory(source); hh=digest(inv)
            for vid in ids:
                v=self.get(vid)
                if v['parent_id']==parent and v['harness_hash']==hh and (extension is None or v.get('behavior_hash')==extension['behavior_hash']): return v
            vid = f'V{max((int(name[1:]) for name in ids), default=-1) + 1:03d}'
            stage = Path(temporary) / 'version'
            shutil.copytree(source, stage / 'harness', symlinks=True)
            if inventory(stage / 'harness') != inv:
                raise IntegrityError('Source changed during snapshot capture')
            for name in inv:
                checked_shareable(name, (stage / 'harness' / name).read_bytes())
            old=inventory(self.root/parent/'harness') if parent else {}
            changes=[]; diff=[]
            for name in sorted(set(old)|set(inv)):
                if old.get(name)==inv.get(name): continue
                changes.append({'path':name,'module':name.split('/')[0],'before':old.get(name),'after':inv.get(name)})
                before=(self.root/parent/'harness'/name).read_text(encoding='utf-8',errors='replace').splitlines(True) if name in old else []
                after=(stage/'harness'/name).read_text(encoding='utf-8',errors='replace').splitlines(True) if name in inv else []
                diff.extend(difflib.unified_diff(before,after,fromfile='a/'+name,tofile='b/'+name))
            save(stage/'changes.json',changes); atomic(stage/'changes.diff',''.join(diff).encode())
            save(stage/'rationale.json',dict(observed_problem='',evidence_refs=[],
                 hypothesis=redact(notes) if notes else 'fixture baseline',expected_benefit='unverified',risks=[],repair_of=repair_of))
            rationale=read(stage/'rationale.json'); rationale['repair_count']=repair_count
            if extension is not None: rationale.update(extension['rationale'])
            save(stage/'rationale.json',rationale)
            status='passed'; error=None; specs=[]
            try: _,specs=validate(stage/'harness')
            except (ValueError,KeyError,SyntaxError,TypeError,OSError) as e: status='rejected'; error=str(e)
            if status == "passed" and any(not known_fixture(stage / "harness", spec) for spec in specs):
                status, error = "blocked", "Real dynamic extension requires Linux isolation"
            save(stage/'admission.json',dict(status=status,error=error,level='L0',mode='simulation',
                 harness_hash=hh,engine_hash=engine_hash(),real_isolation='blocked',specs=specs))
            if extension is not None:
                receipt=extension['admit'](stage/'harness',vid)
                status=receipt['status']
                save(stage/'admission.json',dict(receipt,harness_hash=hh,engine_hash=self.engine_identity()))
            metadata={name:sha(stage/name) for name in ('changes.json','changes.diff','rationale.json','admission.json')}
            v=dict(schema_version='9.1',version_id=vid,parent_id=parent,generation=0 if not pv else pv['generation']+1,
                   created_at=utc(),author_type='fixture_or_human',harness_hash=hh,engine_hash=engine_hash(),
                   reference_ids=list(refs),metadata_hashes=metadata)
            if extension is not None:
                v.update(schema_version='9.2',engine_hash=self.engine_identity(),behavior_hash=extension['behavior_hash'],goal=extension['goal'],author_type=extension['author_type'])
            save(stage/'version.json',v); stage.rename(self.root/vid)
            event(self.work,'modification',vid,version=vid,status=status,changes=changes)
            event(self.work,'evolution',vid,version=vid,status=status,parent=parent,refs=list(refs))
            self.rebuild(); return v
    def _required_receipt(self, version):
        # Local import avoids a module cycle; runtime owns the common protocol.
        from .runtime import check_config, evaluation_protocol, verify_evaluation_receipt
        config = check_config(read(self.work/'protocol.json'))
        required = dict(DEFAULT_EVALUATION)
        required['repeat'] = config['repeat']
        common = evaluation_protocol(config, required['task'], required['tier'],
                                     required['ratio'], 'fresh_search')
        vid = version['version_id']
        eid = 'E' + digest([vid,digest(common)])[:16]
        path = self.work/'evaluations'/vid/eid
        if not (path/'evaluation.json').exists():
            return required, None
        row = read(path/'evaluation.json')
        if row.get('status') not in ('done','no_valid'):
            return required, None
        return required, verify_evaluation_receipt(self.work,version,path,common)

    def rebuild(self):
        nodes=[]
        for vid in self.list():
            try:
                v=self.get(vid)
                parent=v['parent_id']
                if parent:
                    pv=self.get(parent)
                    if pv['generation']+1!=v['generation']: raise IntegrityError('Generation conflict')
                elif v['generation']!=0: raise IntegrityError('Root generation')
                v['admission']=read(self.root/vid/'admission.json')
                v['changes']=read(self.root/vid/'changes.json')
                v['rationale']=read(self.root/vid/'rationale.json')
                v['diff']=redact((self.root/vid/'changes.diff').read_text(encoding='utf-8'))
                v['evaluation_state']='pending' if v['admission']['status']=='passed' else v['admission']['status']
                records=[read(p) for p in (self.work/'evaluations'/vid).glob('*/evaluation.json')]
                v['evaluation_ids']=[e['evaluation_id'] for e in records]
                required, receipt = self._required_receipt(v)
                completed = receipt is not None
                if completed: v['evaluation_state']='evaluated'
                v['pending_evaluation'] = required if v['admission']['status'] == 'passed' and not completed else None
            except (ValueError,OSError,KeyError,TypeError) as e: v={'version_id':vid,'status':'corrupt','error':str(e)}
            nodes.append(v)
        for v in nodes: v['children']=[x['version_id'] for x in nodes if x.get('parent_id')==v['version_id']]
        index={'nodes':nodes,'active':read(self.work/'active.json')['version_id'] if (self.work/'active.json').exists() else None}
        save(self.work/'tree_index.json',index); return index
    def activate(self,vid,reason):
        from .runtime import Controller
        with lock(self.work/'version-lock'):
            version = self.get(vid)
            if read(self.root/vid/'admission.json')['status']!='passed': raise AdmissionError('Not admitted')
            Controller(self.work).preflight()
            required, receipt = self._required_receipt(version)
            if receipt is None:
                raise AdmissionError('Required evaluation not complete: ' + str(required))
            if receipt['status'] != 'done':
                raise AdmissionError('Required evaluation completed without a valid frozen candidate')
            old=read(self.work/'active.json')['version_id'] if (self.work/'active.json').exists() else None
            save(self.work/'active.json',{'version_id':vid,'reason':reason})
            event(self.work,'evolution',digest([vid,old,reason])[:24],version=vid,status='activated',previous=old,reason=reason)
            self.rebuild()
