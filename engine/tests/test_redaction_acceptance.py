import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from a11v09.archive import export, incremental, pack
from a11v09.core import LOGS, IntegrityError, digest, event, read, redact, save, sha
from a11v09.harness import create_template, dispatch, fixture_extensions, render
from a11v09.runtime import Controller
from a11v09.sandbox import scrub_diagnostics

MARKERS = ("fixture-credential-881", "fixture-cookie-882", "synthetic-heldout-row-883")


class RedactionAcceptanceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.controller = Controller.init(self.root / "work")
        self.template = self.root / "template"
        create_template(self.template)

    def test_T21_all_logs_hooks_csv_html_and_backup_remove_fake_credentials(self):
        fixture_extensions(self.template)
        self.controller.vm.create(self.template, notes=f"api_key: {MARKERS[0]} </script> literal")
        work = self.controller.work
        fake = {"api_key": MARKERS[0], "session_token": MARKERS[1], "private_text": MARKERS[2]}
        for kind in LOGS:
            event(work, kind, "redaction-fixture",
                  tool_input={"error": f"Authorization: Bearer {MARKERS[0]}", "nested": fake})
            line = (work/"logs"/f"{kind}.jsonl").read_text().splitlines()[-1]
            self.assertTrue(all(marker not in line for marker in MARKERS))
            self.assertEqual(json.loads(line)["tool_input"]["nested"], dict.fromkeys(fake, "[REDACTED]"))

        view = {"columns": 3, "error": f"Bearer {MARKERS[0]}", "private_text": MARKERS[2]}
        result = dispatch(self.template, work, "V000", "E1", "before_generate", "redacted-hook", view)
        self.assertEqual(result, [{"columns": 3}])
        logs = (work/"logs/tool.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(logs[-1])["dispatch_identity"],
                         digest(["V000", "E1", "before_generate", redact(view)]))
        prompt = render(self.template, "debug", {"error": view["error"]})
        self.assertTrue(all(marker not in str(prompt) for marker in MARKERS))
        # Inject a synthetic sensitive display field into the report projection.
        projection = work/"evaluations/V000/E_REPORT/evaluation.json"
        save(projection, {"version_id":"V000","evaluation_id":"E_REPORT","task":"fixture","tier":"L1",
                          "ratio":.1,"mode":"fresh_search","status":f"api_key: {MARKERS[0]}",
                          "usage":{}})
        export(work)
        for path in [work/"evolution_tree.html", *work.glob("*.csv")]:
            self.assertTrue(all(marker not in path.read_text(encoding="utf-8-sig") for marker in MARKERS))
        document = (work/"evolution_tree.html").read_text()
        self.assertIn("\\u003c/script\\u003e", document)
        # The synthetic dirty record is deliberately retained long enough to test fail-closed backups.
        with self.assertRaisesRegex(IntegrityError, "Credential-like"):
            pack(work, self.root/"full")
        projection.unlink()
        export(work)
        bundle = pack(work, self.root/"full")
        delta = incremental(work, self.root/"delta")
        for path in (bundle, self.root/"delta"/delta["bundle"]):
            with zipfile.ZipFile(path) as archive:
                for name in archive.namelist():
                    self.assertTrue(all(marker.encode() not in archive.read(name) for marker in MARKERS))
        saved_hash = sha(bundle)
        secret_file = work/"dirty.json"
        save(secret_file, {"hidden_labels": ["private-synthetic-rows"]})
        with self.assertRaisesRegex(IntegrityError, "Credential-like"):
            incremental(work, self.root/"delta")
        self.assertEqual(read(self.root/"delta/incremental_cursor.json"), delta)
        self.assertEqual(sha(bundle), saved_hash)

    def test_T21_snapshot_rejects_raw_fake_credential_and_diagnostics_are_masked(self):
        (self.template/"prompts/generate.md").write_text(f"Authorization: Bearer {MARKERS[0]}")
        with self.assertRaisesRegex(IntegrityError, "Credential-like"):
            self.controller.vm.create(self.template)
        self.assertEqual(self.controller.vm.list(), [])
        log = self.root/"worker.log"
        log.write_text(f'Authorization: Bearer {MARKERS[0]}\nprivate_text: "{MARKERS[2]}"\n')
        scrub_diagnostics(log)
        saved = log.read_text()
        scrub_diagnostics(log)
        self.assertEqual(log.read_text(), saved)
        self.assertTrue(all(marker not in saved for marker in MARKERS))
        self.assertEqual(saved.count("[REDACTED]"), 2)
