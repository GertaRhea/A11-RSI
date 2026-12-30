import tempfile
import unittest
from pathlib import Path

from a11v09.core import IntegrityError, read, save, sha
from a11v09.harness import create_template
from a11v09.runtime import Controller

TASK = "spooky-author-identification"


class BestWeightTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.controller = Controller.init(self.root / "work")
        self.harness = self.root / "harness"
        create_template(self.harness)

    def test_T22_two_best_switches_preserve_artifacts_and_report_missing_weight(self):
        save(self.harness/"policy/strategy.json",
             {"strategy": "independent", "actions": ["independent"] * 4})
        self.controller.vm.create(self.harness)
        responses = [{"variant": "wide"}, {"variant": "centroid"}, {"variant": "text_nb"},
                     {"variant": "wide", "export_weight": False}]
        summary = self.controller.evaluate("V000", TASK, "L2", 1., responses=responses)
        history = summary["best_weight_history"]
        self.assertEqual([entry["attempt_id"] for entry in history], ["A001", "A002", "A003"])
        self.assertTrue(all(a["dev_score"] > b["dev_score"] for a, b in zip(history, history[1:])))
        for entry in history:
            path = self.controller.work / entry["weight_ref"]
            index = self.controller.work / entry["weight_manifest_ref"]
            self.assertEqual(sha(path), entry["weight_sha256"])
            self.assertEqual(sha(index), entry["weight_manifest_sha256"])
            self.assertEqual(read(index)["classes"], ["EAP", "HPL", "MWS"])
            self.assertEqual(read(index)["size"], path.stat().st_size)
        missing = summary["attempts"][3]
        self.assertEqual(missing["status"], "valid")
        self.assertEqual(missing["weight_status"], "unavailable")
        self.assertEqual(missing["weight_reason"], "candidate_did_not_export")
        self.assertIsNone(missing["weight_ref"])
        self.assertEqual(summary["frozen"]["attempt_id"], "A003")
        self.assertEqual(self.controller.evaluate("V000", TASK, "L2", 1., responses=responses), summary)
        save(self.controller.work / history[0]["weight_ref"], {})
        with self.assertRaisesRegex(IntegrityError, "artifact integrity"):
            self.controller.evaluate("V000", TASK, "L2", 1., responses=responses)

    def test_T22_best_candidate_without_weight_is_still_valid(self):
        self.controller.vm.create(self.harness)
        responses = [{"variant": "centroid", "export_weight": False}]
        result = self.controller.evaluate("V000", TASK, "L1", .1, responses=responses)
        self.assertEqual(result["status"], "done")
        self.assertIsNotNone(result["policy_score"])
        self.assertEqual(result["frozen"]["weight_status"], "unavailable")
        self.assertIsNone(result["best_weight_history"][0]["weight_sha256"])
        self.assertEqual(self.controller.evaluate("V000", TASK, "L1", .1, responses=responses), result)
