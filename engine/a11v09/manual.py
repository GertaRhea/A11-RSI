"""Contracts, admission receipts, and manual sandbox execution for v09.1."""
import ast
import math
import os
import stat
from hashlib import sha256
from pathlib import Path

from .core import AdmissionError, IntegrityError, IsolationUnavailable, checked_shareable, digest, engine_hash, read, reject_private, save, sha
from .sandbox import MANUAL_POLICY, SandboxBridge, manual_fingerprint

ENTRIES = {"tool": "run", "hook": "handle", "train": "train", "predict": "predict", "policy": "run"}
SCALARS = {"integer": int, "number": (float, int), "string": str,
           "boolean": bool, "null": type(None)}
CHECKS = frozenset({"tool", "hook", "train_reload", "boundaries", "timeout",
                    "schema", "source_integrity", "no_sandbox", "aggregate_output"})


def check_schema(schema, depth=0):
    if depth > 10 or not isinstance(schema, dict):
        raise AdmissionError("Invalid schema depth or type")
    kind = schema.get("type")
    if kind == "object":
        children = schema.get("properties")
        if set(schema) != {"type", "properties"} or not isinstance(children, dict):
            raise AdmissionError("Object schemas must declare their exact property set")
        for child in children.values():
            check_schema(child, depth + 1)
    elif kind == "array":
        if set(schema) != {"type", "items", "max_items"} or type(schema["max_items"]) is not int or not 0 <= schema["max_items"] <= 1024:
            raise AdmissionError("Array schemas require a bounded item count")
        check_schema(schema["items"], depth + 1)
    elif not isinstance(kind, str) or kind not in SCALARS or set(schema) != {"type"}:
        raise AdmissionError("Unsupported schema")


def check_value(value, schema):
    kind = schema["type"]
    if kind == "object":
        children = schema["properties"]
        if type(value) is not dict or set(value) != set(children):
            raise AdmissionError("Object does not match declared properties")
        for name, child in children.items():
            check_value(value[name], child)
    elif kind == "array":
        if type(value) is not list or len(value) > schema["max_items"]:
            raise AdmissionError("Array does not match declared size")
        for item in value:
            check_value(item, schema["items"])
    else:
        types = SCALARS[kind]
        if type(value) not in (types if isinstance(types, tuple) else (types,)):
            raise AdmissionError("Value does not match declared type: " + kind)
        if type(value) is float and not math.isfinite(value):
            raise AdmissionError("Non-finite value")
        if kind == "string" and len(value) > 8192:
            raise AdmissionError("String exceeds the candidate schema limit")


def read_source(path):
    path = Path(path)
    stamp = path.lstat()
    if path.suffix != ".py" or not stat.S_ISREG(stamp.st_mode) or stamp.st_nlink != 1 or not 0 < stamp.st_size <= 32768:
        raise AdmissionError("Candidate source must be one ordinary Python file of at most 32 KiB")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as source:
        current = os.fstat(source.fileno())
        if ((stamp.st_dev, stamp.st_ino) != (current.st_dev, current.st_ino) or
                not stat.S_ISREG(current.st_mode) or current.st_nlink != 1):
            raise AdmissionError("Candidate source changed during capture")
        contents = source.read(32769)
    if len(contents) != stamp.st_size:
        raise AdmissionError("Candidate source changed during capture")
    return contents


def verify_candidate(code, contract):
    if (not isinstance(contract, dict) or set(contract) != {"kind", "input", "output", "source_sha256"}
            or not isinstance(contract["kind"], str) or contract["kind"] not in ENTRIES):
        raise AdmissionError("Unsupported candidate contract")
    if sha256(code).hexdigest() != contract["source_sha256"]:
        raise IntegrityError("Candidate source hash changed")
    for direction in ("input", "output"):
        check_schema(contract[direction])
        if contract[direction]["type"] != "object":
            raise AdmissionError("Top-level input and output must be JSON objects")
    checked_shareable('candidate.py', code)
    entry = ENTRIES[contract["kind"]]
    try:
        syntax = ast.parse(code)
    except SyntaxError as error:
        raise AdmissionError(f"Candidate syntax error at line {error.lineno}") from error
    candidates = [node for node in syntax.body if isinstance(node, ast.FunctionDef) and node.name == entry]
    if len(candidates) != 1:
        raise AdmissionError("Candidate must define exactly one declared entry point")
    args = candidates[0].args
    if len(args.args) + len(args.posonlyargs) != 1 or args.kwonlyargs or args.vararg or args.kwarg:
        raise AdmissionError("Candidate entry must accept one payload")
    return entry


class ManualRunner:
    def __init__(self, bridge):
        # The supervisor owns the unit lifetime and kills the unit if the budget is exhausted.
        from .cpu_budget import require_supervisor
        require_supervisor()
        self.bridge = bridge
        self.identity = manual_fingerprint()

    def _invoke(self, directory, code, contract, payload):
        entry = verify_candidate(code, contract)
        check_value(payload, contract["input"])
        reject_private(payload)
        if len(repr(payload).encode()) > 65536:
            raise AdmissionError("Payload exceeds 64 KiB")
        output = self.bridge._run(directory, {"operation": "manual", "entry": entry, "payload": payload},
                                  ("result.json",), extension=code, manual=True)
        result = read(output / "result.json")
        check_value(result, contract["output"])
        return result

    def admit(self, directory, code, contract, cases):
        directory.mkdir(mode=0o700)
        receipt = {"status": "rejected", "identity": self.identity, "engine_hash": engine_hash(),
                   "policy_hash": digest(MANUAL_POLICY), "contract_hash": digest(contract),
                   "source_sha256": sha256(code).hexdigest(), "tests_hash": digest(cases)}
        try:
            verify_candidate(code, contract)
            if not isinstance(cases, list) or not 1 <= len(cases) <= 3:
                raise AdmissionError("Require one to three offline admission cases")
            for index, case in enumerate(cases):
                if not isinstance(case, dict) or set(case) != {"input", "expected"}:
                    raise AdmissionError("A test case must declare input and exact expected result")
                check_value(case["expected"], contract["output"])
                result = self._invoke(directory / f"case_{index}", code, contract, case["input"])
                if result != case["expected"]:
                    raise AdmissionError("Candidate result differed from the trusted case")
            receipt["status"] = "passed"
            return receipt
        except IsolationUnavailable:
            receipt["status"] = "blocked"
            raise
        finally:
            save(directory / "admission.json", receipt)

    def invoke(self, directory, code, contract, payload, receipt):
        verify_candidate(code, contract)
        if (receipt.get("status") != "passed" or receipt.get("identity") != self.identity or
                receipt.get("contract_hash") != digest(contract) or
                receipt.get("source_sha256") != contract["source_sha256"]):
            raise AdmissionError("A matching successful admission is required")
        return self._invoke(directory, code, contract, payload)


def run_manual(destination, source, spec, fixtures, payload, qualification):
    destination = Path(destination).absolute()
    destination.mkdir(mode=0o700)
    candidate_path = Path(source)
    code = read_source(candidate_path)
    contract = read(spec)
    cases = read(fixtures)
    qualification = Path(qualification)
    acceptance = read(qualification)
    supervisor = read(qualification.parent.parent / "cpu_budget_receipt.json")
    if (supervisor.get("status") != "pass" or supervisor.get("mode") != "sandbox-t26" or
            supervisor.get("qualification_sha256") != sha(qualification)):
        raise IsolationUnavailable("A successful supervised T26 receipt is required")
    runner = ManualRunner(SandboxBridge())
    if (acceptance.get("status") != "passed" or acceptance.get("identity") != runner.identity or
            set(acceptance.get("checks", {})) != CHECKS or
            any(item != "pass" for item in acceptance["checks"].values())):
        raise IsolationUnavailable("Complete T26 evidence from this boot and engine is required")
    receipt = runner.admit(destination / "admission", code, contract, cases)
    result = runner.invoke(destination / "execution", code, contract, read(payload), receipt)
    completion = {"status": "completed", "source_sha256": sha256(code).hexdigest(),
                  "admission": receipt, "result": result, "real_requests": 0, "real_submissions": 0}
    save(destination / "receipt.json", completion)
    return completion
