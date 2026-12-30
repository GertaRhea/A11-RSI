import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from a11v09.archive import incremental, pack, restore, verify
from a11v09.backup_media import enroll
from a11v09.core import IntegrityError, RestoreConflict, atomic, read, save
from a11v09.harness import create_template
from a11v09.runtime import Controller


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / "work"
        controller = Controller.init(self.work)
        create_template(self.root/"template")
        controller.vm.create(self.root/"template")


class MediaTests(Workspace):
    def test_T23_missing_corrupt_and_unsafe_volume_reject_fresh_restore(self):
        destination = self.root / "backups"
        previous = pack(self.work, destination)
        split = pack(self.work, destination, volume_bytes=1024)
        manifest = read(split)
        self.assertGreater(len(manifest["parts"]), 1)
        valid = verify(split)
        restored = restore(split, self.root / "restored")
        self.assertEqual(restored["bundle_sha256"], valid["bundle_sha256"])
        self.assertEqual(restored["versions"], 1)

        part = destination / manifest["parts"][1]["name"]
        original = part.read_bytes()
        saved = part.rename(destination/"held_part")
        with self.assertRaisesRegex(IntegrityError, "Missing"):
            restore(split, self.root/"missing")
        self.assertFalse((self.root/"missing").exists())
        saved.rename(part)
        atomic(part, bytes([original[0] ^ 1]) + original[1:])
        with self.assertRaisesRegex(IntegrityError, "hash mismatch"):
            restore(split, self.root/"corrupt")
        self.assertFalse((self.root/"corrupt").exists())
        atomic(part, original)
        manifest["parts"][1]["name"] = "../not-a-volume"
        save(split, manifest)
        with self.assertRaisesRegex(IntegrityError, "order or size"):
            restore(split, self.root/"unsafe")
        self.assertFalse((self.root/"unsafe").exists())
        self.assertEqual(verify(previous)["status"], "verified")

    @unittest.skipUnless(sys.platform == "linux", "Linux mount descriptor acceptance")
    @patch("a11v09.backup_media.mount_identity", return_value=("fixture-id", "fixture-device"))
    def test_T23_detached_mount_cannot_publish_to_fallback_or_move_cursor(self, fake_mount):
        disk = self.root/"mounted"
        disk.mkdir()
        destination = disk/"archives"
        destination.mkdir()
        config = self.root/"enrollment.json"
        enroll(disk, config)
        prior = pack(self.work, destination, enrollment=config)
        prior_result = verify(prior)
        cursor = incremental(self.work, destination, enrollment=config)
        atomic(self.work/"new_evidence.json", b"{}")
        detached = self.root/"detached"

        def disconnect_after_capture(path, contents):
            if not detached.exists():
                disk.rename(detached)
                destination.mkdir(parents=True)
            atomic(path, contents)

        with patch("a11v09.archive.atomic", side_effect=disconnect_after_capture):
            with self.assertRaisesRegex(RestoreConflict, "destination is unavailable|identity changed"):
                incremental(self.work, destination, enrollment=config)
        self.assertEqual(list(destination.iterdir()), [])
        self.assertEqual(read(detached/"archives/incremental_cursor.json"), cursor)
        self.assertEqual(verify(detached/"archives"/prior.name), prior_result)
        self.assertTrue((self.work/"new_evidence.json").exists())
        with self.assertRaises(RestoreConflict):
            pack(self.work, destination, enrollment=config)


@unittest.skipUnless(sys.platform == "linux", "Linux process group acceptance")
class CancelTests(Workspace):
    def test_T28_cli_cancel_during_worker_lock_conflict_and_resume(self):
        ready = self.root/"pid.json"
        script = """
import json, os, subprocess, sys, time
from pathlib import Path
from unittest.mock import patch
from a11v09.cli import main
from a11v09.process import run_worker

ready = Path(sys.argv[1])
work = sys.argv[2]
fixture = '''import json,os,subprocess,sys,time
child = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(30)"])
with open(sys.argv[1], "w") as ready:
    json.dump([os.getpid(), child.pid], ready)
time.sleep(30)
'''
def wait_with_children(command, *, cwd, env, timeout):
    return run_worker([sys.executable, "-B", "-c", fixture, str(ready)],
                      cwd=cwd, env=env, timeout=timeout)
with patch("a11v09.runtime.run_worker", side_effect=wait_with_children):
    raise SystemExit(main(["evaluate", "--offline", "--work", work, "--version", "V000", "--ratio", ".1"]))
"""
        process = subprocess.Popen([sys.executable, "-B", "-c", script, str(ready), str(self.work)],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        args = [sys.executable, "-B", "-m", "a11v09.cli", "evaluate", "--offline",
                "--work", str(self.work), "--version", "V000", "--ratio", ".1"]
        try:
            deadline = time.monotonic() + 8
            while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(.025)
            self.assertTrue(ready.exists(), "Synthetic policy worker and child did not start")
            busy = subprocess.run(args, capture_output=True, timeout=10)
            self.assertEqual(busy.returncode, 2)
            self.assertIn(b"Active writer", busy.stderr)
            process.send_signal(signal.SIGTERM)
            _, stderr = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 130, stderr)
        finally:
            if process.poll() is None:
                process.terminate()
                process.communicate(timeout=10)

        def runnable(pid):
            try:
                value = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            except FileNotFoundError:
                return False
            return value not in ("Z", "X")

        pids = read(ready)
        self.assertFalse(any(runnable(pid) for pid in pids))
        evaluation, = list((self.work/"evaluations/V000").iterdir())
        cancellation = read(evaluation/"cancellation.json")
        self.assertEqual(cancellation["last_saved_boundary"], "level_frozen")
        self.assertEqual(cancellation["requests_reserved"], 3)
        self.assertEqual(cancellation["requests_remaining"], 0)
        self.assertEqual(cancellation["next_action"], "resume_saved_evaluation")
        self.assertFalse((evaluation/"evaluation.json").exists())
        resumed = subprocess.run(args, capture_output=True, timeout=10, check=True)
        summary = json.loads(resumed.stdout)
        self.assertEqual(summary["status"], "done")
        self.assertEqual(summary["deadline"], cancellation["original_deadline"])
        self.assertEqual(summary["usage"]["calls"], 3)
        self.assertEqual(summary["usage"]["real_requests"], 0)

        detached = self.work.rename(self.root/"old_work_unavailable")
        missing = subprocess.run(args, capture_output=True, timeout=10)
        self.assertEqual(missing.returncode, 2)
        self.assertIn(b"Work disk or protocol unavailable", missing.stderr)
        self.assertFalse(self.work.exists())
        self.assertTrue((detached/"protocol.json").is_file())


class MemoryRestoreTests(unittest.TestCase):
    def test_T20_memory_fixture_drift_blocks_resume_before_another_request(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)/"work"
            memory = {"format": "synthetic_memory_v1", "revision": 1}
            controller = Controller.init(work, memory_fixture=memory)
            template = work.parent/"template"
            create_template(template)
            controller.vm.create(template)

            def interrupt(stage):
                if stage == "response_saved":
                    raise InterruptedError(stage)

            with self.assertRaises(InterruptedError):
                Controller(work, fault=interrupt).evaluate("V000", "spooky-author-identification", "L1", .1)
            evaluation, = list((work/"evaluations/V000").iterdir())
            ledger = evaluation/"request_ledger.json"
            before = ledger.read_bytes()
            save(work/"memory_fixture.json", dict(memory, revision=2))
            with self.assertRaisesRegex(RestoreConflict, "memory fixture changed"):
                Controller(work).evaluate("V000", "spooky-author-identification", "L1", .1)
            self.assertEqual(ledger.read_bytes(), before)
            save(work/"memory_fixture.json", memory)
            result = Controller(work).evaluate("V000", "spooky-author-identification", "L1", .1)
            self.assertEqual(result["usage"]["calls"], 3)
            self.assertEqual(result["status"], "done")
