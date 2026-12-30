import unittest,os,sys,tempfile,hashlib
from pathlib import Path
from a11v09.s2.changes import FIXTURE_GOOD_TOOL,FIXTURE_HOOK
from a11v09.s2.extension_worker import SupervisedExtensionRunner
from a11v09.s2.task_qualification import qualify_task
from a11v09.core import AdmissionError,IsolationUnavailable
QUAL=os.environ.get("A11_S2_TEST_QUALIFICATION")
@unittest.skipUnless(sys.platform=="linux" and QUAL,"Target Linux T26 receipt must be explicitly supplied")
class LinuxExtensions(unittest.TestCase):
    def test_S17_S18_real(self):
        runner=SupervisedExtensionRunner(QUAL)
        schema=lambda **fields:{"type":"object","properties":fields}
        inp=schema(columns={"type":"integer"})
        with tempfile.TemporaryDirectory() as d:
            d=Path(d); tool={"kind":"tool","input":inp,"output":inp,"source_sha256":hashlib.sha256(FIXTURE_GOOD_TOOL.encode()).hexdigest()}
            cases=[{"input":{"columns":n},"expected":{"columns":n}} for n in (2,0,3)]
            receipt=runner.admit(d/"tool-admit",FIXTURE_GOOD_TOOL.encode(),tool,cases)
            hook={"kind":"hook","input":inp,"output":schema(tool={"type":"string"}),"source_sha256":hashlib.sha256(FIXTURE_HOOK.encode()).hexdigest()}
            hook_cases=[{"input":{"columns":n},"expected":{"tool":"summary"}} for n in (2,0,3)]
            accepted=runner.admit(d/"hook-admit",FIXTURE_HOOK.encode(),hook,hook_cases)
            self.assertEqual(runner.invoke(d/"hook-run",FIXTURE_HOOK.encode(),hook,{"columns":3},accepted),{"tool":"summary"})
            self.assertEqual(runner.invoke(d/"tool-run",FIXTURE_GOOD_TOOL.encode(),tool,{"columns":3},receipt),{"columns":3})
            with self.assertRaises(AdmissionError):runner.invoke(d/"invalid",FIXTURE_GOOD_TOOL.encode(),tool,{"columns":3},dict(receipt,contract_hash="bad"))
            self.assertEqual(qualify_task()["status"],"passed")

    def test_RC02_catalog_examples(self):
        import json
        from a11v09.s2.capabilities import examples
        runner=SupervisedExtensionRunner(QUAL)
        with tempfile.TemporaryDirectory() as d:
            d=Path(d)
            for name,example in examples().items():
                writes={x["path"]:x["content"] for x in example["writes"]}
                for entry in example["extension_cases"]:
                    kind=entry["kind"]; key=entry["id"];prefix=kind+"s/"+key
                    source=writes[prefix+".py"].encode()
                    spec=json.loads(writes[prefix+".json"])
                    con=dict(spec["contract"],kind=kind,source_sha256=hashlib.sha256(source).hexdigest())
                    cases=list(entry["cases"].values())
                    receipt=runner.admit(d/(key+"-admit"),source,con,cases)
                    for i,case in enumerate(cases):
                        self.assertEqual(runner.invoke(d/(key+"-run-"+str(i)),source,con,case["input"],receipt),case["expected"])
