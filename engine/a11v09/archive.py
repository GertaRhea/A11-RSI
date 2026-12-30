import zipfile,io,csv
from contextlib import contextmanager
from pathlib import Path
from .core import *
from .versions import VersionManager
from .backup_media import destination_path
from .runtime import comparison

def evaluations(work):
    return [read(p) for p in sorted((Path(work)/'evaluations').glob('*/*/evaluation.json'))]

def seal(work):
    refs=[]
    for e in evaluations(work):
        if e['status']=='done':
            f=e['frozen']
            if sha(Path(work)/f['draft_ref'])!=f['code_sha256']: raise IntegrityError('Seal integrity')
            refs.append({'evaluation_id':e['evaluation_id'],'identity':e['identity'],'draft_ref':f['draft_ref'],
                         'code_sha256':f['code_sha256'],'target_role':'hidden','status':'sealed_reference_only'})
    save(Path(work)/'hidden_export.json',{'schema_version':'9.1','refs':refs,'hidden_scores_included':False})

def export(work):
    work=Path(work); index=VersionManager(work).rebuild(); ev=evaluations(work)
    tools=[]
    if (work/'logs/tool.jsonl').exists():
        tools=[json.loads(x) for x in (work/'logs/tool.jsonl').read_text(encoding='utf-8').splitlines()]
    for v in index['nodes']:
        v['evaluations']=[e for e in ev if e['version_id']==v['version_id']]
        v['tool_evidence']=[x for x in tools if x['version']==v['version_id'] and x['status']=='simulated_applied']
        if v['evaluations']: v['evaluation_state']=','.join(sorted({x['status'] for x in v['evaluations']}))
    comps=[]
    for i,a in enumerate(ev):
        for b in ev[i+1:]:
            if a['version_id']!=b['version_id']:
                comps.append(dict(left=a['evaluation_id'],right=b['evaluation_id'],**comparison(a,b)))
    index['comparisons']=comps
    def table(name,rows,fields):
        f=io.StringIO(newline=''); w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore'); w.writeheader(); w.writerows(redact(row) for row in rows)
        atomic(work/name,f.getvalue().encode('utf-8-sig'))
    table('versions.csv',index['nodes'],['version_id','parent_id','generation','harness_hash','engine_hash','evaluation_state'])
    table('evaluations.csv',ev,['version_id','evaluation_id','task','tier','ratio','mode','status','dev_best','policy_score','valid_rate','first_valid_seconds'])
    table('comparisons.csv',comps,['left','right','comparable','delta','winner','reason'])
    table('usage.csv',[dict(evaluation_id=e['evaluation_id'],version_id=e['version_id'],**e['usage']) for e in ev],
          ['version_id','evaluation_id','calls','real_requests','input_tokens','output_tokens','complete','actual_cost','currency'])
    table('missing_evidence.csv',[{'version_id':v['version_id'],'reason':'Dynamic execution is not part of this simulated run'} for v in index['nodes']],
          ['version_id','reason'])
    payload=json.dumps(redact(index),ensure_ascii=False,allow_nan=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    page='''<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>A11 v09.1 · Evolution</title>
<style>body{font:15px system-ui;background:#f4f6fa;color:#182333;margin:0}header{background:#142b48;color:white;padding:24px}main{display:grid;grid-template-columns:280px minmax(0,1fr);gap:20px;padding:20px}aside,article{background:white;padding:18px;border-radius:12px;box-shadow:0 2px 12px #1a315018}button,select{padding:9px;border:1px solid #a9b8cf;border-radius:7px;background:white;color:#142b48;cursor:pointer}button{display:block;margin:8px 0;width:100%;text-align:left}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#eef3f8;padding:12px}table{border-collapse:collapse;width:100%}td,th{padding:8px;border-bottom:1px solid #ddd;text-align:left}h2{margin-top:0}.badge{color:#ffd77c}@media(max-width:800px){main{grid-template-columns:1fr}}</style>
<header><h1>A11 + RSI · v09.1</h1><div class="badge">SIMULATION / 合成数据 · 0 真实请求 · 动态扩展调用为模拟</div><div>合成夹具 · seed 42 · M0 · s1_fixture_01</div></header>
<main><aside><h2>版本树</h2><div id="tree"></div><label>对比档位 <select id="eval"></select></label><label>对比另一版本 <select id="other"></select></label><label>另一版本档位 <select id="otherEval"></select></label><button id="compare">比较</button><pre id="cmp"></pre></aside><article><h2 id="title"></h2><p id="state"></p><h3>评估</h3><div id="scores"></div><h3>修改与证据</h3><pre id="details"></pre><h3>Diff</h3><pre id="diff"></pre><h3>尝试链与资源</h3><pre id="runs"></pre></article></main>
<script type="application/json" id="data">'''+payload+'''</script><script>
const d = JSON.parse(document.getElementById('data').textContent);
const $ = id => document.getElementById(id);
let selected;
function option(el, value, label) {
    const item = document.createElement('option');
    item.value = value;
    item.textContent = label;
    el.append(item);
}
function entryLabel(e) {
    return e.task + ' ' + e.tier + ' ' + e.ratio + ' ' + e.mode;
}
function synchronizeComparison() {
    const a = selected?.evaluations?.find(e => e.evaluation_id === $('eval').value);
    const other = d.nodes.find(v => v.version_id === $('other').value);
    $('otherEval').replaceChildren();
    for (const b of other?.evaluations || []) {
        option($('otherEval'), b.evaluation_id, entryLabel(b));
        if (a && a.common_hash === b.common_hash) $('otherEval').value = b.evaluation_id;
    }
    $('cmp').textContent = '';
}
function show(v) {
    selected = v;
    $('title').textContent = v.version_id;
    $('state').textContent = (v.evaluation_state || v.status || 'pending') +
        (v.version_id === d.active ? ' · ACTIVE' : '');
    $('details').textContent = JSON.stringify({
        identity: v.harness_hash, parent: v.parent_id, references: v.reference_ids,
        admission: v.admission, rationale: v.rationale, changes: v.changes, tool_evidence: v.tool_evidence
    }, null, 2);
    $('diff').textContent = v.diff || '';
    $('runs').textContent = JSON.stringify(v.evaluations || [], null, 2);
    $('eval').replaceChildren();
    $('scores').replaceChildren();
    const table = document.createElement('table');
    const heading = table.insertRow();
    for (const label of ['任务', '档位', '模式', 'Dev', 'Policy', '状态']) heading.insertCell().textContent = label;
    for (const e of v.evaluations || []) {
        option($('eval'), e.evaluation_id, entryLabel(e));
        const row = table.insertRow();
        for (const item of [e.task, e.tier + ' / ' + e.ratio, e.mode, e.dev_best, e.policy_score, e.status]) {
            row.insertCell().textContent = item ?? '未运行';
        }
    }
    $('scores').append(table);
    $('other').value = v.parent_id || d.nodes.find(n => n.version_id !== v.version_id)?.version_id || v.version_id;
    synchronizeComparison();
}
for (const v of d.nodes) {
    const button = document.createElement('button');
    button.dataset.version = v.version_id;
    button.style.paddingLeft = (10 + 16 * (v.generation || 0)) + 'px';
    button.textContent = (v.parent_id ? v.parent_id + ' → ' : '') + v.version_id + ' ' + (v.evaluation_state || v.status || '');
    button.onclick = () => show(v);
    $('tree').append(button);
    option($('other'), v.version_id, v.version_id);
}
$('eval').onchange = synchronizeComparison;
$('other').onchange = synchronizeComparison;
$('otherEval').onchange = () => { $('cmp').textContent = ''; };
$('compare').onclick = () => {
    const left = selected?.evaluations?.find(e => e.evaluation_id === $('eval').value);
    const other = d.nodes.find(v => v.version_id === $('other').value);
    const right = other?.evaluations?.find(e => e.evaluation_id === $('otherEval').value);
    if (!left || !right || selected === other) {
        $('cmp').textContent = '未选择两版已运行的评价';
        return;
    }
    const pair = d.comparisons.find(item =>
        (item.left === left.evaluation_id && item.right === right.evaluation_id) ||
        (item.right === left.evaluation_id && item.left === right.evaluation_id));
    if (!pair || !pair.comparable) {
        $('cmp').textContent = '不可比 · ' + (pair?.reason || '共同条件不同');
        return;
    }
    const reversed = pair.left !== left.evaluation_id;
    const winner = reversed && pair.winner ? (pair.winner === 'left' ? 'right' : 'left') : pair.winner;
    $('cmp').textContent = JSON.stringify({...pair, left: left.evaluation_id, right: right.evaluation_id,
        delta: reversed && pair.delta != null ? -pair.delta : pair.delta, winner}, null, 2);
};
if (d.nodes.length) show(d.nodes[0]);
</script></html>'''
    atomic(work/'evolution_tree.html',page.encode())
    return index

def nonoverlap(a,b):
    a,b=Path(a).resolve(),Path(b).resolve()
    if a==b or a in b.parents or b in a.parents: raise ConfigError('Overlapping roots')

def pack(work, dest, *, enrollment=None, volume_bytes=None):
    work, dest = Path(work), Path(dest)
    nonoverlap(work, dest)
    if not work.is_dir():
        raise ConfigError('Work missing')
    with destination_path(dest, enrollment) as (pinned, guard):
        return dest / _pack_at(work, pinned, guard, volume_bytes).name


def _pack_at(work, dest, guard, volume_bytes):
    for v in VersionManager(work).list(): VersionManager(work).get(v)
    files=inventory(work,exclude=('writer-lock','version-lock','refine-lock','pending-lock'))
    code=Path(__file__).parent
    sources={p.name:p.read_bytes() for p in code.glob('*.py')}
    allfiles={'work/'+n:checked_shareable(n, (work/n).read_bytes()) for n in files}
    allfiles.update({'engine/a11v09/'+n:b for n,b in sources.items()})
    for name in ('START_V09.sh','requirements-offline.lock','README_Linux.md','START_CODEX.txt'):
        if (code.parent/name).is_file(): allfiles['engine/'+name]=(code.parent/name).read_bytes()
    meta={n:{'size':len(b),'sha256':hashlib.sha256(b).hexdigest()} for n,b in allfiles.items()}
    size=sum(v['size'] for v in meta.values())
    if shutil.disk_usage(dest).free<2*size: raise ConfigError('Insufficient backup space')
    name='A11_v091_'+digest(meta)[:16]+'.zip'; final=dest/name
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w',zipfile.ZIP_DEFLATED) as z:
        for n,b in allfiles.items(): z.writestr(n,b)
        z.writestr('bundle_manifest.json',json.dumps({'schema_version':'9.1','files':meta,'external_data':'deterministic_fixture','off_machine_verified':False}))
    if volume_bytes is not None:
        return split_bundle(dest, buf.getvalue(), volume_bytes, guard)
    guard()
    if not final.exists(): atomic(final,buf.getvalue())
    verify(final)
    guard()
    atomic(final.with_suffix('.zip.sha256'),(sha(final)+'  '+final.name+'\n').encode())
    return final

def _verified_manifest(archive):
    members = archive.infolist()
    paths = {}
    files = set()
    if sum(member.file_size for member in members) > 512 * 1024 * 1024:
        raise IntegrityError("Archive size limit")
    for member in members:
        path = rel(member.filename)
        mode = stat.S_IFMT(member.external_attr >> 16)
        if mode not in (0, stat.S_IFREG) or member.is_dir():
            raise IntegrityError("Archive member must be a regular file")
        if member.filename != "bundle_manifest.json" and (
            len(path.parts) < 2 or path.parts[0] not in ("work", "engine")
        ):
            raise IntegrityError("Unexpected archive root")
        for entry in (path, *path.parents):
            name = entry.as_posix()
            other = paths.setdefault(name.casefold(), name)
            if other != name:
                raise IntegrityError("Case collision in archive")
        if path in files:
            raise IntegrityError("Duplicate zip member")
        files.add(path)
    if any(parent in files for path in files for parent in path.parents):
        raise IntegrityError("Archive file/directory collision")
    if "bundle_manifest.json" not in archive.namelist():
        raise IntegrityError("Archive manifest missing")
    manifest = json.loads(archive.read("bundle_manifest.json"))["files"]
    if set(archive.namelist()) != {"bundle_manifest.json", *manifest}:
        raise IntegrityError("Archive file set mismatch")
    return manifest


def _verify_members(archive, manifest, destination=None):
    for name, entry in manifest.items():
        contents = archive.read(name)
        if len(contents) != entry["size"] or hashlib.sha256(contents).hexdigest() != entry["sha256"]:
            raise IntegrityError("Archive hash mismatch: " + name)
        if destination is not None:
            atomic(destination / name, contents)


VOLUME_MAX_BYTES = 512 * 1024 * 1024
VOLUME_MAX_COUNT = 1024


def split_bundle(dest, payload, limit, guard):
    if type(limit) is not int or not 1024 <= limit <= VOLUME_MAX_BYTES:
        raise ConfigError("Invalid backup volume size limit")
    checksum = hashlib.sha256(payload).hexdigest()
    name = "A11_v091_" + checksum + ".zip"
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        _verify_members(archive, _verified_manifest(archive))
    if len(payload) > VOLUME_MAX_BYTES or (len(payload) + limit - 1) // limit > VOLUME_MAX_COUNT:
        raise ConfigError("Too many backup volumes or bundle too large")
    pieces = []
    for index, start in enumerate(range(0, len(payload), limit), 1):
        data = payload[start:start + limit]
        filename = f"{name}.part{index:04d}"
        part = dest / filename
        checksum_part = hashlib.sha256(data).hexdigest()
        guard()
        if not part.exists():
            atomic(part, data)
        if part.is_symlink() or part.stat().st_size != len(data) or sha(part) != checksum_part:
            raise IntegrityError("Split volume pre-publication check failed")
        pieces.append({"name": filename, "size": len(data), "sha256": checksum_part})
    manifest = dest / (name + ".volumes.json")
    value = {"schema": "a11_v091_split_v1", "name": name, "size": len(payload),
             "sha256": checksum, "parts": pieces}
    guard()
    if manifest.exists():
        if manifest.is_symlink() or read(manifest) != value:
            raise IntegrityError("Existing volume manifest differs")
    else:
        save(manifest, value)
    return manifest


@contextmanager
def bundle_input(bundle):
    bundle = Path(bundle)
    if not bundle.name.endswith(".volumes.json"):
        with bundle.open("rb") as stream:
            yield stream
        return
    if bundle.is_symlink() or not bundle.is_file() or bundle.stat().st_size > 512 * 1024:
        raise IntegrityError("Invalid volume manifest file")
    record = read(bundle)
    if (not isinstance(record, dict) or record.get("schema") != "a11_v091_split_v1" or
            not isinstance(record.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", record["sha256"]) or
            record.get("name") != f'A11_v091_{record["sha256"]}.zip' or bundle.name != record["name"] + ".volumes.json" or
            type(record.get("size")) is not int or not 0 < record["size"] <= VOLUME_MAX_BYTES or
            not isinstance(record.get("parts"), list) or not 1 <= len(record["parts"]) <= VOLUME_MAX_COUNT):
        raise IntegrityError("Invalid volume manifest")
    with tempfile.TemporaryFile(mode="w+b") as stream:
        total = 0
        whole = hashlib.sha256()
        for index, part in enumerate(record["parts"], 1):
            name = f'{record["name"]}.part{index:04d}'
            if (not isinstance(part, dict) or part.get("name") != name or
                    type(part.get("size")) is not int or not 0 < part["size"] <= record["size"] - total or
                    not isinstance(part.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", part["sha256"])):
                raise IntegrityError("Invalid split volume order or size")
            path = bundle.parent / name
            if path.is_symlink() or not path.is_file() or path.stat().st_size != part["size"]:
                raise IntegrityError("Missing or truncated split volume: " + name)
            checksum = hashlib.sha256()
            remaining = part["size"]
            with path.open("rb") as source:
                while remaining:
                    chunk = source.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise IntegrityError("Truncated split volume: " + name)
                    remaining -= len(chunk)
                    checksum.update(chunk)
                    whole.update(chunk)
                    stream.write(chunk)
                if source.read(1) or checksum.hexdigest() != part["sha256"]:
                    raise IntegrityError("Split volume hash mismatch: " + name)
            total += part["size"]
        if total != record["size"] or whole.hexdigest() != record["sha256"]:
            raise IntegrityError("Reassembled backup hash mismatch")
        stream.seek(0)
        yield stream


def _bundle_hash(stream):
    stream.seek(0)
    checksum = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        checksum.update(chunk)
    return checksum.hexdigest()


def verify(bundle):
    with bundle_input(bundle) as stream, zipfile.ZipFile(stream) as archive:
        manifest = _verified_manifest(archive)
        _verify_members(archive, manifest)
        bundle_hash = _bundle_hash(stream)
    return {"status": "verified", "files": len(manifest), "bundle_sha256": bundle_hash}


def restore(bundle, fresh_root):
    fresh = Path(fresh_root)
    if fresh.exists() or fresh.is_symlink():
        raise RestoreConflict("Restore requires fresh directory")
    fresh.parent.mkdir(parents=True, exist_ok=True)
    with lock(fresh.parent / ("." + fresh.name + ".restore-lock")):
        if fresh.exists() or fresh.is_symlink():
            raise RestoreConflict("Restore requires fresh directory")
        with tempfile.TemporaryDirectory(prefix=".restore-", dir=fresh.parent) as temporary:
            stage = Path(temporary)
            with bundle_input(bundle) as stream, zipfile.ZipFile(stream) as archive:
                checksum = _bundle_hash(stream)
                manifest = _verified_manifest(archive)
                _verify_members(archive, manifest, stage)
                atomic(stage / "bundle_manifest.json", archive.read("bundle_manifest.json"))
                if _bundle_hash(stream) != checksum:
                    raise IntegrityError("Archive changed during restore")
                result = {"status": "verified", "files": len(manifest), "bundle_sha256": checksum}
            vm = VersionManager(stage / "work")
            ids = vm.list()
            for version in ids:
                vm.get(version)
            count = len(evaluations(stage / "work"))
            stage.rename(fresh)
    return dict(result, restored=True, versions=len(ids), evaluations=count)

def incremental(work, dest, *, enrollment=None):
    """Commit a delta and update the cursor only after verifying its bytes."""
    work, dest = Path(work), Path(dest)
    nonoverlap(work, dest)
    if not work.is_dir():
        raise ConfigError("Work missing")
    with destination_path(dest, enrollment) as (pinned, guard):
        return _incremental_at(work, pinned, guard)


def _incremental_at(work, dest, guard):
    cursor = dest / "incremental_cursor.json"
    with lock(dest / "incremental-lock"):
        previous = read(cursor) if cursor.exists() else None
        if previous and (previous.get("kind") != "snapshot_delta" or
                         sha(dest / rel(previous["bundle"])) != previous["sha256"]):
            raise RestoreConflict("Previous incremental checkpoint cannot be verified")
        prior = previous["inventory"] if previous else {}
        excluded = ("writer-lock", "version-lock", "refine-lock", "pending-lock")
        current = inventory(work, exclude=excluded)
        if previous and current == prior:
            return previous

        changed = {name: meta for name, meta in current.items() if prior.get(name) != meta}
        sequence = previous["sequence"] + 1 if previous else 1
        delta = {"sequence": sequence, "previous_sha256": previous["sha256"] if previous else None,
                 "changed": changed, "removed": sorted(prior.keys() - current.keys()),
                 "inventory_hash": digest(current)}
        size = sum(entry["size"] for entry in changed.values())
        if shutil.disk_usage(dest).free < 2 * size:
            raise ConfigError("Insufficient backup space")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, entry in changed.items():
                contents = (work / name).read_bytes()
                if len(contents) != entry["size"] or hashlib.sha256(contents).hexdigest() != entry["sha256"]:
                    raise RestoreConflict("Work changed during incremental capture")
                archive.writestr("work/" + name, checked_shareable(name, contents))
            archive.writestr("delta_manifest.json", json.dumps(delta, sort_keys=True))
        if current != inventory(work, exclude=excluded):
            raise RestoreConflict("Work changed during incremental capture")
        bundle = dest / f"delta_{sequence:06d}_{digest(delta)[:16]}.zip"
        guard()
        if not bundle.exists():
            atomic(bundle, buffer.getvalue())
        with zipfile.ZipFile(bundle) as archive:
            expected = {"work/" + name: entry for name, entry in changed.items()}
            if (len(archive.infolist()) != len(expected) + 1 or
                    set(archive.namelist()) != {"delta_manifest.json", *expected} or
                    json.loads(archive.read("delta_manifest.json")) != delta):
                raise IntegrityError("Incremental manifest mismatch")
            _verify_members(archive, expected)
        receipt = {"sequence": sequence, "bundle": bundle.name, "sha256": sha(bundle),
                   "status": "verified", "kind": "snapshot_delta", "inventory": current,
                   "off_machine_verified": False}
        guard()
        save(cursor, receipt)
        return receipt
