import json
import tempfile
import unittest
from pathlib import Path

from a11v09.core import RestoreConflict, read
from a11v09.harness import create_template
from a11v09.runtime import Controller

TASK = "spooky-author-identification"


class OfflineRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.now = 1000
        controller = Controller.init(self.root / "work")
        create_template(self.root / "source")
        controller.vm.create(self.root / "source")
        self.work = controller.work

    def evaluate(self, responses, *, acknowledge=None, fault=None):
        return Controller(self.work, clock=lambda: self.now, fault=fault).evaluate(
            "V000", TASK, "L1", .1, responses=responses, acknowledge=acknowledge)

    def ledger(self, evaluation):
        return read(self.work / "evaluations" / "V000" / evaluation["evaluation_id"] / "request_ledger.json")

    def test_T16_final_failure_keeps_first_valid_and_best(self):
        result = self.evaluate([{"variant": "truncated"}, {"variant": "text_nb"},
                                {"variant": "truncated"}])
        self.assertEqual([a["status"] for a in result["attempts"]], ["truncated", "valid", "truncated"])
        self.assertEqual(result["first_status"], "truncated")
        self.assertEqual(result["first_valid_attempt_id"], "A002")
        self.assertEqual(result["frozen"]["attempt_id"], "A002")
        self.assertIsNone(result["attempts"][-1]["dev_score"])
        self.assertEqual(result["usage"]["calls"], 3)

    def test_T16_equal_dev_scores_keep_the_earlier_valid_candidate(self):
        script = [{"variant": "truncated"}, {"variant": "text_nb"}, {"variant": "text_nb"}]
        result = self.evaluate(script)
        first, second = result["attempts"][1:]
        self.assertEqual(first["dev_score"], second["dev_score"])
        self.assertEqual(result["first_status"], "truncated")
        self.assertEqual(result["first_valid_attempt_id"], first["attempt_id"])
        self.assertEqual(result["frozen"], first)
        self.assertNotEqual(first["prediction_ref"], second["prediction_ref"])
        self.assertEqual(self.evaluate(script), result)

    def test_T18_401_and_403_require_matching_acknowledgement(self):
        script = [{"http_status": 401}, {"http_status": 403}, {"variant": "text_nb"}]
        first = self.evaluate(script)
        self.assertEqual(first["status"], "paused")
        first_id = first["pause"]["request_id"]
        first_ledger = self.ledger(first)
        self.assertEqual(first_ledger[0]["status"], "http_401")
        self.assertIsNone(first["usage"]["input_tokens"])
        self.assertEqual(self.evaluate(script), first)
        self.assertEqual(self.ledger(first), first_ledger)
        with self.assertRaisesRegex(RestoreConflict, "does not match"):
            self.evaluate(script, acknowledge="wrong-request")
        second = self.evaluate(script, acknowledge=first_id)
        self.assertEqual(second["pause"]["http_status"], 403)
        self.assertEqual(self.evaluate(script, acknowledge=first_id), second)
        result = self.evaluate(script, acknowledge=second["pause"]["request_id"])
        self.assertEqual(result["status"], "done")
        ledger = self.ledger(result)
        self.assertEqual([item["status"] for item in ledger], ["http_401", "http_403", "response_saved"])
        self.assertEqual(ledger[:1], first_ledger)
        self.assertEqual(len({item["request_id"] for item in ledger}), 3)
        self.assertEqual(result["usage"]["real_requests"], 0)
        decision = [json.loads(row) for row in (self.work/"logs/decision.jsonl").read_text().splitlines()]
        self.assertEqual([row["http_status"] for row in decision if row["status"] == "acknowledged"],
                         [401, 403])

    def test_T18_429_retry_after_survives_saved_response_interruption(self):
        script = [{"http_status": 429, "retry_after": 30}, {"variant": "text_nb"}]

        def interrupt(stage):
            if stage == "response_saved":
                raise InterruptedError("simulated shutdown after saving HTTP response")

        with self.assertRaises(InterruptedError):
            self.evaluate(script, fault=interrupt)
        self.now = 1010
        paused = self.evaluate(script)
        self.assertEqual(paused["pause"]["resume_not_before"], 1030)
        request_id = paused["pause"]["request_id"]
        self.assertEqual(self.evaluate(script, acknowledge=request_id), paused)
        self.assertEqual(len(self.ledger(paused)), 1)
        with self.assertRaisesRegex(RestoreConflict, "Identity changed"):
            self.evaluate([{"http_status": 429, "retry_after": 20}, {"variant": "text_nb"}])
        self.now = 1030
        self.assertEqual(self.evaluate(script), paused)
        result = self.evaluate(script, acknowledge=request_id)
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["deadline"], paused["deadline"])
        self.assertEqual([item["status"] for item in self.ledger(result)], ["http_429","response_saved"])
        self.assertEqual(result["usage"]["calls"], 2)

    def test_T18_acknowledgement_is_idempotent_after_checkpoint_interruption(self):
        script = [{"http_status": 401}, {"variant": "text_nb"}]
        paused = self.evaluate(script)
        request_id = paused["pause"]["request_id"]

        def interrupt(stage):
            if stage == "pause_acknowledged":
                raise InterruptedError("simulated shutdown after acknowledgement")

        with self.assertRaises(InterruptedError):
            self.evaluate(script, acknowledge=request_id, fault=interrupt)
        result = self.evaluate(script, acknowledge=request_id)
        self.assertEqual(result["usage"]["calls"], 2)
        self.assertEqual(result["status"], "done")

    def test_T18_retry_after_past_deadline_does_not_allocate_another_request(self):
        script = [{"http_status": 429, "retry_after": 1800}, {"variant": "text_nb"}]
        paused = self.evaluate(script)
        self.now = 2800
        result = self.evaluate(script, acknowledge=paused["pause"]["request_id"])
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["deadline"], paused["deadline"])
        self.assertEqual(len(self.ledger(result)), 1)
