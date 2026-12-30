"""Supervise one trusted v09 qualification inside a transient user service."""

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

from .core import IntegrityError, save, sha

BUDGET_USEC = 6_000_000
INTERVAL_SECONDS = .025
DEADLINE_SECONDS = 35


def cpu_usage(group):
    counters = dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())
    return int(counters["usage_usec"])


def current_group():
    control = Path("/proc/self/cgroup").read_text()
    entry = next((line[3:] for line in control.splitlines() if line.startswith("0::")), "")
    group = Path("/sys/fs/cgroup") / entry.lstrip("/")
    if not entry or not group.name.startswith("a11-v091-v09-") or not group.name.endswith(".service"):
        raise IntegrityError("Dedicated v09 transient unit required")
    if ((group / "memory.max").read_text().strip(), (group / "memory.swap.max").read_text().strip(),
            (group / "pids.max").read_text().strip()) != ("268435456", "0", "16"):
        raise IntegrityError("Required cgroup memory and process limits are missing")
    return group


def require_supervisor():
    current_group()
    if os.environ.get("A11_V09_SUPERVISOR_PID") != str(os.getppid()):
        raise IntegrityError("Manual execution requires the dedicated CPU budget supervisor")


def supervise(destination, mode="sandbox-qualify", arguments=()):
    destination = Path(destination).absolute()
    group = current_group()
    start = cpu_usage(group)
    deadline = time.monotonic() + DEADLINE_SECONDS
    child_env = {"HOME": str(destination), "PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8",
                 "A11_V09_SUPERVISOR_PID": str(os.getpid())}
    worker = subprocess.Popen([sys.executable, "-B", "-m", "a11v09.cli", mode,
                               "--offline", "--dest", str(destination / "qualification"), *arguments],
                              stdin=subprocess.DEVNULL, env=child_env)
    while True:
        status = worker.poll()
        used = cpu_usage(group) - start
        if used >= BUDGET_USEC:
            result, exit_code = "cpu_budget_exhausted", 2
            break
        if time.monotonic() >= deadline:
            result, exit_code = "wall_budget_exhausted", 2
            break
        if status is not None:
            result, exit_code = ("pass", 0) if status == 0 else ("qualification_failed", status)
            break
        time.sleep(INTERVAL_SECONDS)
    qualification = destination / "qualification/receipt.json"
    save(destination / "cpu_budget_receipt.json", {
        "mode": mode, "qualification_sha256": sha(qualification) if qualification.is_file() else None,
        "status": result, "budget_usec": BUDGET_USEC, "observed_usec": used,
        "poll_interval_ms": int(INTERVAL_SECONDS * 1000), "cpu_max_available": (group / "cpu.max").exists(),
        "dynamic_execution_enabled": False,
    })
    # systemd KillMode=control-group stops surviving descendants when this main process exits.
    print(f"CPU budget: {result}, {used} / {BUDGET_USEC} µs", flush=True)
    return exit_code


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--mode", choices=("sandbox-qualify", "sandbox-t26", "sandbox-manual-run", "sandbox-weight-qualify"),
                        default="sandbox-qualify")
    parser.add_argument("--source")
    parser.add_argument("--spec")
    parser.add_argument("--fixtures")
    parser.add_argument("--payload")
    parser.add_argument("--qualification")
    parser.add_argument("--weights")
    args = parser.parse_args()
    options = ("source", "spec", "fixtures", "payload", "qualification", "weights")
    arguments = [item for name in options if getattr(args, name) is not None
                 for item in ("--" + name, getattr(args, name))]
    try:
        raise SystemExit(supervise(args.dest, args.mode, arguments))
    except (OSError, ValueError) as error:
        print(f"CPU budget blocked: {error}", file=sys.stderr)
        raise SystemExit(2)
