import tempfile
import unittest
from pathlib import Path

from a11v09.core import IntegrityError, atomic, read, save
from a11v09.harness import create_template
from a11v09.runtime import Controller


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.controller = Controller.init(self.base / "work")
        self.versions = self.controller.vm
        self.source = self.base / "source"
        create_template(self.source)
        self.versions.create(self.source)
        atomic(self.source / "prompts/generate.md", b"Child {task}")
        self.versions.create(self.source, "V000")



class VersionIntegrityTests(WorkspaceTests):
    def change_record(self, version, **changes):
        path = self.versions.root / version / "version.json"
        record = read(path)
        record.update(changes)
        save(path, record)

    def test_T03_invalid_graph(self):
        root = self.versions.root / "V000/version.json"
        child = self.versions.root / "V001/version.json"
        original_root, original_child = root.read_bytes(), child.read_bytes()
        for changes in (
            dict(version_id="V000"),
            dict(parent_id="V999"),
            dict(parent_id="V001"),
            dict(parent_id="../V000"),
            dict(parent_id=None, generation=0),
            dict(reference_ids=["V999"]),
        ):
            with self.subTest(changes=changes):
                self.change_record("V001", **changes)
                with self.assertRaises(IntegrityError):
                    self.versions.get("V001")
                self.assertEqual(self.versions.rebuild()["nodes"][1]["status"], "corrupt")
                atomic(child, original_child)
        self.change_record("V000", parent_id="V001")
        with self.assertRaisesRegex(IntegrityError, "cycle"):
            self.versions.get("V001")
        atomic(root, original_root)

    def test_T03_directory_case_collision(self):
        for name in ("Case", "case"):
            atomic(self.source / name / f"{name}.md", b"x")
        with self.assertRaisesRegex(IntegrityError, "Case collision"):
            self.versions.create(self.source, "V000")

    def test_T04_exact_metadata_set(self):
        for change in ("delete_entry", "extra_entry", "modify_file", "add_file", "delete_file"):
            with self.subTest(change=change):
                node = self.versions.root / "V001"
                record = node / "version.json"
                original = record.read_bytes()
                changes = node / "changes.json"
                contents = changes.read_bytes()
                extra = node / "extra.json"
                metadata = read(record)["metadata_hashes"]
                if change == "delete_entry":
                    del metadata["changes.json"]
                elif change == "extra_entry":
                    metadata["../V000/version.json"] = metadata["changes.json"]
                elif change == "modify_file":
                    atomic(changes, b"[]")
                elif change == "add_file":
                    atomic(extra, b"{}")
                else:
                    changes.unlink()
                self.change_record("V001", metadata_hashes=metadata)
                with self.assertRaises(IntegrityError):
                    self.versions.get("V001")
                atomic(record, original)
                atomic(changes, contents)
                extra.unlink(missing_ok=True)

    def test_T08_second_repair_repeats_admission(self):
        repair_of = None
        for prompt, status in (
            (b"{unknown}", "rejected"),
            (b"{still_unknown}", "rejected"),
            (b"Repaired {task}", "passed"),
        ):
            atomic(self.source / "prompts/generate.md", prompt)
            version = self.versions.create(self.source, "V000", repair_of=repair_of)
            repair_of = version["version_id"]
            node = self.versions.root / repair_of
            self.assertEqual(read(node / "admission.json")["status"], status)
        self.assertEqual(read(node / "rationale.json")["repair_count"], 2)
        self.assertEqual(self.versions.get("V000")["parent_id"], None)


class RuntimeTests(WorkspaceTests):
    def test_T09_fixed_switch_uses_one_ledger(self):
        save(self.source / "policy/strategy.json",
             {"strategy": "independent", "actions": ["independent", "independent", "greedy"]})
        version = self.versions.create(self.source, "V000")
        task = "spooky-author-identification"
        result = self.controller.evaluate(version["version_id"], task, "L1", .1)
        attempts = result["attempts"]
        self.assertEqual([attempt["strategy"] for attempt in attempts],
                         ["independent", "independent", "greedy"])
        self.assertIsNone(attempts[0]["parent_attempt_id"])
        self.assertIsNone(attempts[1]["parent_attempt_id"])
        best = min(attempts[:2], key=lambda attempt: attempt["dev_score"])
        self.assertEqual(attempts[2]["parent_attempt_id"], best["attempt_id"])
        self.assertEqual(result["usage"]["calls"], 3)
        self.assertEqual(self.controller.evaluate(version["version_id"], task, "L1", .1), result)

    def test_T09_tree_keeps_distinct_branches(self):
        result = self.controller.evaluate("V000", "spooky-author-identification", "L1", .1, strategy="tree")
        self.assertEqual([a["parent_attempt_id"] for a in result["attempts"]], [None, "A001", None])
        self.assertEqual([a["branch"] for a in result["attempts"]], ["A001", "A001", "A003"])

    def test_T19_remaining_commit_boundaries(self):
        task = "spooky-author-identification"
        for stage in ("response_saved", "dev_scored", "attempt_committed", "level_frozen", "policy_scored"):
            with self.subTest(stage=stage):
                work = self.base / stage
                controller = Controller.init(work)
                controller.vm.create(self.source)

                def cut(name):
                    if name == stage:
                        raise InterruptedError(name)

                with self.assertRaises(InterruptedError):
                    Controller(work, fault=cut).evaluate("V000", task, "L1", .1)
                restored = controller.evaluate("V000", task, "L1", .1)
                self.assertEqual(restored["status"], "done")
                self.assertEqual(restored["usage"]["calls"], 3)
                self.assertEqual(restored, controller.evaluate("V000", task, "L1", .1))

    def test_T20_backward_clock_and_expired_window(self):
        from a11v09.core import RestoreConflict

        task = "spooky-author-identification"

        def cut(name):
            if name == "response_saved":
                raise InterruptedError(name)

        with self.assertRaises(InterruptedError):
            Controller(self.controller.work, clock=lambda: 1000, fault=cut).evaluate("V000", task, "L1", .1)
        with self.assertRaisesRegex(RestoreConflict, "Clock moved backward"):
            Controller(self.controller.work, clock=lambda: 999).evaluate("V000", task, "L1", .1)
        expired = Controller(self.controller.work, clock=lambda: 2200).evaluate("V000", task, "L1", .1)
        self.assertEqual(expired["status"], "incomplete")
        self.assertEqual(expired["deadline"], 2200)
        self.assertEqual(expired["usage"]["calls"], 1)

    def test_T24_interrupted_fixture_from_new_root(self):
        from a11v09.archive import pack, restore

        task = "spooky-author-identification"

        def cut(name):
            if name == "executing":
                raise InterruptedError(name)

        with self.assertRaises(InterruptedError):
            Controller(self.controller.work, fault=cut).evaluate("V000", task, "L1", .1)
        bundle = pack(self.controller.work, self.base / "backups")
        restore(bundle, self.base / "restored")
        self.controller.work.rename(self.base / "disconnected")
        restored = Controller(self.base / "restored/work")
        result = restored.evaluate("V000", task, "L1", .1)
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["usage"]["calls"], 3)
        self.assertTrue(any(attempt.get("retry_of") for attempt in result["attempts"]))
        self.assertEqual(restored.evaluate("V000", task, "L1", .1), result)


class TableTests(unittest.TestCase):
    def test_T12_strict_probability_files(self):
        from a11v09.data import read_predictions, score

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "predictions.csv"
            truth = [{"id": "r", "label": "X"}]
            for text in ("", "id,X\nr,1\n", "id,X,X\nr,1,0\n", "id,X,Y\nr,1\n",
                         "id,X,Y\nr,1,0,x\n", "id,X,Y\nr,NaN,0\n",
                         "id,X,Y\nr,inf,0\n", "id,X,Y\nr,.3,.3\n",
                         "id,X,Y\nr,-1,2\n", "id,X,Y\nr,1,0\nr,1,0\n"):
                with self.subTest(text=text):
                    path.write_text(text, encoding="utf-8")
                    with self.assertRaises(IntegrityError):
                        score(read_predictions(path, ["X", "Y"]), truth, "label", ["X", "Y"])
            path.write_text("Y,id,X\n.25,r,.75\n", encoding="utf-8")
            self.assertAlmostEqual(score(read_predictions(path, ["X", "Y"]), truth, "label", ["X", "Y"]),
                                   0.2876820724517809)


class HookTests(WorkspaceTests):
    def test_T07_priority_conflict_and_replay(self):
        from a11v09.harness import dispatch, fixture_extensions

        fixture_extensions(self.source)
        hook = self.source / "hooks/summary.json"
        earlier = dict(read(hook), id="earlier", code="earlier.py", priority=2)
        save(hook.with_name("earlier.json"), earlier)
        atomic(hook.with_name("earlier.py"), hook.with_suffix(".py").read_bytes())
        args = (self.source, self.controller.work, "V001", "E1", "before_generate", "event-1")
        for _ in range(2):
            self.assertEqual(dispatch(*args, {"columns": 3}), [{"columns": 3}])
        import json
        rows = [json.loads(line) for line in
                (self.controller.work / "logs/tool.jsonl").read_text().splitlines()]
        self.assertEqual([row["status"] for row in rows], ["simulated_applied", "conflict", "dispatched"])
        self.assertEqual(rows[0]["hook"], "earlier")

    def test_T07_optional_required_and_recursive_hook(self):
        from unittest.mock import patch
        from a11v09.core import AdmissionError, IsolationUnavailable
        from a11v09.harness import dispatch, fixture_extensions, validate

        fixture_extensions(self.source)
        hook = self.source / "hooks/summary.json"
        for path in (self.source / "tools").iterdir():
            path.unlink()
        args = (self.source, self.controller.work, "V001", "E1", "before_generate")
        spec = read(hook)
        with self.assertRaises(IsolationUnavailable):
            dispatch(*args, "mandatory", {"columns": 3})
        save(hook, dict(spec, required=False))
        self.assertEqual(dispatch(*args, "optional", {"columns": 3}), [])

        def recurse(root):
            dispatch(*args, "recursive", {})
            return validate(root)

        with patch("a11v09.harness.validate", side_effect=recurse):
            with self.assertRaisesRegex(AdmissionError, "recursive"):
                dispatch(*args, "outer", {})


class PromotionTests(WorkspaceTests):
    def test_T15_refine_consumes_remaining_budget_and_keeps_parent(self):
        from a11v09.core import BudgetExhausted

        task = "spooky-author-identification"
        initial = self.controller.evaluate("V000", task, "L1", .1, strategy="oneshot")
        replay = self.controller.evaluate("V000", task, "L1", .3, mode="replay", source=initial)
        refined = self.controller.evaluate("V000", task, "L1", .3, mode="refine", source=initial)
        self.assertEqual(initial["deadline"], refined["deadline"])
        self.assertEqual(replay["frozen"]["code_sha256"], initial["frozen"]["code_sha256"])
        self.assertEqual(replay["usage"]["calls"], 0)
        self.assertEqual(refined["usage"]["calls"], 1)
        self.assertNotEqual(refined["frozen"]["code_sha256"], initial["frozen"]["code_sha256"])
        self.assertTrue(refined["attempts"][0]["parent_attempt_id"].startswith(initial["evaluation_id"]))
        self.assertEqual(refined, self.controller.evaluate("V000", task, "L1", .3, mode="refine", source=initial))
        with self.assertRaises(BudgetExhausted):
            self.controller.evaluate("V000", task, "L1", 1., mode="refine", source=initial)


class ArchiveTests(WorkspaceTests):
    def test_T23_corrupt_restore_keeps_previous_bundle(self):
        import json
        import zipfile
        from a11v09.archive import pack, restore, verify

        backup = pack(self.controller.work, self.base / "backups")
        good = verify(backup)
        corrupt = self.base / "corrupt.zip"
        for name, payload in (("work/protocol.json", b"changed"),
                              ("work/Protocol.json", b"case conflict"),
                              ("work/protocol.json/child", b"directory conflict")):
            with self.subTest(name=name):
                with zipfile.ZipFile(backup) as original, zipfile.ZipFile(corrupt, "w") as altered:
                    members = json.loads(original.read("bundle_manifest.json"))
                    for member in original.namelist():
                        if member not in (name, "bundle_manifest.json"):
                            altered.writestr(member, original.read(member))
                    altered.writestr(name, payload)
                    altered.writestr("bundle_manifest.json", json.dumps(members))
                destination = self.base / "failed"
                with self.assertRaises(IntegrityError):
                    restore(corrupt, destination)
                self.assertFalse(destination.exists())
                self.assertEqual(verify(backup), good)

    def test_T23_incremental_delta_and_cursor_after_failure(self):
        import json
        import zipfile
        from unittest.mock import patch
        from a11v09.archive import incremental
        from a11v09.core import ConfigError

        dest = self.base / "delta"
        initial = incremental(self.controller.work, dest)
        self.assertEqual(incremental(self.controller.work, dest), initial)
        atomic(self.controller.work / "new.json", b"{}")
        (self.controller.work / "logs/api.jsonl").unlink()
        from types import SimpleNamespace
        with patch("a11v09.archive.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            with self.assertRaises(ConfigError):
                incremental(self.controller.work, dest)
        self.assertEqual(read(dest / "incremental_cursor.json"), initial)
        second = incremental(self.controller.work, dest)
        self.assertEqual(second["sequence"], 2)
        with zipfile.ZipFile(dest / second["bundle"]) as archive:
            manifest = json.loads(archive.read("delta_manifest.json"))
            self.assertEqual(manifest["previous_sha256"], initial["sha256"])
            self.assertEqual(manifest["removed"], ["logs/api.jsonl"])
            self.assertEqual(set(manifest["changed"]), {"new.json"})
            self.assertEqual(archive.read("work/new.json"), b"{}")


class AcceptanceTests(WorkspaceTests):
    def test_T04_rollback_preserves_versions_and_evaluations(self):
        from a11v09.core import inventory

        task = "spooky-author-identification"
        self.controller.evaluate("V000", task, "L1", .1)
        self.controller.evaluate("V001", task, "L1", .1)
        self.versions.activate("V001", "select")
        immutable = [self.versions.root, self.controller.work / "evaluations"]
        before = [inventory(root) for root in immutable]
        self.versions.activate("V000", "roll back")
        (self.controller.work / "tree_index.json").unlink()
        tree = self.versions.rebuild()
        self.assertEqual(tree["active"], "V000")
        self.assertTrue(all(node["evaluation_ids"] for node in tree["nodes"]))
        self.assertEqual([inventory(root) for root in immutable], before)

    def test_T09_one_shot_uncertain_request_is_not_retried(self):
        task = "spooky-author-identification"

        def cut(stage):
            if stage == "request_reserved":
                raise InterruptedError(stage)

        with self.assertRaises(InterruptedError):
            Controller(self.controller.work, fault=cut).evaluate("V000", task, "L1", .1, strategy="oneshot")
        result = self.controller.evaluate("V000", task, "L1", .1, strategy="oneshot")
        self.assertEqual(result["status"], "no_valid")
        self.assertEqual(result["usage"]["calls"], 1)
        self.assertEqual(result["first_status"], "unknown_request")

    def test_T10_plan_cannot_exceed_tier_budget(self):
        from a11v09.core import BudgetExhausted

        save(self.source / "policy/strategy.json",
             {"strategy": "independent", "actions": ["independent"] * 4})
        v = self.versions.create(self.source, "V000")
        with self.assertRaises(BudgetExhausted):
            self.controller.evaluate(v["version_id"], "spooky-author-identification", "L1", .1)
        self.assertEqual((self.controller.work / "logs/api.jsonl").read_bytes(), b"")

    def test_T17_maximization_and_missing_usage(self):
        from a11v09.runtime import comparison

        result = {"task": "fixture", "tier": "L1", "ratio": .1, "repeat": 1, "mode": "fresh_search",
                  "direction": "max", "status": "done", "common_hash": "same", "policy_score": .4,
                  "usage": {"complete": True, "input_tokens": 10, "output_tokens": 20}}
        self.assertEqual(comparison(result, dict(result, policy_score=.6))["winner"], "right")
        self.assertIsNone(comparison(result, dict(result, usage={"complete": False}))["winner"])
        self.assertFalse(comparison(result, dict(result, mode="replay"))["comparable"])
