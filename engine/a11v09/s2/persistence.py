"""Append-only, independently verified checkpoint chain. Fail closed on ambiguity."""
import os,zipfile,tempfile,hashlib,re,shutil
from pathlib import Path
from ..core import save,read,sha,digest,atomic,rel,IntegrityError,RestoreConflict,lock,inventory
from ..archive import nonoverlap
from ..backup_media import destination_path
from .config import ROOT
from .report import work_files
SCHEMA='9.3-chain-1'
def _meta(b):return {'size':len(b),'sha256':hashlib.sha256(b).hexdigest()}
def _validate(z,manifest):
    names=z.namelist(); expected=set(manifest['changed'])|{'chain.json'}
    if len(names)!=len(expected) or set(names)!=expected:raise IntegrityError('chain member mismatch')
    for k,v in manifest['changed'].items():
        rel(k)
        if not k.startswith('work/') or _meta(z.read(k))!=v:raise IntegrityError('chain member integrity')
        if (z.getinfo(k).external_attr>>16)&0o170000==0o120000:raise IntegrityError('linked ZIP member')
    for k in manifest['removed']:rel(k)

def scan(root,stage=None):
    root=Path(root); entries=sorted(root.glob('point-*.zip'))
    if not entries:raise RestoreConflict('no verified full restore point')
    ptr=read(root/'LATEST.json') if (root/'LATEST.json').is_file() else None
    high=read(root/'HIGH_WATER.json') if (root/'HIGH_WATER.json').is_file() else None
    prev=None; inv={}; run=None; seq=0; previous_cp=0
    for p in entries:
        with zipfile.ZipFile(p) as z:
            m=__import__('json').loads(z.read('chain.json'));_validate(z,m)
            if m['schema']!=SCHEMA or m['sequence']!=seq+1 or m['parent_sha256']!=prev or m['checkpoint_seq']<previous_cp or (run is not None and m['run_id']!=run):raise RestoreConflict('chain order or identity conflict')
            if not seq and not m['full']:raise RestoreConflict('no full base')
            if m['full']:
                if stage is not None and (stage/'work').exists():shutil.rmtree(stage/'work')
                inv={}
            for k in m['removed']:
                if not k.startswith('work/') or k not in inv:raise IntegrityError('invalid deletion')
                inv.pop(k)
                if stage is not None:(stage/k).unlink()
            inv.update(m['changed'])
            if digest(inv)!=m['inventory_hash']:raise IntegrityError('inventory mismatch')
            if stage is not None:
                for k in m['changed']:atomic(stage/k,z.read(k))
            seq=m['sequence'];run=m['run_id'];prev=sha(p);previous_cp=m['checkpoint_seq']
    receipt={'sequence':seq,'sha256':prev,'bundle':p.name,'run_id':run,'checkpoint_seq':previous_cp,'inventory':inv}
    # Any extra point or damaged pointer is an ambiguous transaction, never auto-resend.
    if not ptr or ptr!=receipt or not high or high!={'run_id':run,'checkpoint_seq':previous_cp,'sequence':seq,'sha256':prev}:raise RestoreConflict('unresolved backup publication / high water; inspect only')
    return receipt

def sync_boundary(c,full=False):
    dest=Path(c.paths['backup']).absolute();nonoverlap(c.work,dest);nonoverlap(ROOT,dest)
    try:
        with destination_path(dest,c.paths.get('backup_enrollment')) as (pinned,guard),lock(pinned/'chain-lock'):
            old=read(pinned/'LATEST.json') if (pinned/'LATEST.json').is_file() else None
            if old:
                if old['run_id']!=c.state['campaign_id'] or sha(pinned/old['bundle'])!=old['sha256'] or read(pinned/'HIGH_WATER.json')['sha256']!=old['sha256'] or len(list(pinned.glob('point-*.zip')))!=old['sequence']:raise RestoreConflict('backup head conflict')
                if old['checkpoint_seq']>c.seq:raise RestoreConflict('backup ahead of local state')
            elif list(pinned.glob('point-*.zip')) or (pinned/'HIGH_WATER.json').exists():raise RestoreConflict('uncommitted backup chain')
            files=work_files(c); inv={k:_meta(v) for k,v in files.items()}; full=full or old is None
            prior={} if full else old['inventory'];changed={k:v for k,v in inv.items() if prior.get(k)!=v};removed=sorted(set(prior)-set(inv))
            n=1 if old is None else old['sequence']+1
            if not full and not changed and not removed:return old
            m={'schema':SCHEMA,'sequence':n,'run_id':c.state['campaign_id'],'checkpoint_seq':c.seq,'parent_sha256':old['sha256'] if old else None,'full':full,'changed':changed,'removed':removed,'inventory_hash':digest(inv)}
            name=f'point-{n:08d}.zip'; target=pinned/name
            fd,tmp=tempfile.mkstemp(prefix='pending-',suffix='.tmp',dir=pinned);os.close(fd)
            try:
                with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
                    for k in changed:z.writestr(k,files[k])
                    z.writestr('chain.json',__import__('json').dumps(m,sort_keys=True))
                with open(tmp,'rb+') as f:os.fsync(f.fileno())
                with zipfile.ZipFile(tmp) as z:_validate(z,m)
                guard();h=sha(tmp)
                if target.exists():raise RestoreConflict('point already exists')
                os.replace(tmp,target);guard()
                receipt={'sequence':n,'sha256':h,'bundle':name,'run_id':m['run_id'],'checkpoint_seq':c.seq,'inventory':inv}
                save(pinned/'HIGH_WATER.json',{'run_id':m['run_id'],'checkpoint_seq':c.seq,'sequence':n,'sha256':h});guard();save(pinned/'LATEST.json',receipt);guard()
                return receipt
            finally:
                if os.path.exists(tmp):os.unlink(tmp)
    except (OSError,ValueError,zipfile.BadZipFile) as exc:raise RestoreConflict('backup blocked; no new paid actions: '+str(exc)) from None

def restore_latest(source,dest,paths):
    from .campaign import CampaignController
    source=Path(source).resolve();dest=Path(dest).resolve();nonoverlap(source,dest)
    if dest.exists():raise RestoreConflict('restore needs fresh root')
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage=Path(tmp);head=scan(source,stage);work=stage/'work'
        save(work/'paths.json',paths)
        c=CampaignController(work)
        if c.seq!=head['checkpoint_seq'] or c.state['campaign_id']!=head['run_id']:raise RestoreConflict('checkpoint/chain mismatch')
        for vid in c.vm.list():c.vm.get(vid)
        for row in c.evals.values():c.service.verify_receipt(row)
        if paths.get('backup') and Path(paths['backup']).resolve()==source:raise RestoreConflict('restore must write a new backup destination')
        save(work/'restore_origin.json',{'run_id':head['run_id'],'source_sha256':head['sha256'],'checkpoint_seq':c.seq})
        work.rename(dest)
    c=CampaignController(dest);c.persist(full=True)
    return c
