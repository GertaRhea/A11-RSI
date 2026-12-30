"""RC04 offline HTTP-boundary regressions. All credentials are fresh synthetic values."""
import copy,csv,io,json,os,shutil,subprocess,tempfile,unittest,uuid
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError,URLError
from urllib.request import OpenerDirector
from a11v09.core import save,read,digest,sha,ConfigError,IntegrityError,RestoreConflict,BudgetExhausted
from a11v09.s2.config import ROOT,BASE,load_spec,validate_models
from a11v09.s2.campaign import CampaignController
from a11v09.s2.model_gateway import OfficialTransport,DeterministicTransport,normalize_usage,legacy_path
from a11v09.s2.openrouter_transport import TransportError,ENDPOINT,NoRedirects
from a11v09.s2.persistence import restore_latest
from a11v09.s2.report import aggregate_usage,export_campaign
from a11v09.s2.credentials import non_api_env,unset_property
from tools.launch import authorize_models,verify_gate,release_hash
from tools.probe_api import reserve_probe_call,run_probe,ProbeTransport
from tools.export_result import export_result
from analyze import analyze
legacy_path()
from a11v08 import transport as ds

REAL_SUBPROCESS_RUN=subprocess.run

class FakeHTTP:
    """Replace actual open() only; both real request builders and response parsers run."""
    def __init__(self,case):
        self.case=case;self.calls=[];self.fault=None;self.override={};self.costs=[]
    def open(self,opener,request,timeout=None,**kw):
        url=request.full_url;role="meta" if url==ENDPOINT else "task"
        self.case.assertIn(url,(ENDPOINT,"https://api.deepseek.com/v1/chat/completions"))
        cfg=BASE["models"][role];body=json.loads(request.data);payload=json.loads(body["messages"][0]["content"])
        self.case.assertEqual(request.get_method(),"POST")
        self.case.assertEqual(request.get_header("Authorization"),"Bearer "+self.case.keys[cfg["credential_env"]])
        self.case.assertEqual(body["model"],cfg["model"]);self.case.assertEqual(body["max_tokens"],cfg["max_output_tokens"])
        self.case.assertIs(body["stream"],False);self.case.assertGreater(timeout,0);self.case.assertLessEqual(timeout,600)
        self.case.assertNotIn("models",body)
        if role=="meta":
            self.case.assertEqual(body["reasoning"],{"effort":"high"})
            self.case.assertEqual(body["provider"],{"max_price":{"prompt":2,"completion":10},"allow_fallbacks":False,"require_parameters":True})
            self.case.assertTrue(any(isinstance(h,NoRedirects) for h in opener.handlers))
        else:
            self.case.assertEqual(body["thinking"],{"type":"enabled"});self.case.assertNotIn("reasoning",body)
        self.calls.append({"role":role,"body":body,"timeout":timeout,"payload":payload})
        fault=self.fault
        if callable(fault):fault=fault(role,payload)
        if isinstance(fault,int):raise HTTPError(url,fault,"synthetic",{"Retry-After":"600"},None)
        if fault=="timeout":raise TimeoutError()
        if fault=="disconnect":raise URLError("synthetic disconnect")
        if fault=="bad_json":return io.BytesIO(b"not json")
        if fault=="error200":return io.BytesIO(json.dumps({"error":{"code":429}}).encode())
        if fault=="no_choices":return io.BytesIO(b'{"model":"x"}')
        if payload.get("phase") in ("plan","implement") or role=="task" and "attempt_number" in payload:
            result=DeterministicTransport()(role,cfg["model"],payload,timeout)
            content=result["content"];finish=result["finish_reason"]
        else:content="test only";finish="stop"
        usage={"prompt_tokens":12,"completion_tokens":9,"completion_tokens_details":{"reasoning_tokens":4},
               "prompt_tokens_details":{"cached_tokens":0},"prompt_cache_hit_tokens":0,"prompt_cache_miss_tokens":12}
        if role=="meta" and self.costs:
            cost=self.costs.pop(0)
            if cost is not None:usage["cost"]=cost
        elif role=="meta":usage["cost"]=.01
        raw={"model":cfg["model"],"id":"fake-"+str(len(self.calls)),"system_fingerprint":"fp-"+role,"provider":"route-"+role,
             "choices":[{"finish_reason":finish,"message":{"content":content,"reasoning":self.case.reasoning,"reasoning_details":[self.case.reasoning]}}],"usage":usage}
        raw.update(self.override)
        return io.BytesIO(json.dumps(raw).encode())
    def child(self,cmd,**kwargs):
        if Path(cmd[-1]).name!="transport.py":return REAL_SUBPROCESS_RUN(cmd,**kwargs)
        input,timeout,env=(kwargs[k] for k in ("input","timeout","env"))
        self.case.assertEqual(Path(cmd[-1]).name,"transport.py")
        self.case.assertEqual(env["DEEPSEEK_API_KEY"],self.case.keys["DEEPSEEK_API_KEY"])
        self.case.assertNotIn("OPENROUTER_API_KEY",env)
        profile,prompt,inner=json.loads(input)
        self.case.assertEqual(profile["max_retries"],0);self.case.assertEqual(inner,timeout)
        with patch.dict(os.environ,env,clear=True):
            try:result=ds._call(profile,prompt,inner)
            except ds.ModelError as exc:result={"error":exc.category,"retry_after":exc.retry_after}
            except (ValueError,KeyError,TypeError):return subprocess.CompletedProcess(cmd,1,b"",b"")
            return subprocess.CompletedProcess(cmd,0,json.dumps(ds.redact(result,env["DEEPSEEK_API_KEY"])).encode(),b"")

class DualModels(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.keys={k:uuid.uuid4().hex for k in ("OPENROUTER_API_KEY","DEEPSEEK_API_KEY")};self.reasoning=uuid.uuid4().hex
        self.http=FakeHTTP(self)
        for p in (patch.dict(os.environ,{**non_api_env(),**self.keys},clear=True),patch.object(OpenerDirector,"open",new=lambda opener,request,timeout=None,**kw:self.http.open(opener,request,timeout,**kw)),patch.object(ds.subprocess,"run",side_effect=self.http.child)):
            p.start();self.addCleanup(p.stop)
    def controller(self,name,backup=False):
        paths=None
        if backup:
            paths=self.root/(name+"-paths.json");save(paths,{"backup":str(self.root/(name+"-backup"))})
        c=CampaignController.init(self.root/name,ROOT/"configs/s2/may.offline.json",paths);c.gateway.transport=OfficialTransport(c.spec["models"]);return c
    def no_secret(self,root):
        for p in root.rglob("*"):
            if p.is_file():
                data=p.read_bytes()
                for value in (*self.keys.values(),self.reasoning):self.assertNotIn(value.encode(),data,p.name)
    def test_request_contract_and_timeout(self):
        t=OfficialTransport(BASE["models"])
        m=t("meta",BASE["models"]["meta"]["model"],{"message":"unchanged"},37)
        d=t("task",BASE["models"]["task"]["model"],{"message":"unchanged"},41)
        self.assertEqual([x["timeout"] for x in self.http.calls],[37,41]);self.assertEqual(m["route_provider"],"route-meta")
        self.assertEqual(m["content"],"test only");self.assertNotIn(self.reasoning,json.dumps(m));self.assertNotIn(self.reasoning,json.dumps(d))
        c=self.controller("deadline");c.state["deadline"]=c.clock()+19
        c.gateway.call("meta","test",{},"short",timeout=100)
        self.assertLessEqual(self.http.calls[-1]["timeout"],19)
        self.no_secret(c.work)
    def test_config_and_no_network_guards(self):
        for role,field,value in (("meta","profile","deepseek_official"),("meta","model","wrong"),("meta","effort","low"),("meta","max_output_tokens",4096),("task","credential_env","OPENROUTER_API_KEY"),("task","thinking",False)):
            models=copy.deepcopy(BASE["models"]);models[role][field]=value
            with self.assertRaises(ConfigError):validate_models(models)
        with self.assertRaises(ConfigError):validate_models({"meta":BASE["models"]["meta"]})
        c=CampaignController.init(self.root/"offline",ROOT/"configs/s2/may.offline.json")
        with patch.dict(os.environ,{},clear=True):
            c.gateway.call("task","generate",{"attempt_number":2},"test","V000-L1")
            for role in ("meta","task"):
                with self.assertRaises(TransportError):OfficialTransport(BASE["models"])(role,BASE["models"][role]["model"],{},10)
            with self.assertRaises(RestoreConflict):authorize_models(BASE,True,False)
            report=run_probe(self.root/"probe-blocked",False,5);self.assertEqual(report["actual_requests"],0)
        self.assertEqual(self.http.calls,[])
        with patch.dict(os.environ,{"DEEPSEEK_API_KEY":self.keys["DEEPSEEK_API_KEY"]},clear=True),patch("tools.launch.getpass.getpass",return_value=self.keys["OPENROUTER_API_KEY"]) as prompt:
            authorize_models(BASE,True,True);self.assertEqual(prompt.call_count,1);self.assertIn("OPENROUTER_API_KEY",prompt.call_args.args[0])
    def test_meta_plan_implementation_and_task_ledger(self):
        c=self.controller("round");c.root();c.service.evaluate("V000","L1");c.service.evaluate("V000","L2")
        before=c.budget.snapshot()["used"]["task"]
        self.assertEqual(c.decisions(["create_child"],["V000-L1","V000-L2"]),"create_child")
        child=c.vm.list()[-1];c.budget.claim_l1_slot(child);c.service.evaluate(child,"L1")
        self.assertGreater(c.budget.snapshot()["used"]["task"],before)
        rows=list(c.state["requests"].values());self.assertEqual([r["purpose"] for r in rows if r["role"]=="meta"],["analysis","implementation"])
        for row in rows:
            rec=read(c.work/"requests"/(row["request_id"]+".json"));self.assertEqual(rec["returned_model"],BASE["models"][row["role"]]["model"]);self.assertEqual(rec["profile"],BASE["models"][row["role"]]["profile"])
        self.assertEqual(c.state["provider_identity"]["meta"]["returned_model"],BASE["models"]["meta"]["model"])
        self.assertEqual(c.state["provider_identity"]["task"]["returned_model"],BASE["models"]["task"]["model"])
        self.assertEqual(c.budget.snapshot()["used"]["total"],len(self.http.calls));self.no_secret(c.work)
    def test_http_errors_no_repair(self):
        # Only baseline fixture state is cloned; actual HTTP parser is used
        # throughout each Meta decision and exception propagates to controller.
        base=CampaignController.init(self.root/"baseline",ROOT/"configs/s2/may.offline.json");base.root();base.service.evaluate("V000","L1");base.service.evaluate("V000","L2")
        for fault,expected in ((401,"unauthorized"),(402,"insufficient_balance"),(403,"forbidden"),(429,"rate_limited"),(503,"unknown_transport"),("timeout","unknown_transport"),("disconnect","unknown_transport"),("bad_json","unknown_transport"),("no_choices","unknown_transport"),("error200","rate_limited")):
            with self.subTest(fault=fault):
                p=self.root/("failure-"+str(fault));shutil.copytree(base.work,p);c=CampaignController(p);c.gateway.transport=OfficialTransport(c.spec["models"])
                self.http.fault=lambda role,payload,f=fault:f if payload.get("phase")=="implement" else None
                before=len(self.http.calls)
                with self.assertRaises(RestoreConflict):c.decisions(["create_child"],["V000-L1","V000-L2"])
                self.assertEqual(len(self.http.calls)-before,2)
                rows=[r for r in c.state["requests"].values() if r["purpose"] in ("implementation","repair")]
                self.assertEqual(len(rows),1);self.assertEqual(rows[0]["error_type"],expected)
                if fault==429:
                    self.assertEqual(rows[0]["retry_after"],600)
                    with self.assertRaises(RestoreConflict):c.budget.reconcile(rows[0]["request_id"],retry=True)
                self.assertEqual(c.state["pending_decision"],"D0001");self.assertFalse((p/"decisions/D0001/result-0.json").exists())
                before=len(self.http.calls)
                with self.assertRaises(RestoreConflict):c.decisions(["create_child"],["V000-L1","V000-L2"])
                self.assertEqual(len(self.http.calls),before)
    def test_truncated_empty_and_redirect(self):
        c=self.controller("truncate");self.http.override={"choices":[{"finish_reason":"length","message":{"content":"","reasoning":self.reasoning}}]}
        x=c.gateway.call("meta","test",{},"x")
        self.assertEqual(x["finish_reason"],"length");self.assertEqual(x["content"],"");self.assertEqual(x["usage"]["actual_cost"],.01);self.assertEqual(c.budget.snapshot()["used"]["meta"],1)
        self.http.override={"choices":[{"finish_reason":"stop","message":{"content":None,"reasoning":self.reasoning}}]}
        y=c.gateway.call("meta","test",{},"y");self.assertEqual(y["content"],"")
        from a11v08.group import parse_code
        self.assertIsNone(parse_code(y)[1])
        self.assertIsNone(NoRedirects().redirect_request(None,None,302,"",{}, "https://elsewhere.invalid"))
        self.no_secret(c.work)
    def test_crosspath_crash_windows(self):
        for point in ("sending","pre-settle","pre-identity"):
            with self.subTest(point=point):
                c=self.controller(point,True);deadline=c.state["deadline"];calls=len(self.http.calls)
                target,attr=(c.budget,"mark_sent") if point=="sending" else (c.budget,"settle") if point=="pre-settle" else (c.gateway,"verify_provider")
                original=getattr(target,attr)
                def crash(*args,**kwargs):
                    if point=="sending":original(*args,**kwargs)
                    raise RuntimeError("simulated interruption")
                with patch.object(target,attr,side_effect=crash):
                    with self.assertRaises(RuntimeError):c.gateway.call("meta","test",{},"once")
                sent=len(self.http.calls)-calls;self.assertEqual(sent,int(point!="sending"))
                r=restore_latest(self.root/(point+"-backup"),self.root/(point+"-new"),{"backup":str(self.root/(point+"-new-backup"))})
                r.gateway.transport=OfficialTransport(r.spec["models"])
                self.assertEqual(r.state["deadline"],deadline);self.assertEqual(r.budget.snapshot()["used"]["meta"],1)
                if point=="sending":
                    with self.assertRaises(RestoreConflict):r.gateway.call("meta","test",{},"once")
                else:
                    receipt=r.gateway.call("meta","test",{},"once")
                    self.assertEqual(receipt["returned_model"],BASE["models"]["meta"]["model"]);self.assertEqual(r.state["provider_identity"]["meta"]["returned_model"],BASE["models"]["meta"]["model"])
                self.assertEqual(len(self.http.calls),calls+sent);self.no_secret(r.work)
    def test_first_model_mismatch_and_role_fingerprint(self):
        for value in ("unexpected-model",None):
            c=self.controller("mismatch-"+str(value));self.http.override={"model":value}
            with self.assertRaises(RestoreConflict):c.gateway.call("meta","test",{},"mismatch")
            self.assertTrue(c.state["provider_identity_changed"]);self.assertEqual(c.budget.snapshot()["used"]["meta"],1)
        self.http.override={};c=self.controller("known")
        c.gateway.call("meta","test",{},"meta");c.gateway.call("task","test",{},"task","V000-L1")
        self.http.override={"system_fingerprint":None};c.gateway.call("meta","test",{},"unknown-fp")
        self.assertEqual(c.state["provider_identity"]["meta"]["service_fingerprint"],"fp-meta")
        self.http.override={"system_fingerprint":"changed"}
        with self.assertRaises(RestoreConflict):c.gateway.call("meta","test",{},"changed-fp")
        self.assertEqual(c.state["provider_identity"]["task"]["service_fingerprint"],"fp-task")
    def test_old_protocol_and_gate_refused(self):
        for field,value in (("model","wrong"),("profile","deepseek_official"),("effort","low"),("max_output_tokens",4096),("timeout",599)):
            c=self.controller("contract-"+field);spec=copy.deepcopy(c.spec);spec["models"]["meta"][field]=value;save(c.work/"protocol.json",spec)
            with self.assertRaises((ConfigError,RestoreConflict)):CampaignController(c.work)
        c=self.controller("old");spec=copy.deepcopy(c.spec);spec["models"]["meta"]=dict(spec["models"]["task"]);save(c.work/"protocol.json",spec)
        with self.assertRaises(ConfigError):CampaignController(c.work)
        gate={"schema":"9.3-smoke-1","status":"passed","audit":{"status":"passed"},"engine_hash":c.state["identity"]["engine_hash"],"release_hash":release_hash(),"model_contract":digest(BASE["models"])}
        gate["receipt_hash"]=digest(gate);p=self.root/"gate.json";save(p,gate)
        with self.assertRaises(RestoreConflict):verify_gate(p,BASE)
    def test_cost_coverage_and_partial_analyzer(self):
        c=self.controller("cost");c.root();self.http.costs=[.01,.02,None]
        for i in range(3):c.gateway.call("meta","test",{},str(i))
        c.gateway.call("meta","test",{},"0") # cached, no double count
        c.gateway.call("task","test",{},"task","V000-L1")
        c.state["status"]="paused";c.commit()
        export_campaign(c)
        with (c.work/"reports/usage_summary.csv").open(encoding="utf-8-sig") as f:rows={r["role"]:r for r in csv.DictReader(f)}
        self.assertEqual(rows["meta"]["actual_cost_usd"],"0.03");self.assertEqual(rows["meta"]["actual_cost_usd_coverage"],"2");self.assertEqual(rows["meta"]["calls"],"3")
        self.assertEqual(rows["task"]["actual_cost_usd"],"");self.assertEqual(rows["task"]["actual_cost_usd_coverage"],"0")
        self.assertEqual(normalize_usage({"cost":0,"prompt_tokens_details":{"cached_tokens":0},"completion_tokens":10,"completion_tokens_details":{"reasoning_tokens":8}},"openrouter")["actual_cost"],0)
        out=self.root/"results";out.mkdir();p=export_result(c,out);shutil.copyfile(p,out/"duplicate.zip")
        analyze(out,self.root/"analysis")
        with (self.root/"analysis/resource_usage.csv").open(encoding="utf-8-sig") as f:rows=list(csv.DictReader(f))
        self.assertEqual(len(rows),2);self.assertEqual(next(r for r in rows if r["role"]=="meta")["actual_cost_usd"],"0.03")
        self.no_secret(c.work)
        import zipfile
        with zipfile.ZipFile(p) as z:
            for name in z.namelist():
                data=z.read(name)
                for marker in (*self.keys.values(),self.reasoning):self.assertNotIn(marker.encode(),data)
    def test_global_probe_budget_and_unresolved(self):
        p=self.root/"ledger.json";save(p,[{"number":1,"status":"sending"}])
        t=ProbeTransport(OfficialTransport(BASE["models"]),path=p)
        with self.assertRaises(RestoreConflict):t("meta",BASE["models"]["meta"]["model"],{},20)
        self.assertEqual(len(self.http.calls),0)
        save(p,[{"number":i+1,"status":"received"} for i in range(5)])
        with self.assertRaises(BudgetExhausted):reserve_probe_call(p)
        self.assertEqual(len(self.http.calls),0)
    def test_credentials_isolation_contract(self):
        self.assertTrue(all(k not in non_api_env() for k in self.keys));self.assertTrue(all(k in unset_property() for k in self.keys))
        from a11v08 import sandbox
        log=self.root/"log"
        # Inspect the actual Popen command/env without executing systemd/bwrap.
        with patch.object(sandbox,"base_command",return_value=(["bwrap","--clearenv","--unshare-all"],"python")),patch.object(sandbox.os,"sched_getaffinity",return_value={0,1},create=True),patch.object(sandbox.subprocess,"Popen") as proc:
            proc.return_value.wait.return_value=0
            sandbox.execute(self.root/"code",self.root/"data",self.root/"output",log,1,1,credential_canary=True)
            env=proc.call_args.kwargs["env"];self.assertIn("--clearenv",proc.call_args.args[0])
            for k,v in self.keys.items():self.assertIn(k,env);self.assertNotEqual(env[k],v)
            sandbox.execute(self.root/"code",self.root/"data",self.root/"output",log,1,1)
            self.assertTrue(all(k not in proc.call_args.kwargs["env"] for k in self.keys))
        # T26 real tool/hook qualification asserts both credentials hidden.
        src=(ROOT/"a11v09/t26.py").read_text();self.assertGreaterEqual(src.count("OPENROUTER_API_KEY"),3)
        self.assertIn("--clearenv",(ROOT/"a11v09/sandbox.py").read_text())
if __name__=="__main__":unittest.main()
