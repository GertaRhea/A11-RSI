from tests.s2.helpers import Case
from a11v09.core import read,save,AdmissionError
from a11v09.s2.behavior import summarize
from a11v09.s2.meta import fixture_meta,validate_plan

class RepairReproduction(Case):
    def test_A01_first_search_not_later_switch(self):
        c=self.controller();c.root()
        c.service.evaluate("V000","L1")
        r=c.vm.root/"V000/rationale.json";v=read(r)
        v["plan"]={"behavior_checks":[{"kind":"strategy_applied","when":"first_search","expected":"tree"}]}
        save(r,v)
        folder=c.service.path("V000","L1")
        history=[read(p) for p in sorted((folder/"attempts").glob("A*.json"))]
        history[1]["interventions"]=[{"kind":"strategy_applied","expected":"tree","verdict":"verified","event_id":"later","effective_strategy":"tree"}]
        actual=[x for x in summarize(c,"V000-L1",history)["checks"] if x.get("planned")][0]["verdict"]
        self.assertEqual(actual,"contradicted")
    def test_B01_shared_payload_contract(self):
        c=self.controller();c.root();c.service.evaluate("V000","L1")
        c.decisions(["create_child"],["V000-L1"])
        req=[read(p)["payload"] for p in (c.work/"requests").glob("*-payload.json")]
        plan=next(x for x in req if x.get("phase")=="plan")
        impl=next(x for x in req if x.get("phase")=="implement")
        self.assertEqual(plan["contract"],impl["contract"])
        self.assertEqual(plan["contract_hash"],impl["contract_hash"])
    def test_B02_integer_not_bool(self):
        c=self.controller();c.root();s=c.context.build([],["create_child"]);s.update(decision_id="D0001",eligible_parents=["V000"])
        p=fixture_meta({"phase":"plan","state":s})
        p["behavior_checks"]=[{"kind":"duplicate_skipped","when":"before_execute","expected":1}]
        with self.assertRaises(AdmissionError):validate_plan(p,s)

class CombinedController(Case):
    def test_C03_combined_controller(self):
        import json
        from a11v09.s2.model_gateway import DeterministicTransport
        from a11v09.s2.task import fixture_code
        from a11v09.s2.capabilities import examples
        from a11v09.s2.inheritance import delivered
        from a11v09.s2.behavior import request_fact
        from a11v09.core import IntegrityError
        ex=list(examples().values())
        writes=[w for e in ex for w in e["writes"]]
        checks=[w for e in ex for w in e["behavior_checks"]]+[{"kind":"seed_delivered","when":"first_draft","expected":"global_best"}]
        class Combined(DeterministicTransport):
            def __call__(self,role,model,payload,timeout):
                raw=super().__call__(role,model,payload,timeout)
                if role=="task":
                    n=payload["attempt_number"]
                    raw.update(content=fixture_code(3 if payload["version_id"]=="V001" else 2 if n<3 else 5),finish_reason="stop")
                elif payload["phase"]=="plan" and payload["state"]["decision_id"]=="D0002":
                    p=json.loads(raw["content"])
                    p.update(parent_id="V001",goal="combined",inheritance_mode="global_best",target_files=[w["path"] for w in writes],behavior_checks=checks)
                    p["options"][0].update(primary_module="hook",mechanism="before_plan")
                    raw["content"]=json.dumps(p)
                elif payload["phase"]=="implement" and payload["plan"]["goal"]=="combined":
                    p=json.loads(raw["content"])
                    p.update(writes=writes,extension_cases=[w for e in ex for w in e["extension_cases"]],policy_update=None)
                    raw["content"]=json.dumps(p)
                return raw
        c=self.controller();c.gateway.transport=Combined();c.root();c.service.evaluate("V000","L1")
        c.decisions(["create_child"],["V000-L1"])
        c.budget.claim_l1_slot("V001");c.service.evaluate("V001","L1")
        self.assertLess(c.evals["V000-L1"]["dev_best"],c.evals["V001-L1"]["dev_best"])
        c.decisions(["create_child"],["V001-L1"])
        c.budget.claim_l1_slot("V002");c.service.evaluate("V002","L1")
        folder=c.service.path("V002","L1")
        rows=[read(p) for p in sorted((folder/"attempts").glob("A*.json"))]
        self.assertEqual([x["strategy"] for x in rows[:3]],["greedy","tree","greedy"])
        r=read(c.vm.root/"V002/rationale.json")
        seed=r["inheritance"]
        self.assertEqual(seed["source_version"],"V000")
        self.assertEqual(r["plan"]["parent_id"],"V001")
        payloads=[request_fact(c,"V002-L1",row) for row in rows]
        self.assertTrue(delivered(payloads[0]["prompt"],seed))
        self.assertTrue(all("BEGIN SEED " not in v["prompt"] for v in payloads[1:]))
        summary=summarize(c,"V002-L1",rows)
        for check in checks:
            hit=next(v for v in summary["checks"] if v.get("planned") and all(v[k]==check[k] for k in check))
            self.assertEqual(hit["verdict"],"verified",hit)
        self.assertEqual(summary,summarize(c,"V002-L1",rows))
        subset=summarize(c,"V002-L1",rows[1:])
        self.assertEqual(next(v for v in subset["checks"] if v.get("planned") and v["kind"]=="strategy_applied")["verdict"],"unknown")
        path=c.work/"requests"/(rows[0]["request_ids"][0]+".json")
        old=path.read_bytes();path.write_bytes(old+b" ")
        with self.assertRaises(IntegrityError):summarize(c,"V002-L1",rows)
        path.write_bytes(old)
        import os
        if os.environ.get("A11_RC02_COMBINED_EVIDENCE"):
            save(os.environ["A11_RC02_COMBINED_EVIDENCE"],{"parent":"V001","seed":seed,"root_dev":c.evals["V000-L1"]["dev_best"],"parent_dev":c.evals["V001-L1"]["dev_best"],"attempts":[{"attempt":x["attempt_id"],"strategy":x["strategy"],"action":x["action"],"request_id":x["request_ids"][0]} for x in rows],"summary":summary})


class ContractActualRequests(Case):
    def test_B01_correction_and_repair(self):
        from a11v09.s2.model_gateway import DeterministicTransport
        import json
        class Transport(DeterministicTransport):
            def __call__(self,role,model,payload,timeout):
                raw=super().__call__(role,model,payload,timeout)
                if role=="meta" and payload["phase"]=="plan" and payload["state"]["decision_id"]=="D0002" and not payload.get("correction"):
                    p=json.loads(raw["content"]);p["behavior_checks"]=[{"kind":"duplicate_skipped","when":"before_execute","expected":1}];raw["content"]=json.dumps(p)
                return raw
        c=self.controller();c.root();c.gateway.transport=Transport()
        c.service.evaluate("V000","L1")
        c.decisions(["create_child"],["V000-L1"])
        c.budget.claim_l1_slot("V001");c.service.evaluate("V001","L1")
        c.decisions(["create_child"],["V001-L1"])
        payloads=[read(p)["payload"] for p in (c.work/"requests").glob("*-payload.json")]
        req=[p for p in payloads if (p.get("state") or p.get("plan") or {}).get("decision_id")=="D0002"]
        self.assertEqual(len(req),4)
        self.assertEqual(len({x["contract_hash"] for x in req}),1)
        self.assertEqual(len({x["catalog_hash"] for x in req}),1)
        self.assertTrue(all(x["contract"]==req[0]["contract"] for x in req))
        self.assertTrue(any(p.get("correction") for p in req))
        self.assertTrue(any(p.get("repair") for p in req))
