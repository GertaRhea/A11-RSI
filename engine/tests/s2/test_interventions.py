from tests.s2.helpers import Case
from a11v09.s2.interventions import strategy_decision,duplicate_decision
from a11v09.s2.task import next_action
from a11v09.core import read

def effect(id,action,priority=0,event="before_plan"):
    return {"id":id,"hook":id,"priority":priority,"event":event,"effect":action}
class Interventions(Case):
    def test_C01_C02_selection(self):
        e=[effect("b",{"switch_strategy":"independent"},2),effect("a",{"switch_strategy":"tree"},1)]
        strategy,rows=strategy_decision("greedy",e)
        self.assertEqual(strategy,"tree");self.assertEqual(rows[1]["reason"],"conflict")
        self.assertEqual(strategy_decision("greedy",[])[0],"greedy")
        self.assertEqual(strategy_decision("oneshot",e)[0],"oneshot")
        self.assertEqual(strategy_decision("independent",e,True)[0],"independent")
        self.assertEqual(strategy_decision("greedy",[effect("a",{"suggested_strategy":"tree"})])[0],"greedy")
        self.assertEqual(strategy_decision("greedy",[effect("a",{"switch_strategy":"oneshot"})])[0],"greedy")
    def test_C03_C04_duplicate_match(self):
        c=self.controller();c.root();c.service.evaluate("V000","L1")
        row=next(r for r in (read(p) for p in sorted((c.service.path("V000","L1")/"attempts").glob("A*.json"))) if r["valid"])
        e=[effect("dup",{"skip_duplicate":True},event="before_execute")]
        self.assertEqual(duplicate_decision(c,"V000-L1",row,[row],e)["verdict"],"verified")
        self.assertEqual(duplicate_decision(c,"V001-L1",row,[row],e)["reason"],"no_successful_exact_match")
        self.assertEqual(duplicate_decision(c,"V000-L1",row,[dict(row,valid=False)],e)["reason"],"no_successful_exact_match")
        skip=dict(row,status="skipped_duplicate",valid=False,dev_score=None)
        action=next_action("greedy",[row,skip])
        self.assertEqual(action,{"action":"improve","parent_attempt":row["attempt"]})

    def test_C03_C05_controller_skip_and_restore(self):
        from a11v09.s2.model_gateway import DeterministicTransport
        from a11v09.s2.task import fixture_code
        from unittest.mock import patch
        from a11v09.s2.campaign import CampaignController
        class SameTransport(DeterministicTransport):
            def __call__(self,role,model,payload,timeout):
                result=super().__call__(role,model,payload,timeout)
                if role=="task":result.update(content=fixture_code(2),finish_reason="stop")
                return result
        c=self.controller();c.root();c.gateway.transport=SameTransport()
        def hooks(vid,eid,event,n,view):
            if event=="before_execute":return [effect("dup"+str(n),{"skip_duplicate":True},event=event)]
            if event=="before_plan" and n==2:return [effect("switch2",{"switch_strategy":"tree"})]
            return []
        with patch.object(c.service.task,"hooks",side_effect=hooks):
            r=c.service.evaluate("V000","L1")
        self.assertEqual(r["valid_candidates"],1)
        folder=c.service.path("V000","L1")
        attempts=[read(p) for p in sorted((folder/"attempts").glob("A*.json"))]
        self.assertEqual(attempts[1]["strategy"],"tree")
        self.assertEqual(attempts[2]["strategy"],"greedy")
        self.assertTrue(all(x["status"]=="skipped_duplicate" and x["dev_score"] is None and not x["execution_ids"] for x in attempts[1:]))
        self.assertEqual(len(attempts),4)
        self.assertEqual(c.budget.snapshot()["used"]["task"],4)
        c.service.verify_receipt(r)

    def test_R03_R04_reevaluate_restore_and_R05_export(self):
        from a11v09.s2.campaign import CampaignController
        from a11v09.s2.report import backup,restore
        from a11v09.core import IntegrityError
        from tools.export_result import export_result,verify_result
        import json,zipfile
        c=self.controller();c.root();r=c.service.evaluate("V000","L1")
        before=c.state["requests"].copy()
        new=CampaignController(c.work);self.assertEqual(new.service.evaluate("V000","L1"),r)
        b=backup(c,self.root/"backup");restore(b,self.root/"recovered")
        recovered=CampaignController(self.root/"recovered/work")
        self.assertEqual(recovered.state["requests"],before)
        self.assertEqual(recovered.service.verify_receipt(r),r)
        artifact=export_result(c,self.root/"result");verify_result(artifact)
        altered=self.root/"missing.zip";name="work/"+r["behavior_summary_ref"]
        with zipfile.ZipFile(artifact) as src,zipfile.ZipFile(altered,"w") as dst:
            m=json.loads(src.read("manifest.json"));m["files"].pop(name)
            for n in src.namelist():
                if n not in (name,"manifest.json"):dst.writestr(n,src.read(n))
            dst.writestr("manifest.json",json.dumps(m))
        with self.assertRaises(IntegrityError):verify_result(altered)

    def test_C_active_contract_fixture_admission(self):
        from a11v09.s2.model_gateway import DeterministicTransport
        from a11v09.s2.task import fixture_code
        import json
        class ActiveTransport(DeterministicTransport):
            def __call__(self,role,model,payload,timeout):
                raw=super().__call__(role,model,payload,timeout)
                if role=="task":
                    raw.update(content=fixture_code(2),finish_reason="stop")
                elif payload["phase"]=="plan":
                    p=json.loads(raw["content"]);p["goal"]="fixture active hooks"
                    p["target_files"]=["hooks/switch.py","hooks/switch.json","hooks/skip.py","hooks/skip.json"]
                    p["options"][0].update(primary_module="hook",mechanism="before_plan")
                    raw["content"]=json.dumps(p)
                else:
                    change=json.loads(raw["content"]);writes=[];cases=[]
                    for id,event,key,value,source,typ in (
                      ("switch","before_plan","switch_strategy","tree",'def handle(view):\n    return {"switch_strategy": "tree"}\n',"string"),
                      ("skip","before_execute","skip_duplicate",True,'def handle(view):\n    return {"skip_duplicate": True}\n',"boolean")):
                        spec={"id":id,"code":id+".py","event":event,"priority":1,"timeout":2,"max_output":1024,"resources":["train_summary"],"input_schema":"object","output_schema":"object","contract":{"input":{"type":"object","properties":{"attempt_number":{"type":"integer"}}},"output":{"type":"object","properties":{key:{"type":typ}}}}}
                        writes += [{"path":"hooks/"+id+".py","reason":"fixture","content":source},{"path":"hooks/"+id+".json","reason":"fixture","content":json.dumps(spec)}]
                        cases.append({"kind":"hook","id":id,"cases":{name:{"input":{"attempt_number":n},"expected":{key:value}} for name,n in (("normal",1),("boundary",0),("special",2))}})
                    change.update(writes=writes,extension_cases=cases);raw["content"]=json.dumps(change)
                return raw
        c=self.controller();c.root();c.service.evaluate("V000","L1")
        c.gateway.transport=ActiveTransport()
        c.decisions(["create_child"],["V000-L1"]);vid=c.vm.list()[-1]
        self.assertEqual(c.vm.admission(vid)["status"],"passed")
        c.budget.claim_l1_slot(vid);r=c.service.evaluate(vid,"L1")
        rows=[read(p) for p in sorted((c.service.path(vid,"L1")/"attempts").glob("A*.json"))]
        self.assertEqual(rows[0]["strategy"],"tree")
        self.assertEqual(rows[1]["status"],"skipped_duplicate")
        self.assertEqual(r["valid_candidates"],1)
