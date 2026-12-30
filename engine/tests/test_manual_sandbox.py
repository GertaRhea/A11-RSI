import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from a11v09.core import AdmissionError, IntegrityError, read
from a11v09.manual import ManualRunner, check_schema, check_value, read_source, verify_candidate
from a11v09.t26 import INTEGER, candidate, obj


class ManualSandboxTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.code, self.contract = candidate("tool", "def run(p): return p",
                                             obj(x=INTEGER), obj(x=INTEGER))

    def test_source_hash_and_contract(self):
        self.assertEqual(verify_candidate(self.code, self.contract), "run")
        with self.assertRaisesRegex(IntegrityError, "hash changed"):
            verify_candidate(self.code + b"\n", self.contract)
        bad = b"def run(:"
        with self.assertRaisesRegex(AdmissionError, "syntax error"):
            verify_candidate(bad, dict(self.contract, source_sha256=hashlib.sha256(bad).hexdigest()))
        with self.assertRaises(AdmissionError):
            check_value({"x": True}, self.contract["input"])
        with self.assertRaises(AdmissionError):
            check_value({"x": 1, "extra": 2}, self.contract["input"])
        with self.assertRaises(AdmissionError):
            check_schema({"type": "array", "items": INTEGER})

    def test_rejects_linked_source(self):
        source = self.root / "source.py"
        source.write_bytes(self.code)
        self.assertEqual(read_source(source), self.code)
        link = self.root / "link.py"
        link.symlink_to(source)
        with self.assertRaises(AdmissionError):
            read_source(link)

    def test_unsupervised_execution_fails_closed(self):
        with patch("a11v09.cpu_budget.current_group", side_effect=IntegrityError("no scope")):
            with self.assertRaisesRegex(IntegrityError, "no scope"):
                ManualRunner(Mock())

    @patch("a11v09.cpu_budget.require_supervisor")
    @patch("a11v09.manual.manual_fingerprint", return_value="scoped")
    def test_bad_schema_and_mismatched_receipt_cannot_invoke(self, identity, supervisor):
        runner = ManualRunner(Mock())
        admission = self.root / "admission"
        with self.assertRaises(AdmissionError):
            runner.admit(admission, self.code, self.contract, [{"input": {"x": True}, "expected": {"x": 1}}])
        self.assertEqual(read(admission / "admission.json")["status"], "rejected")
        with self.assertRaisesRegex(AdmissionError, "matching"):
            runner.invoke(self.root/"run", self.code, self.contract, {"x": 1},
                          {"status": "passed", "identity": "different"})
        runner.bridge._run.assert_not_called()
