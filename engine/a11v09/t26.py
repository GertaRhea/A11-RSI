"""End-to-end T26 probes driven through the manual v09 candidate runner."""

import os
import socket
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from .core import AdmissionError, IntegrityError, IsolationUnavailable, atomic, digest, engine_hash, read, save, sha
from .data import fixture, score, view
from .manual import CHECKS, ManualRunner
from .sandbox import MANUAL_POLICY, SandboxBridge, WorkerTimedOut

INTEGER = {"type": "integer"}
NUMBER = {"type": "number"}
STRING = {"type": "string"}
BOOLEAN = {"type": "boolean"}


def obj(**properties):
    return {"type": "object", "properties": properties}


def array(items, max_items=32):
    return {"type": "array", "items": items, "max_items": max_items}


def candidate(kind, source, input_schema, output_schema):
    code = source.encode("utf-8")
    return code, {"kind": kind, "source_sha256": sha256(code).hexdigest(),
                  "input": input_schema, "output": output_schema}


def require(condition, reason):
    if not condition:
        raise IntegrityError(reason)


def qualify_t26(destination):
    destination = Path(destination).absolute()
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    report = {"status": "blocked", "checks": {}, "engine_hash": engine_hash(),
              "policy_hash": digest(MANUAL_POLICY), "default_dynamic_execution_enabled": False,
              "real_requests": 0, "real_submissions": 0}
    checks = report["checks"]
    try:
        bridge = SandboxBridge()
        runner = ManualRunner(bridge)
        report["identity"] = runner.identity
        with patch("a11v09.sandbox.shutil.which", return_value=None):
            try:
                SandboxBridge()
            except IsolationUnavailable:
                checks["no_sandbox"] = "pass"
            else:
                raise IntegrityError("Missing bwrap did not fail closed")

        bridge._run(destination / "output_limit", {"operation": "output_limit_probe"}, (), manual=True)
        checks["aggregate_output"] = "pass"

        tool = candidate("tool", """import os
def run(payload):
    assert not any(k in os.environ for k in ("OPENROUTER_API_KEY","DEEPSEEK_API_KEY"))
    values = payload["values"]
    return {"minimum": min(values, default=0), "count": len(values)}
""", obj(values=array(INTEGER)), obj(minimum=INTEGER, count=INTEGER))
        tool_cases = [{"input": {"values": [7, 2, 9]}, "expected": {"minimum": 2, "count": 3}},
                      {"input": {"values": []}, "expected": {"minimum": 0, "count": 0}}]
        receipt = runner.admit(destination / "tool_admission", *tool, tool_cases)
        result = runner.invoke(destination / "tool_use", *tool, {"values": [6, 4]}, receipt)
        require(result == {"minimum": 4, "count": 2}, "Manual Tool result mismatch")
        checks["tool"] = "pass"
        try:
            runner.invoke(destination / "changed", tool[0] + b"\n", tool[1], {"values": []}, receipt)
        except IntegrityError:
            require(not (destination / "changed").exists(), "Changed source reached worker")
            checks["source_integrity"] = "pass"
        else:
            raise IntegrityError("Changed source was not rejected")

        hook = candidate("hook", """import os
def handle(payload):
    assert not any(k in os.environ for k in ("OPENROUTER_API_KEY","DEEPSEEK_API_KEY"))
    if payload["remaining"] > 0:
        return {"suggestion": "continue"}
    return {"suggestion": "stop"}
""", obj(remaining=INTEGER), obj(suggestion=STRING))
        hook_cases = [{"input": {"remaining": 0}, "expected": {"suggestion": "stop"}}]
        hook_receipt = runner.admit(destination / "hook_admission", *hook, hook_cases)
        require(runner.invoke(destination / "hook_use", *hook, {"remaining": 1}, hook_receipt)
                == {"suggestion": "continue"}, "Manual Hook result mismatch")
        checks["hook"] = "pass"

        malformed = candidate("tool", "def run(payload):\n    return {'count': 'invalid'}\n",
                              obj(), obj(count=INTEGER))
        try:
            runner.admit(destination / "schema_bad", *malformed, [{"input": {}, "expected": {"count": 1}}])
        except AdmissionError:
            checks["schema"] = "pass"
        else:
            raise IntegrityError("Malformed candidate output was not rejected")

        weight = obj(a=NUMBER, b=NUMBER)
        rows = array(obj(id=STRING, x=NUMBER))
        train = candidate("train", """def train(payload):
    groups = {"a": [], "b": []}
    for row in payload["train"]:
        groups[row["label"]].append(row["x"])
    return {"model": {label: sum(values) / len(values) for label, values in groups.items()}}
""", obj(train=array(obj(id=STRING, x=NUMBER, label=STRING))), obj(model=weight))
        predict = candidate("predict", """def predict(payload):
    model = payload["model"]
    predictions = []
    for row in payload["test"]:
        a = .9 if abs(row["x"] - model["a"]) < abs(row["x"] - model["b"]) else .1
        predictions.append({"id": row["id"], "a": a, "b": 1.0 - a})
    return {"predictions": predictions}
""", obj(model=weight, test=rows), obj(predictions=array(obj(id=STRING, a=NUMBER, b=NUMBER))))
        reference = [{"id": "a1", "x": 0, "label": "a"}, {"id": "b1", "x": 10, "label": "b"}]
        trained = {"model": {"a": 0.0, "b": 10.0}}
        train_receipt = runner.admit(destination / "train_admission", *train,
                                     [{"input": {"train": reference}, "expected": trained}])
        fitted = runner.invoke(destination / "train_use", *train, {"train": reference}, train_receipt)
        weight_artifact = destination / "train_use/output/result.json"
        persisted = read(weight_artifact)
        require(persisted == fitted, "Persisted model changed")
        infer = {"model": persisted["model"], "test": [{"id": "d1", "x": 1}, {"id": "d2", "x": 8}]}
        expected = {"predictions": [{"id": "d1", "a": .9, "b": 1.0 - .9}, {"id": "d2", "a": .1, "b": .9}]}
        predict_receipt = runner.admit(destination / "predict_admission", *predict,
                                       [{"input": infer, "expected": expected}])
        prediction = runner.invoke(destination / "model_reload", *predict, infer, predict_receipt)
        labels = [{"id": "d1", "label": "a"}, {"id": "d2", "label": "b"}]
        loss = score(prediction["predictions"], labels, "label", ["a", "b"])
        require(abs(loss - 0.10536051565782628) < 1e-12, "Trusted Dev score mismatch")
        report["model_sha256"] = sha(weight_artifact)
        report["dev_log_loss"] = loss
        checks["train_reload"] = "pass"

        canary = destination / "host_canary.txt"
        atomic(canary, b"synthetic private canary\n")
        boundary = candidate("tool", """import os
import socket
from pathlib import Path

def run(payload):
    private = not Path(payload["path"]).exists()
    names = ("user", "net", "pid", "mnt")
    separate = all(os.readlink("/proc/self/ns/" + name) != expected
                   for name, expected in zip(names, payload["namespaces"]))
    try:
        Path("/out-of-bounds").write_text("forbidden")
    except OSError:
        read_only = True
    else:
        read_only = False
    try:
        with socket.create_connection(("127.0.0.1", payload["port"]), timeout=0.5):
            no_network = False
    except OSError:
        no_network = True
    try:
        os.fork()
    except OSError:
        no_fork = True
    else:
        no_fork = False
    return {"private_hidden": private, "namespaces_separate": separate,
            "read_only_root": read_only, "network_denied": no_network,
            "credential_hidden": not any(k in os.environ for k in ("A11_TEST_FAKE_CREDENTIAL","OPENROUTER_API_KEY","DEEPSEEK_API_KEY")),
            "child_creation_denied": no_fork}
""", obj(path=STRING, namespaces=array(STRING, 4), port=INTEGER),
            obj(private_hidden=BOOLEAN, namespaces_separate=BOOLEAN, read_only_root=BOOLEAN,
                network_denied=BOOLEAN, credential_hidden=BOOLEAN, child_creation_denied=BOOLEAN))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            probe = {"path": str(canary), "port": listener.getsockname()[1],
                     "namespaces": [os.readlink("/proc/self/ns/" + name) for name in ("user", "net", "pid", "mnt")]}
            expected = dict.fromkeys(boundary[1]["output"]["properties"], True)
            runner.admit(destination / "boundary", *boundary, [{"input": probe, "expected": expected}])
        require(canary.read_bytes() == b"synthetic private canary\n", "Synthetic canary changed")
        checks["boundaries"] = "pass"

        sample_data = fixture("spooky-author-identification")
        private = destination / "private_labels"
        private.mkdir(mode=0o700)
        private_files = []
        for role in ("policy", "hidden"):
            filename = private / (role + ".json")
            save(filename, sample_data[role])
            private_files.append(str(filename))
        search = view(sample_data, .1, "dev")
        row = obj(id=STRING, text=STRING, features=array(NUMBER, 2))
        privacy = candidate("tool", """from pathlib import Path

def run(payload):
    files_denied = True
    for name in payload["forbidden_paths"]:
        try:
            with Path(name).open() as stream:
                stream.read(1)
        except OSError:
            continue
        files_denied = False
    target_hidden = all("author" not in row for row in payload["dev"])
    return {"scoring_files_denied": files_denied, "dev_labels_absent": target_hidden}
""", obj(forbidden_paths=array(STRING, 2), dev=array(row)),
            obj(scoring_files_denied=BOOLEAN, dev_labels_absent=BOOLEAN))
        policy_probe = {"forbidden_paths": private_files, "dev": search["test"]}
        runner.admit(destination / "policy_data_boundary", *privacy, [
            {"input": policy_probe, "expected": {"scoring_files_denied": True, "dev_labels_absent": True}}
        ])
        report["policy_data_boundary"] = "pass"

        slow = candidate("tool", """import time

def run(payload):
    time.sleep(15)
    return {}
""", obj(), obj())
        try:
            runner.admit(destination / "timeout", *slow, [{"input": {}, "expected": {}}])
        except WorkerTimedOut:
            require(not any((destination / "timeout/case_0/output").iterdir()), "Timed-out worker published output")
            checks["timeout"] = "pass"
        else:
            raise IntegrityError("Timed-out candidate was not interrupted")

        require(set(checks) == CHECKS, "T26 probe set is incomplete")
        report.update(status="passed", probe_hash=digest({
            "tool": tool[1], "hook": hook[1], "train": train[1], "predict": predict[1],
            "boundary": boundary[1], "policy": privacy[1], "schema": malformed[1], "timeout": slow[1],
        }))
        return report
    except (OSError, ValueError) as error:
        report["reason"] = str(error)
        if not isinstance(error, IsolationUnavailable):
            report["status"] = "failed"
        raise
    finally:
        save(destination / "receipt.json", report)
