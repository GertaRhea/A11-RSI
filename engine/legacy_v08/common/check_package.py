import hashlib
import json
from pathlib import Path

root=Path(__file__).resolve().parent.parent
manifest=json.loads((root/'MANIFEST.json').read_text(encoding='utf-8'))
for name,expected in manifest['sha256'].items():
    path=root/name
    if not path.is_file() or path.is_symlink():
        raise SystemExit('Missing or linked package file: '+name)
    if hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
        raise SystemExit('Package file changed: '+name)
print('Package hashes verified. No model requests made.')
