import hashlib
import json
import os
import shutil
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from common.io_utils import read, sha


def utc():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    value = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
        if os.name != 'nt':
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        temporary.unlink(missing_ok=True)


def save(path, value):
    atomic(path, (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode())


def file_at(root, name):
    root = Path(root)
    path = root / name
    if (Path(name).is_absolute() or '..' in Path(name).parts or not path.is_file()
            or any(part.is_symlink() for part in (path, *path.parents) if part != root.parent)
            or not path.resolve().is_relative_to(root.resolve())):
        raise ValueError(f'Missing or unsafe file: {path}')
    return path


def copy_verified(source, dest):
    expected = sha(source)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        fd, name = tempfile.mkstemp(dir=dest.parent)
        temporary = Path(name)
        try:
            with os.fdopen(fd, 'wb') as handle, source.open('rb') as original:
                shutil.copyfileobj(original, handle)
                handle.flush()
                os.fsync(handle.fileno())
            if sha(temporary) != expected:
                raise ValueError(f'Source changed during copy: {source}')
            if not dest.exists():
                temporary.replace(dest)
        finally:
            temporary.unlink(missing_ok=True)
    if sha(dest) != expected:
        raise ValueError(f'File hash mismatch: {dest}')
    return expected


@contextmanager
def lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError(f'An active process holds {path}') from error
        yield


def finite_score(value):
    import math
    return type(value) in (int, float) and math.isfinite(value)
