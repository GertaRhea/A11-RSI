"""Construct the Linux syscall filter used by the manual candidate sandbox."""
import ctypes
import errno
import platform
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .core import IsolationUnavailable

LIBRARY = Path("/lib/x86_64-linux-gnu/libseccomp.so.2")
ALLOW = 0x7FFF0000
DENY = 0x00050000 | errno.EPERM
DENIED = (
    "socket", "socketpair", "connect", "bind", "listen", "accept", "accept4",
    "clone", "clone3", "fork", "vfork", "unshare", "setns",
    "mount", "umount2", "pivot_root", "open_tree", "move_mount", "mount_setattr",
    "fsopen", "fsconfig", "fsmount", "fspick", "chroot",
    "ptrace", "process_vm_readv", "process_vm_writev", "pidfd_getfd",
    "bpf", "perf_event_open", "io_uring_setup", "io_uring_enter", "io_uring_register",
    "keyctl", "add_key", "request_key", "userfaultfd", "open_by_handle_at",
)


@contextmanager
def candidate_filter():
    if platform.machine() != "x86_64" or not LIBRARY.is_file():
        raise IsolationUnavailable("The manual worker requires Linux x86-64 libseccomp")
    lib = ctypes.CDLL(str(LIBRARY))
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_syscall_resolve_name.restype = ctypes.c_int
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_rule_add.restype = ctypes.c_int
    lib.seccomp_export_bpf.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.seccomp_export_bpf.restype = ctypes.c_int

    context = lib.seccomp_init(ALLOW)
    if not context:
        raise IsolationUnavailable("Unable to initialize the candidate syscall filter")
    with tempfile.TemporaryFile() as rules:
        try:
            for name in DENIED:
                call = lib.seccomp_syscall_resolve_name(name.encode("ascii"))
                if lib.seccomp_rule_add(context, DENY, call, 0) != 0:
                    raise IsolationUnavailable("Unable to enforce candidate syscall filter: " + name)
            if lib.seccomp_export_bpf(context, rules.fileno()) != 0:
                raise IsolationUnavailable("Unable to export the candidate syscall filter")
        finally:
            lib.seccomp_release(context)
        rules.seek(0)
        yield rules.fileno()
