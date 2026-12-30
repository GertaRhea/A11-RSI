"""V09.5 Stage 3 acceptance; no real transport or candidate scripts."""
import json,os,subprocess,sys,zipfile
from pathlib import Path
from unittest.mock import patch
from tests.s2.helpers import Case
from a11v09.core import ConfigError,IntegrityError,RestoreConflict,AdmissionError,save,read,digest
from a11v09.s2.config import (ROOT,resolve_run_spec,derive_requirements,validate,load_spec,
    completion_missing,engine_hash)
from a11v09.s2.campaign import CampaignController
from a11v09.s2.evaluation import rank_rows
from a11v09.s2.task import EarlyStopState
from a11v09.s2.model_gateway import DeterministicTransport
from a11v09.s2.persistence import sync_boundary,restore_latest
from tools.export_result import export_result,verify_result
from tools.launch import gate,confirm_release
from tools.grade_sealed import verify_seal
from tests.s2.test_investigation import query

def evidence(name,value):
    if os.environ.get("A11_STAGE3_EVIDENCE"):save(Path(os.environ["A11_STAGE3_EVIDENCE"])/name,value)

class QueryOnce(DeterministicTransport):
    def __call__(self,role,model,payload,timeout):
        response=super().__call__(role,model,payload,timeout)
        if payload.get("phase")=="plan" and payload["state"]["decision_id"]=="D0001" and not payload.get("investigation",{}).get("current_round"):
            response["content"]=json.dumps(query())
        return response

def snapshot(c):
    return {"logical_requests":[(x["logical_key"],x["role"],x["purpose"],x.get("bucket"),x["status"]) for x in c.state["requests"].values()],
        "buckets":c.budget.snapshot()["by_bucket"],"slots":c.state["slots"],
        "versions":[(v,c.vm.get(v)["parent_id"],c.vm.admission(v)["status"]) for v in c.vm.list()],
        "evaluations":[(r["evaluation_id"],r["status"],r.get("policy_score"),r.get("frozen_code_sha256"),r.get("source_evaluation")) for r in sorted(c.evals.values(),key=lambda r:r["evaluation_id"])],
        "reflections":{k:v["status"] for k,v in c.state.get("reflections",{}).items()},
        "winner":read(c.work/"sealed/selection.json")["winner_id"]}

class Stage3(Case):
    def make(self,mode="pilot",task="jigsaw",name="work",overrides=None,features=None):
        spec=resolve_run_spec(task,mode,overrides=overrides)
        spec["execution"]="offline_fixture"
        if features:
            from a11v09.s2.config import normalize_v095
            spec["features"].update(features);normalize_v095(spec)
        return CampaignController.init(self.root/name,spec,clock=lambda:1000,campaign_id="CSTAGE3")

    def test_III01_config_and_cli(self):
        from a11v09.s2.adapters.registry import SPECS
        for task in SPECS:
            for alias in (task.alias,task.task_id):
                for mode in ("pilot","formal"):
                    spec=resolve_run_spec(alias,mode)
                    self.assertEqual(spec["task_id"],task.task_id)
                    self.assertEqual(spec["limits"]["calls"]["total"],96 if mode=="pilot" else 116)
                    self.assertEqual(derive_requirements(spec)["selection_tier"],"L1" if mode=="pilot" else "L2")
        config=self.root/"配置 文件.json"
        save(config,{"preset":"pilot","task_id":"jigsaw","evolution":{"max_l1_children":2},"limits":{"L1":{"max_calls":2}},"request_buckets":{"task_solve":8},"memory":{"mode":"OFF"}})
        spec=resolve_run_spec("jigsaw",None,config,{"max_children":1,"max_candidates":3})
        self.assertEqual((spec["evolution"]["max_l1_children"],spec["limits"]["L1"]["max_calls"],spec["memory"]["mode"]),(1,3,"OFF"))
        self.assertEqual(spec["limits"]["calls"]["task"],12)
        for patch_data in ({"preset":"formal"},{"task_id":"spooky"},{"bogus":True},{"request_buckets":{"task_solve":13}},{"limits":{"L1":{"train_ratio":.4}}},{"features":{"enable_l2":True}},{"features":{"allow_postseal_hidden":True}},{"evolution":{"min_valid_l2_children":2}},{"limits":{"calls":{"total":99}}},{"early_stop":{"stagnation_enabled":True}},{"limits":{"L1":{"max_calls":4}}},{"limits":{"campaign_seconds":43201}}):
            save(config,dict({"preset":"pilot"},**patch_data))
            with self.assertRaises((ConfigError,ValueError)):resolve_run_spec("jigsaw","pilot",config)
        save(config,{"memory":{"mode":"OFF"}})
        with self.assertRaises(ConfigError):resolve_run_spec("jigsaw",None,config)
        save(config,{"preset":"pilot","memory":{"mode":"OFF"}})
        env=dict(os.environ,PYTHONIOENCODING="utf-8",PYTHONPATH=str(ROOT)+os.pathsep+os.environ.get("PYTHONPATH",""))
        out=subprocess.check_output([sys.executable,"-B","-m","tools.launch","launch","--task","jigsaw","--mode","pilot","--config",config.name,"--dry-run"],cwd=self.root,env=env)
        preview=json.loads(out);self.assertEqual(preview["real_api_requests"],0);self.assertEqual(preview["effective_config"]["memory"]["mode"],"OFF")
        self.assertFalse((self.root/"outputs").exists());evidence("III01_dry_run.json",preview)
        self.assertEqual(load_spec(ROOT/"configs/s2/jigsaw.offline.json")["schema_version"],"9.3")

    def test_III02_jigsaw_pilot(self):
        c=self.make()
        self.assertEqual(c.run()["status"],"sealed",c.state.get("stop_reason"))
        self.assertEqual(len(c.state["slots"]),3)
        self.assertEqual(len(c.evals),4)
        self.assertTrue(all(r["tier"]=="L1" for r in c.evals.values()))
        self.assertEqual(c.budget.snapshot()["by_bucket"]["task_solve"]["used"],12)
        self.assertEqual(c.budget.snapshot()["by_bucket"]["task_reflect"]["used"],4)
        self.assertEqual(sum(r["purpose"]=="campaign_reflection" for r in c.state["requests"].values()),1)
        seal=read(c.work/"sealed/selection.json");self.assertEqual(seal["selection_tier"],"L1");self.assertEqual(seal["submissions"],[])
        self.assertFalse(seal["L2"])
        for folder in (c.work/"decisions").glob("*/context.json"):
            state=read(folder);self.assertNotIn("promote",state["allowed_actions"]);self.assertFalse(state["promotable"])
        with self.assertRaises(AdmissionError):c.service.evaluate("V000","L2")
        with self.assertRaises(RestoreConflict):gate(c)
        with self.assertRaises(IntegrityError):verify_seal(c.work/"sealed/selection.json")
        result=verify_result(export_result(c,self.root/"pilot-export"))
        self.assertEqual(result["status"],"COMPLETE")
        self.assertEqual(read(c.work/"reports/run_summary.json")["status"],"COMPLETE")
        evidence("III02_pilot.json",{"snapshot":snapshot(c),"seal":seal,"result":{k:v for k,v in result.items() if k!="files"}})

    def test_III03_formal_two_metrics(self):
        out={}
        for task in ("jigsaw","spooky"):
            c=self.make("formal",task,"formal-"+task)
            self.assertEqual(c.run()["status"],"sealed",c.state.get("stop_reason"))
            self.assertGreaterEqual(c.valid_children(),2)
            self.assertEqual(len(c.state["slots"]),5)
            self.assertEqual(c.evals["V000-L2"]["status"],"done")
            for r in c.evals.values():
                if r["tier"]=="L2":self.assertEqual(r["frozen_code_sha256"],c.evals[r["source_evaluation"]]["frozen_code_sha256"])
            self.assertFalse(any(x["role"]=="task" and not x["evaluation_id"].endswith("-L1") for x in c.state["requests"].values()))
            package=export_result(c,self.root/("export-"+task))
            result=verify_result(package)
            if task=="jigsaw":
                # A missing required receipt is not a valid COMPLETE archive, even if the outer inventory is rewritten.
                missing_ref="work/"+c.evals["V000-L2"]["policy_receipt_ref"]
                bad=self.root/"missing-l2.zip"
                with zipfile.ZipFile(package) as old,zipfile.ZipFile(bad,"w",zipfile.ZIP_DEFLATED) as new:
                    manifest=json.loads(old.read("manifest.json"));manifest["files"].pop(missing_ref)
                    for member in old.namelist():
                        if member not in (missing_ref,"manifest.json"):new.writestr(member,old.read(member))
                    new.writestr("manifest.json",json.dumps(manifest))
                with self.assertRaises(IntegrityError):verify_result(bad)
                evidence("III06_missing_receipt.json",{"removed":missing_ref,"verification":"rejected"})
            self.assertEqual(result["status"],"COMPLETE",result["missing_requirements"])
            out[task]={"snapshot":snapshot(c),"seal":read(c.work/"sealed/selection.json"),"result":{k:v for k,v in result.items() if k!="files"}}
        evidence("III03_formal.json",out)

    def test_III04_rank_and_stop(self):
        def row(vid,score,task="jigsaw",**kw):
            return dict({"version_id":vid,"tier":"L1","status":"done","common_hash":"x","task":task,"policy_score":score,"dev_best":1-score,"policy_receipt_ref":"r","policy_receipt_sha256":"h"},**kw)
        self.assertEqual(rank_rows([row("V000",.6),row("V001",.8)],"L1")["version_id"],"V001")
        self.assertEqual(rank_rows([row("V000",.8),row("V001",.8+1e-10)],"L1")["version_id"],"V000")
        self.assertEqual(rank_rows([row("V000",.6,"spooky"),row("V001",.8,"spooky")],"L1")["version_id"],"V000")
        self.assertIsNone(rank_rows([row("V001",.9,policy_receipt_ref=None)],"L1"))
        self.assertIsNone(rank_rows([row("V001",.9,tier="L2")],"L2"))
        with self.assertRaises(IntegrityError):rank_rows([row("V000",.6),row("V001",.8,common_hash="y")],"L1")
        pilot=EarlyStopState(stagnation_enabled=False)
        formal=EarlyStopState()
        for i in range(5):pilot.update(.3);formal.update(.3)
        self.assertEqual(pilot.stale_valid,formal.stale_valid);self.assertFalse(pilot.reasons());self.assertIn("dev_stagnation",formal.reasons())
        for i in range(3):pilot.update()
        self.assertIn("candidate_failures",pilot.reasons())

    def test_III05_recovery_boundaries(self):
        kwargs={"overrides":{"max_children":1,"max_candidates":2}}
        clean=self.make(name="clean",**kwargs);clean.gateway.transport=QueryOnce()
        self.assertEqual(clean.run()["status"],"sealed",clean.state.get("stop_reason"))
        c=self.make(name="interrupted",**kwargs);cuts=[]
        def reload(c):
            c=CampaignController(c.work,clock=lambda:1000);c.gateway.transport=QueryOnce();return c
        c=reload(c)
        def drive(c,obj,attr,predicate,after=True):
            original=getattr(obj,attr)
            def cut(*args,**kw):
                hit=predicate(args,kw)
                if hit and not after:raise KeyboardInterrupt()
                result=original(*args,**kw)
                if hit:raise KeyboardInterrupt()
                return result
            with patch.object(obj,attr,side_effect=cut):
                with self.assertRaises(KeyboardInterrupt):
                    for i in range(30):
                        if not c.step():break
            cuts.append(attr+(" after" if after else " before"))
            return reload(c)
        c=drive(c,c.service.task,"execute",lambda a,k:a[2]=="search")
        c=drive(c,c.gateway,"call",lambda a,k:a[1]=="task_reflection",False)
        c=drive(c,c.gateway,"call",lambda a,k:a[1]=="task_reflection")
        c=drive(c,c.gateway,"call",lambda a,k:a[3].endswith("query-0001"))
        c=drive(c,c.gateway,"call",lambda a,k:a[1]=="implementation")
        c=drive(c,c.changes,"stage",lambda a,k:True)
        c=drive(c,c.service,"seal_selection",lambda a,k:True)
        self.assertEqual(c.run()["status"],"sealed",c.state.get("stop_reason"))
        self.assertEqual(snapshot(c),snapshot(clean))
        # Verified cross-path recovery of the frozen effective config.
        c.paths["backup"]=str(self.root/"chain");sync_boundary(c,full=True)
        recovered=restore_latest(self.root/"chain",self.root/"new path",{"backup":str(self.root/"new-chain")})
        self.assertEqual(recovered.spec,c.spec);self.assertEqual(snapshot(recovered),snapshot(c))
        before=dict(recovered.state["requests"])
        p=export_result(recovered,self.root/"reexport");self.assertEqual(verify_result(p)["status"],"COMPLETE")
        self.assertEqual(recovered.state["requests"],before)
        env=dict(os.environ,PYTHONIOENCODING="utf-8",PYTHONPATH=str(ROOT)+os.pathsep+os.environ.get("PYTHONPATH",""))
        cmd=[sys.executable,"-B","-m","tools.launch","launch","--task","jigsaw","--resume-from",str(self.root/"chain"),"--dry-run"]
        self.assertEqual(json.loads(subprocess.check_output(cmd,env=env,cwd=self.root))["effective_config"],c.spec)
        conflict=subprocess.run(cmd+["--max-children","2"],env=env,cwd=self.root,capture_output=True)
        self.assertNotEqual(conflict.returncode,0);self.assertIn(b"resume override conflict",conflict.stderr)
        evidence("III05_recovery.json",{"cuts":cuts,"clean":snapshot(clean),"recovered":snapshot(recovered),"restore_origin":read(recovered.work/"restore_origin.json")})

    def test_III06_missing_gate_and_disabled(self):
        c=self.make(overrides={"max_children":0,"max_candidates":1},features={"task_reflection":False,"campaign_reflection":False,"meta_investigation":False,"programmable_policy":False})
        # First deterministic fixture response is deliberately truncated: no valid baseline => partial.
        self.assertEqual(c.run()["status"],"sealed")
        path=export_result(c,self.root/"partial");m=verify_result(path)
        self.assertEqual(m["status"],"PARTIAL");self.assertIn("valid_baseline_L1",m["missing_requirements"])
        self.assertNotIn("valid_baseline_L2",m["missing_requirements"])
        self.assertFalse(c.state.get("reflections"));self.assertFalse(any(r["purpose"]=="meta_explore" for r in c.state["requests"].values()))
        with self.assertRaises(RestoreConflict):confirm_release({"release_hash":"a"*64,"engine_hash":engine_hash()},c.spec,"x")
        formal=resolve_run_spec("jigsaw","formal")
        state={"status":"sealed","slots":["V001","V002","V003","V004","V005"],"evaluations":{},"requests":{}}
        self.assertIn("valid_baseline_L2",completion_missing(formal,state,{"winner_id":"V000"}))
        evidence("III06_partial.json",{"missing":m["missing_requirements"],"budget":m["budget"]})
