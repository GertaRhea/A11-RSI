"""Re-admit immutable extension bytes against the original admitted test cases on a new boot/host."""
from pathlib import Path
from ..core import read,save,digest,IntegrityError,AdmissionError
from ..harness import validate
from .changes import cases_for,qualification_runner

def original_cases(c,kind,eid,expected):
    for path in sorted((c.work/'decisions').glob('*/change-*.json')):
        change=read(path)
        for item in change.get('extension_cases',[]):
            if item.get('kind')==kind and item.get('id')==eid:
                cases=cases_for(item)
                if digest(cases)==expected:return cases
    raise AdmissionError('original extension cases not found or hash mismatch')

def ensure_receipt(c,vid,s,receipt,runner):
    kind=s['kind'].rstrip('s');eid=s['id'];contract=dict(s['contract'],kind=kind,source_sha256=s['sha256'])
    if receipt.get('identity')==runner.identity:return receipt
    if receipt.get('contract_hash')!=digest(contract) or receipt.get('source_sha256')!=s['sha256'] or receipt.get('status')!='passed':raise AdmissionError('old extension receipt invalid')
    cases=original_cases(c,kind,eid,receipt['tests_hash']);key=digest([runner.identity,receipt['contract_hash'],receipt['tests_hash']])
    root=c.work/'requalifications'/key;path=root/'verified.json'
    if path.is_file():
        new=read(path)
    else:
        import uuid
        dest=root/('attempt-'+uuid.uuid4().hex[:12]);dest.parent.mkdir(parents=True,exist_ok=True)
        code=(c.vm.root/vid/'harness'/s['kind']/s['code']).read_bytes()
        new=runner.admit(dest,code,contract,cases);save(path,new);c.persist()
    if new.get('identity')!=runner.identity or new.get('status')!='passed' or any(new.get(k)!=receipt.get(k) for k in ('contract_hash','source_sha256','tests_hash')):raise IntegrityError('re-admission receipt identity mismatch')
    return new

def requalify_versions(c,runner):
    for vid in c.vm.list():
        admission=c.vm.admission(vid)
        if admission['status']!='passed':continue
        _,specs=validate(c.vm.root/vid/'harness');receipts={tuple(x['key']):x for x in admission['extensions']}
        for s in specs:ensure_receipt(c,vid,s,receipts[(s['kind'].rstrip('s'),s['id'])],runner)
