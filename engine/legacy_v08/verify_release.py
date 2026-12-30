"""Check the SHA-256 of all files delivered in the v08 release."""
import hashlib
import json
from pathlib import Path


def sha(path):
    checksum = hashlib.sha256()
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            checksum.update(block)
    return checksum.hexdigest()


def verify(root):
    manifest = json.loads((root / 'MANIFEST.json').read_text(encoding='utf-8'))
    if manifest['version'] != 'memory-v08':
        raise ValueError('Incorrect release version')
    for name, digest in manifest['sha256'].items():
        path = root / name
        if (not path.resolve().is_relative_to(root.resolve()) or path.is_symlink()
                or not path.is_file() or sha(path) != digest):
            raise ValueError(f'Release file checksum mismatch: {name}')
    return len(manifest['sha256'])


if __name__ == '__main__':
    print(f'v08 SHA-256 verified for {verify(Path(__file__).resolve().parent)} files')
