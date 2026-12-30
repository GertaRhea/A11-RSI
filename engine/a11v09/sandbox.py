"""Bwrap bridge with separate fixture and bounded manual launch policies."""

from pathlib import Path
import json
from contextlib import nullcontext
import os
import shutil
import signal
import stat
import subprocess
import sys
from hashlib import sha256

from .core import (
    IntegrityError, IsolationUnavailable, atomic, digest, engine_hash, read, redact, reject_private, save, sha,
)
from .data import fixture, score, view
from .sandbox_filter import DENIED, LIBRARY, candidate_filter
from .harness import create_template, fixture_extensions, known_fixture, validate

SYSTEM = ("/usr", "/bin", "/lib", "/lib64", "/etc/ld.so.cache")
PYTHON = "/usr/bin/python3"
MANUAL_MOUNTS = (
    ("/usr/bin/python3.10", "/usr/bin/python3"),
    ("/usr/lib/python3.10", "/usr/lib/python3.10"),
    ("/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu"),
    ("/lib64/ld-linux-x86-64.so.2", "/lib64/ld-linux-x86-64.so.2"),
)
POLICY = {"timeout_seconds": 10, "cpu_seconds": 5, "address_space_bytes": 128 * 1024**2,
          "file_bytes": 65536, "total_artifact_bytes": 65536, "max_artifacts": 2,
          "system_mounts": list(SYSTEM), "python": PYTHON, "qualification_fixtures_only": True}
MANUAL_POLICY = dict(POLICY, qualification_fixtures_only=False,
                     system_mounts=[list(pair) for pair in MANUAL_MOUNTS],
                     seccomp_denied=list(DENIED), timeout_seconds=2)
BOOTSTRAP = """
import resource, runpy, sys
resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
resource.setrlimit(resource.RLIMIT_AS, (128 * 1024**2,) * 2)
resource.setrlimit(resource.RLIMIT_FSIZE, (65536,) * 2)
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
sys.path.insert(0, "/trusted")
runpy.run_module("a11v09.sandbox_worker", run_name="__main__")
"""


class WorkerTimedOut(IsolationUnavailable):
    pass


class WorkerFailed(IntegrityError):
    pass


def manual_fingerprint():
    binary = shutil.which("bwrap", path="/usr/bin:/bin")
    if not binary:
        raise IsolationUnavailable("Linux bwrap is required")
    machine = Path("/etc/machine-id").read_text().strip()
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    return digest({"host": digest([machine, boot]), "kernel": os.uname().release,
                   "bwrap": sha(binary), "python": sha(MANUAL_MOUNTS[0][0]),
                   "libseccomp": sha(LIBRARY), "engine": engine_hash(), "policy": MANUAL_POLICY})


def unique_members(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise IntegrityError("Duplicate artifact member")
    return result


def scrub_diagnostics(log):
    original = log.read_bytes()
    redacted = redact(original.decode("utf-8", errors="replace")).encode("utf-8")
    clipped = redacted[:POLICY["file_bytes"]].decode("utf-8", errors="ignore").encode("utf-8")
    if clipped != original:
        atomic(log, clipped)


def collect_output(output, expected):
    if output.is_symlink() or {item.name for item in output.iterdir()} != set(expected):
        raise IntegrityError("Unexpected sandbox artifact set")
    total = 0
    for name in expected:
        item = output / name
        info = item.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                info.st_size > POLICY["file_bytes"]):
            raise IntegrityError("Unsafe sandbox artifact: " + name)
        total += info.st_size
    if total > POLICY["total_artifact_bytes"]:
        raise IntegrityError("Sandbox aggregate artifact size limit")


class SandboxBridge:
    """Launch one bounded Linux worker without an inherited host environment."""

    def __init__(self):
        self.binary = shutil.which("bwrap", path="/usr/bin:/bin")
        if sys.platform != "linux" or not self.binary or not Path(PYTHON).is_file():
            raise IsolationUnavailable("Linux bwrap and /usr/bin/python3 required")

    def _run(self, root, request, expected, *, extension=None, model=None, manual=False, log_limit=None):
        root.mkdir(mode=0o700)
        output = root / "output"
        output.mkdir(mode=0o700)
        engine = root / "trusted" / "a11v09"
        engine.mkdir(parents=True)
        modules = ("__init__.py", "core.py", "data.py", "sandbox_worker.py")
        for name in modules:
            shutil.copyfile(Path(__file__).with_name(name), engine / name)
        manifest = root / "request.json"
        save(manifest, request)
        command = [self.binary, "--unshare-all", "--die-with-parent", "--new-session",
                   "--clearenv", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
                   "--remount-ro", "/tmp", "--chdir", "/tmp", "--setenv", "HOME", "/tmp",
                   "--setenv", "PATH", "/usr/bin:/bin"]
        if manual:
            command.extend(("--unshare-user", "--unshare-pid", "--unshare-net", "--cap-drop", "ALL"))
            for host, guest in MANUAL_MOUNTS:
                if not Path(host).exists():
                    raise IsolationUnavailable(f"Missing manual runtime mount: {host}")
                command.extend(("--ro-bind", host, guest))
        else:
            for system in SYSTEM:
                if Path(system).exists():
                    command.extend(("--ro-bind", system, system))
        command.extend(("--ro-bind", str(engine.parent), "/trusted",
                        "--ro-bind", str(manifest), "/request.json"))
        if extension is not None:
            entry = root / "extension.py"
            atomic(entry, extension)
            command.extend(("--ro-bind", str(entry), "/extension.py"))
        if model is not None:
            entry = root / "model.json"
            atomic(entry, model)
            command.extend(("--ro-bind", str(entry), "/model.json"))
        runtime = ("--remount-ro", "/", PYTHON, "-I", "-B", "-S", "-c", BOOTSTRAP)
        timeout = MANUAL_POLICY["timeout_seconds"] if manual else POLICY["timeout_seconds"]
        log = root / "worker.log"
        envelope = root / "worker.json"
        with (candidate_filter() if manual else nullcontext()) as rules, \
                log.open("xb") as stderr, envelope.open("xb") as stdout:
            filter_args = ("--seccomp", str(rules)) if rules is not None else ()
            import uuid
            worker_env = {"PATH": "/usr/bin:/bin", "A11_TEST_FAKE_CREDENTIAL": "synthetic-canary",
                          "OPENROUTER_API_KEY": uuid.uuid4().hex, "DEEPSEEK_API_KEY": uuid.uuid4().hex}
            worker = subprocess.Popen([*command, *filter_args, *runtime], env=worker_env,
                                      pass_fds=(rules,) if rules is not None else (),
                                      stdin=subprocess.DEVNULL, stdout=stdout,
                                      stderr=stderr, start_new_session=True)
            try:
                status = worker.wait(timeout=timeout)
            except BaseException as error:
                try:
                    os.killpg(worker.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                worker.wait()
                scrub_diagnostics(log)
                atomic(envelope, b"Uncommitted worker output discarded.\n")
                if isinstance(error, subprocess.TimeoutExpired):
                    raise WorkerTimedOut(f"Sandbox worker timed out; see {log}") from error
                raise
        scrub_diagnostics(log)
        if max(envelope.stat().st_size, log.stat().st_size) > POLICY["file_bytes"]:
            raise IntegrityError("Worker stream size limit")
        if request["operation"] == "output_limit_probe":
            if status == 0 or envelope.stat().st_size != POLICY["file_bytes"] or "File too large" not in log.read_text(encoding="utf-8"):
                raise IntegrityError("Sandbox output limit probe did not observe a capped write")
            return output
        if status:
            candidate_output = envelope.stat().st_size
            atomic(envelope, b"Uncommitted worker output discarded.\n")
            if manual and candidate_output:
                raise WorkerFailed(f"Candidate worker exited {status}; see {log}")
            raise IsolationUnavailable(f"Sandbox worker exited {status}; see {log}")
        if log_limit is not None and log.stat().st_size > log_limit:
            raise IntegrityError("Candidate log exceeds its admitted limit")
        try:
            artifacts = json.loads(envelope.read_text(encoding="utf-8"), object_pairs_hook=unique_members)
        except (ValueError, UnicodeError) as error:
            atomic(envelope, b"Invalid worker output discarded.\n")
            raise IntegrityError("Invalid artifact envelope") from error
        try:
            reject_private(artifacts)
        except IntegrityError:
            atomic(envelope, b"Sensitive worker output blocked.\n")
            raise
        if not isinstance(artifacts, dict) or set(artifacts) != set(expected):
            raise IntegrityError("Unexpected artifact envelope")
        encoded = {name: json.dumps(artifacts[name], sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False, allow_nan=False).encode() for name in expected}
        if sum(map(len, encoded.values())) > POLICY["total_artifact_bytes"]:
            raise IntegrityError("Sandbox aggregate artifact size limit")
        for name, contents in encoded.items():
            atomic(output / name, contents)
        collect_output(output, expected)
        return output


def qualify(destination):
    """Run the v09 Tool, Hook and trusted weight round trip with synthetic inputs."""
    destination = Path(destination).absolute()
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    receipt = {"engine_hash": engine_hash(), "policy_hash": digest(POLICY), "checks": {},
               "status": "blocked", "dynamic_execution_enabled": False,
               "real_requests": 0, "real_submissions": 0}
    try:
        bridge = SandboxBridge()
        bridge._run(destination / "output_limit", {"operation": "output_limit_probe"}, ())
        receipt["checks"]["aggregate_output"] = {"status": "pass",
                                                   "artifact_bytes_max": POLICY["total_artifact_bytes"],
                                                   "stderr_bytes_max": POLICY["file_bytes"]}
        sample = destination / "fixture_harness"
        create_template(sample)
        fixture_extensions(sample)
        _, specs = validate(sample)
        for spec in sorted(specs, key=lambda item: item["kind"]):
            kind = {"hooks": "hook", "tools": "tool"}[spec["kind"]]
            path = sample / spec["kind"] / spec["code"]
            if not known_fixture(sample, spec):
                raise IntegrityError("Unapproved qualification source")
            extension = path.read_bytes()
            if sha256(extension).hexdigest() != spec["sha256"]:
                raise IntegrityError("Qualification source changed")
            result = bridge._run(destination / kind, {"operation": kind, "payload": {"columns": 3}},
                                 ("result.json",), extension=extension)
            expected = {"columns": 3} if kind == "tool" else {"tool": "summary"}
            if read(result / "result.json") != expected:
                raise IntegrityError("Qualification schema mismatch: " + kind)
            receipt["checks"][kind] = {"status": "pass", "source_sha256": spec["sha256"],
                                      "result_sha256": sha(result / "result.json")}

        task = "spooky-author-identification"
        data = fixture(task)
        dataset = view(data, .1, "dev")
        training = bridge._run(destination / "train", {"operation": "train", "view": dataset},
                               ("model.json", "result.json"))
        predictions = read(training / "result.json")
        dev_score = score(predictions, data["dev"], data["label"], data["classes"])
        model_path = training / "model.json"
        weight_bytes = model_path.read_bytes()
        reload = bridge._run(destination / "reload", {"operation": "reload", "test": dataset["test"]},
                             ("result.json",), model=weight_bytes)
        if predictions != read(reload / "result.json"):
            raise IntegrityError("Isolated weight replay differed")
        receipt["checks"]["weight_roundtrip"] = {
            "status": "pass", "fixture_hash": digest(dataset), "model_sha256": sha(model_path),
            "prediction_sha256": sha(training / "result.json"), "dev_log_loss": dev_score,
        }
        receipt["status"] = "qualified_fixtures_only"
        return receipt
    except (ValueError, OSError) as error:
        receipt["reason"] = str(error)
        raise
    finally:
        save(destination / "receipt.json", receipt)
