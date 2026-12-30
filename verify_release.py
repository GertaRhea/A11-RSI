import json,hashlib,sys
from pathlib import Path
root=Path(__file__).resolve().parent
m=json.loads((root/'RELEASE_MANIFEST.json').read_text(encoding='utf-8'))
def sha(path):
 h=hashlib.sha256()
 with path.open('rb') as f:
  for s in iter(lambda:f.read(1024*1024),b''):h.update(s)
 return h.hexdigest()
for name,row in m['files'].items():
 p=root/name
 if not p.resolve().is_relative_to(root) or p.is_symlink() or not p.is_file() or p.stat().st_size!=row['size'] or sha(p)!=row['sha256']:raise SystemExit('Release verification failed: '+name)
print(json.dumps({'status':'verified','schema':m['schema'],'files':len(m['files']),'engine_hash':m['engine_hash']}))
