import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from a11v09.core import digest, read, save
from a11v09.data import fixture, manifest, view
from a11v09.harness import create_template
from a11v09.runtime import DEFAULT, Controller

TASK = "spooky-author-identification"


class QueueAndPolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.controller = Controller.init(self.root / "work")
        self.template = self.root / "template"
        create_template(self.template)

    def test_T14_process_ends_after_l0_publish_queue_rebuilds_once(self):
        script = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from a11v09.runtime import Controller

controller = Controller(Path(sys.argv[1]))
with patch.object(controller.vm, "rebuild", side_effect=lambda: os._exit(29)):
    controller.vm.create(Path(sys.argv[2]))
"""
        process = subprocess.run([sys.executable, "-B", "-c", script, str(self.controller.work),
                                  str(self.template)], capture_output=True, timeout=10)
        self.assertEqual(process.returncode, 29, process.stderr)
        self.assertFalse((self.controller.work / "tree_index.json").exists())
        recovery = Controller(self.controller.work)
        node, = recovery.vm.rebuild()["nodes"]
        self.assertEqual(node["admission"]["status"], "passed")
        self.assertEqual(node["pending_evaluation"]["task"], TASK)
        result, = recovery.evaluate_pending()
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["usage"]["calls"], 3)
        self.assertEqual(recovery.evaluate_pending(), [])
        self.assertEqual(len(list((recovery.work / "evaluations/V000").iterdir())), 1)

    def test_T14_all_fail_completes_same_pending_unit_without_score(self):
        save(self.template / "policy/strategy.json", {"strategy": "oneshot"})
        self.controller.vm.create(self.template)
        result = self.controller.evaluate("V000", TASK, "L1", .1, responses=[{"variant": "truncated"}])
        self.assertEqual(result["status"], "no_valid")
        self.assertEqual(result["usage"]["calls"], 1)
        self.assertIsNone(result["dev_best"])
        self.assertIsNone(result["policy_score"])
        self.assertIsNone(result["frozen"])
        self.assertEqual(self.controller.evaluate_pending(), [])
        self.assertEqual(self.controller.evaluate("V000", TASK, "L1", .1,
                                                  responses=[{"variant": "truncated"}]), result)

    def test_T13_worker_rejects_unfrozen_and_forged_request_then_accepts_committed(self):
        self.controller.vm.create(self.template)
        def before_freeze(name):
            if name == "dev_scored":
                raise InterruptedError(name)

        with self.assertRaises(InterruptedError):
            Controller(self.controller.work, fault=before_freeze).evaluate("V000", TASK, "L1", .1)
        evaluation, = (self.controller.work / "evaluations/V000").iterdir()
        output = evaluation / "policy"
        request = output / "request.json"
        data = fixture(TASK)
        split = manifest(data)
        protocol = {"task": TASK, "tier": "L1", "ratio": .1, "repeat": DEFAULT["repeat"],
                    "mode": "fresh_search", "seed": data["seed"], "split_hash": split["data_hash"],
                    "subset_hash": digest(split["subset_ids"]["0.1"]), "model": DEFAULT["model"],
                    "budget": DEFAULT["limits"]["L1"], "metric": "multiclass_logloss_v1",
                    "device": DEFAULT["device"], "arm": "M0"}
        checkpoint = read(evaluation / "checkpoint.json")
        self.assertEqual(digest(protocol), checkpoint["state"]["identity"]["protocol_hash"])
        save(request, {"mode": "offline_fixture", "target_role": "policy",
                       "protocol": protocol, "frozen_sha256": digest("synthetic forge")})
        command = [sys.executable, "-B", "-m", "a11v09.policy_worker", str(request), str(output)]
        self.assertEqual(subprocess.run(command, capture_output=True, timeout=10).returncode, 2)
        self.assertFalse((output/"receipt.json").exists())
        self.assertFalse((output/"submission.csv").exists())
        denial, = [read(item) for item in (output/"rejected").glob("*.json")]
        self.assertEqual(denial["status"], "rejected")
        self.assertEqual(denial["reason"], "Policy requires a committed Dev freeze")
        result = self.controller.evaluate("V000", TASK, "L1", .1)
        receipt = read(output/"receipt.json")
        self.assertEqual(receipt["frozen_sha256"], digest(result["frozen"]))
        self.assertEqual(receipt["protocol_hash"], result["common_hash"])
        self.assertEqual(receipt["score"], result["policy_score"])
        forged = {"mode": "offline_fixture", "target_role": "hidden",
                  "protocol": {}, "frozen_sha256": receipt["frozen_sha256"]}
        save(request, forged)
        self.assertEqual(subprocess.run(command, capture_output=True, timeout=10).returncode, 2)
        self.assertEqual(read(output/"receipt.json"), receipt)
        self.assertEqual(len(list((output/"rejected").glob("*.json"))), 2)

    def test_T13_search_inputs_and_hooks_exclude_policy_and_hidden_rows(self):
        self.controller.vm.create(self.template)
        self.controller.evaluate("V000", TASK, "L1", .1)
        data = fixture(TASK)
        search = view(data, .1, "dev")
        self.assertTrue(all(data["label"] not in row for row in search["test"]))
        task_logs = [self.controller.work / "logs/tool.jsonl", self.controller.work / "logs/decision.jsonl"]
        task_logs += list((self.controller.work / "evaluations").rglob("A*_prompt.json"))
        hidden_ids = {row["id"] for role in ("policy", "hidden") for row in data[role]}
        for path in task_logs:
            contents = path.read_text(encoding="utf-8")
            self.assertFalse(any(identifier in contents for identifier in hidden_ids))
            self.assertNotIn("policy_score", contents)
        effects = [json.loads(line) for line in task_logs[0].read_text().splitlines()]
        self.assertTrue(any(row.get("trigger") == "after_evaluate" for row in effects))
