import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from a11v09.core import IntegrityError, read
from a11v09.data import read_predictions
from a11v09.harness import create_template
from a11v09.real_data import LEAF, LEAF_FEATURES, SPOOKY, prepare_fixed
from a11v09.runtime import Controller


class LeafSplitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "agent_task").mkdir()
        (self.root / "evaluator").mkdir()
        self.classes = [f"leaf_{number:02d}" for number in range(99)]

    def write_csv(self, name, header, rows):
        with (self.root / name).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(header)
            writer.writerows(rows)

    def write_leaf(self, *, drop_train=False, drop_dev=False, insufficient_training=False):
        features = [0.25] * len(LEAF_FEATURES)
        train = []
        for i, category in enumerate(self.classes[:-1] if drop_train else self.classes):
            count = 2 if insufficient_training and i == 98 else 5 if i % 2 else 3
            train.extend([[f"train-{i}-{j}", category, *features] for j in range(count)])
        dev = self.classes[:-1] if drop_dev else self.classes
        self.write_csv("agent_task/train.csv", ("id", "species", *LEAF_FEATURES), train)
        self.write_csv("agent_task/dev.csv", ("id", *LEAF_FEATURES),
                       [(f"dev-{i}", *features) for i in range(len(dev))])
        self.write_csv("evaluator/dev_labels.csv", ("id", "species"),
                       [(f"dev-{i}", category) for i, category in enumerate(dev)])
        self.write_csv("agent_task/sample_submission.csv", ("id", *self.classes), [])

    def test_T12_historical_leaf_small_classes_and_nesting(self):
        self.write_leaf()
        card, subsets, dev, _ = prepare_fixed(self.root, LEAF)
        self.assertEqual(prepare_fixed(self.root, LEAF)[0], card)
        self.assertEqual(card["classes"], self.classes)
        self.assertEqual(set(subsets), {"0.5", "1.0"})
        self.assertEqual(card["partitions"]["policy"]["class_counts"], dict.fromkeys(self.classes, 1))
        small = set(card["levels"]["0.5"]["ids"])
        full = set(card["levels"]["1.0"]["ids"])
        self.assertLess(small, full)
        self.assertTrue(all(count >= 2 for count in card["levels"]["0.5"]["class_counts"].values()))
        self.assertTrue(full.isdisjoint(card["partitions"]["policy"]["ids"]))
        self.assertTrue(full.isdisjoint(row["id"] for row in dev))
        self.assertTrue(all("species" not in row for row in dev))

    def test_T12_missing_classes_and_insufficient_fit_samples(self):
        for case, error in (
            ({"drop_train": True}, "classes do not match"),
            ({"drop_dev": True}, "classes do not match"),
            ({"insufficient_training": True}, "Insufficient training coverage"),
        ):
            with self.subTest(case=case):
                self.write_leaf(**case)
                with self.assertRaisesRegex(IntegrityError, error):
                    prepare_fixed(self.root, LEAF)


class PredictionRecoveryTests(unittest.TestCase):
    def test_T19_interrupted_prediction_write_retries_without_a_new_request(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            controller = Controller.init(base / "work")
            create_template(base / "template")
            controller.vm.create(base / "template")
            damaged = []

            def cut_write(path, rows, classes):
                path.write_text("id," + ",".join(classes) + "\npartial,", encoding="utf-8")
                damaged.append(path)
                raise InterruptedError("synthetic cut during prediction write")

            with patch("a11v09.runtime.write_predictions", side_effect=cut_write):
                with self.assertRaisesRegex(InterruptedError, "prediction write"):
                    controller.evaluate("V000", SPOOKY, "L1", .1)
            original, = damaged
            untouched = original.read_bytes()
            evaluation_path = original.parent.parent
            before = read(evaluation_path / "request_ledger.json")
            self.assertEqual(len(before), 2)
            self.assertFalse((evaluation_path / "evaluation.json").exists())

            restarted = Controller(controller.work)
            result = restarted.evaluate("V000", SPOOKY, "L1", .1)
            self.assertEqual(result["status"], "done")
            self.assertEqual(result["usage"]["calls"], 3)
            self.assertEqual(read(evaluation_path / "request_ledger.json")[:len(before)], before)
            retry = next(item for item in result["attempts"] if item.get("retry_of") == original.parent.name)
            self.assertNotEqual(retry["execution_id"], original.parent.name)
            committed = controller.work / retry["prediction_ref"]
            self.assertEqual(len(read_predictions(committed, ["EAP", "HPL", "MWS"])), 6)
            self.assertEqual(original.read_bytes(), untouched)
            self.assertNotIn(original.parent.name, [a.get("execution_id") for a in result["attempts"]])
            self.assertEqual(result, restarted.evaluate("V000", SPOOKY, "L1", .1))
