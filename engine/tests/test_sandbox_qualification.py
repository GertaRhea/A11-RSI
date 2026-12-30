import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from a11v09.core import IntegrityError, IsolationUnavailable, read
from a11v09.sandbox import collect_output, qualify


class SandboxQualificationTests(unittest.TestCase):
    def test_unavailable_bridge_records_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "qualification"
            with patch("a11v09.sandbox.shutil.which", return_value=None):
                with self.assertRaises(IsolationUnavailable):
                    qualify(output)
            receipt = read(output / "receipt.json")
            self.assertEqual(receipt["status"], "blocked")
            self.assertFalse(receipt["dynamic_execution_enabled"])
            self.assertEqual(receipt["checks"], {})

    def test_rejects_link_and_unexpected_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            output.mkdir()
            outside = output.parent / "not-mounted"
            outside.write_text("synthetic canary", encoding="utf-8")
            artifact = output / "result.json"
            artifact.symlink_to(outside)
            with self.assertRaises(IntegrityError):
                collect_output(output, ("result.json",))
            with self.assertRaises(IntegrityError):
                collect_output(output, ())
            artifact.unlink()
            artifact.write_text("{}", encoding="utf-8")
            collect_output(output, ("result.json",))

    def test_outputs_have_a_shared_total_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "result.json").write_bytes(b"x" * 40000)
            (output / "model.json").write_bytes(b"x" * 40000)
            with self.assertRaisesRegex(IntegrityError, "aggregate artifact"):
                collect_output(output, ("result.json", "model.json"))
