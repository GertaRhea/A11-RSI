"""Mounted backup destinations, pinned to the enrolled medium for a write."""
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .core import ConfigError, RestoreConflict, read, save

MARKER = ".a11-v091-volume.json"


def mount_identity(path):
    if os.name != "posix" or not Path("/proc/self/mountinfo").is_file():
        raise ConfigError("Mounted backup enrollment requires Linux mountinfo")
    matches = []
    for row in Path("/proc/self/mountinfo").read_text().splitlines():
        fields = row.split(" ")
        target = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
        if target == str(path):
            matches.append((fields[0], fields[2]))
    if not matches:
        raise RestoreConflict("Enrolled backup mount is unavailable")
    return matches[-1]


def enroll(mount, record_path):
    target = Path(mount).resolve(strict=True)
    record_path = Path(record_path).absolute()
    if record_path.exists() or record_path.is_symlink():
        raise RestoreConflict("Backup enrollment record already exists")
    if record_path.resolve().is_relative_to(target):
        raise ConfigError("Keep the enrollment record outside the backup medium")
    identity = mount_identity(target)
    fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        original = os.fstat(fd)
        current = target.stat()
        if ((original.st_dev, original.st_ino) != (current.st_dev, current.st_ino) or
                mount_identity(target) != identity):
            raise RestoreConflict("Backup medium changed during enrollment")
        marker = Path(f"/proc/self/fd/{fd}") / MARKER
        if marker.is_symlink():
            raise RestoreConflict("Backup volume marker must be a regular file")
        if marker.exists():
            data = read(marker)
            if set(data) != {"volume_id"} or not re.fullmatch(r"[0-9a-f]{32}", str(data["volume_id"])):
                raise RestoreConflict("Invalid backup volume marker")
        else:
            data = {"volume_id": uuid4().hex}
            marker_fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(marker_fd, "w", encoding="utf-8") as stream:
                stream.write('{"volume_id":"' + data["volume_id"] + '"}\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(fd)
        if mount_identity(target) != identity or read(marker) != data:
            raise RestoreConflict("Backup medium changed during enrollment")
    finally:
        os.close(fd)
    record = {"root": str(target), **data}
    save(record_path, record)
    return record


@contextmanager
def destination_path(dest, enrollment=None):
    dest = Path(dest).absolute()
    if enrollment is None:
        dest.mkdir(parents=True, exist_ok=True)
        yield dest, lambda: None
        return

    config = read(enrollment)
    if set(config) != {"root", "volume_id"}:
        raise ConfigError("Invalid backup enrollment")
    root = Path(config["root"])
    identity = mount_identity(root)
    if not dest.is_relative_to(root) or dest.resolve() != dest:
        raise ConfigError("Destination must be an ordinary directory under the enrolled mount")
    try:
        fd = os.open(dest, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        raise RestoreConflict("Enrolled backup destination is unavailable") from error
    try:
        pinned = Path(f"/proc/self/fd/{fd}")
        pinned_stat = os.fstat(fd)

        def guard():
            if mount_identity(root) != identity:
                raise RestoreConflict("Backup medium changed during publication")
            try:
                live = dest.stat()
                marker = root / MARKER
                marker_stat = marker.lstat()
                if (not stat.S_ISREG(marker_stat.st_mode) or marker_stat.st_nlink != 1 or
                        read(marker) != {"volume_id": config["volume_id"]} or
                        (live.st_dev, live.st_ino) != (pinned_stat.st_dev, pinned_stat.st_ino) or
                        live.st_dev != root.stat().st_dev):
                    raise RestoreConflict("Backup medium identity changed")
            except OSError as error:
                raise RestoreConflict("Enrolled backup destination is unavailable") from error

        guard()
        yield pinned, guard
    finally:
        os.close(fd)
