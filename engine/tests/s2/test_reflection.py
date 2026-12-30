"""Independent Stage 1 fixture suite; never runs a real model or dataset."""
import json, unittest
from unittest.mock import patch
from pathlib import Path
from tests.s2.helpers import Case
from a11v09.core import save, read, sha, digest, BudgetExhausted, RestoreConflict, AdmissionError
from a11v09.s2.campaign import CampaignController
from a11v09.s2.model_gateway import DeterministicTransport
from a11v09.s2.reflection import ensure_reflection, build_version_input, missing_reflections
from a11v09.s2.behavior import assert_task_safe, attempt_facts, group_attempts, summarize_search, prediction_delta
from a11v09.s2.budget import request_bucket

class Stage1(Case):
    def make(self, enabled=True, profile="formal", recording=True, children=0):
        config=self.root/"config.json"
        save(config,{"preset":"offline","task_id":"jigsaw","evolution":{"max_l1_children":children},
                     "stage1":{"recording":recording,"reflection":enabled,"budget_profile":profile}})
        return CampaignController.init(self.root/("work-"+str(len(list(self.root.glob("work-*"))))),config)

    def completed_l1(self):
        c=self.make();c.root();c.service.evaluate("V000","L1");return c

    def test_I01_facts_missing_and_AST(self):
        rows=[attempt_facts({"attempt_id":"A01","dev_score":.4,"valid":True},{"source":"x=1 # a","prompt":"same"}),
              attempt_facts({"attempt_id":"A02","dev_score":.4,"valid":True},{"source":"x = 1","prompt":"same"}),
              attempt_facts({"attempt_id":"A03"},{"source":"x=("}),attempt_facts({"attempt_id":"A04"})]
        g=group_attempts(rows)
        self.assertEqual((g["ast_sha256"]["distinct"],g["ast_sha256"]["available_count"],g["ast_sha256"]["missing_count"]),(1,2,2))
        self.assertEqual(g["dev_file_sha256"]["distinct"],0)
        self.assertTrue(summarize_search(rows)["same_prompt_counterexamples"])
        self.assertNotEqual(attempt_facts({},{"source":"'doc a'"})["ast_sha256"],attempt_facts({},{"source":"'doc b'"})["ast_sha256"])
        a=b"id,x,y\na,0.1,0.4\nb,0.2,0.3\n";b=b"id,x,y\nb,0.2,0.3\na,0.3,0.4\n"
        d=prediction_delta(a,b);self.assertEqual(d["changed_rows"],1);self.assertAlmostEqual(d["max_absolute_delta"],.2)
        self.assertEqual(prediction_delta(a,b.replace(b"id,x,y",b"id,y,x"))["status"],"unknown")

    def test_I02_current_projection_and_boundary(self):
        c=self.completed_l1()
        # Synthetic policy value intentionally differs from public Dev.
        p=c.evals["V000-L1"]["policy_score"]
        for marker in ("policy_score: 0.12345","hidden_labels: MARKER","evaluator/private.csv","Independent score: "+format(p,".5f")):
            with self.assertRaises(AdmissionError):assert_task_safe(c,marker,"test")
        payload=build_version_input(c,"V000-L1")
        self.assertNotIn("policy_score",json.dumps(payload))
        self.assertNotIn("dev_labels.csv",json.dumps(payload))
        self.assertEqual(len(payload["attempts"]),5)
        state=c.context.build(["V000-L1","V000-L1"],["record_only"])
        self.assertEqual([x["version_id"] for x in state["focus_nodes"]],["V000"])
        self.assertEqual(len(state["focus_nodes"][0]["attempts"]),5)
        self.assertIsNotNone(state["tree_summary"][0]["evidence"]["search"])
        self.assertEqual(state["state_hash"],digest({k:v for k,v in state.items() if k!="state_hash"}))

    def test_I03_budget_partition_and_reservation(self):
        c=self.make()
        for i in range(29):c.budget.reserve("meta","analysis",f"p{i}",str(i))
        with self.assertRaises(BudgetExhausted):c.budget.reserve("meta","analysis","overflow","hash")
        for i in range(50):c.budget.reserve("meta","meta_explore",f"e{i}",str(i))
        with self.assertRaises(BudgetExhausted):c.budget.reserve("meta","meta_explore","extra","hash")
        self.assertEqual(c.budget.snapshot()["by_bucket"]["meta_base"]["remaining"],1)
        for role,purpose,bucket in (("meta","analysis","meta_base"),("meta","implementation","meta_base"),("meta","repair","meta_base"),("meta","campaign_reflection","meta_base"),("meta","meta_explore","meta_explore"),("task","generate","task_solve"),("task","task_reflection","task_reflect")):
            self.assertEqual(request_bucket(role,purpose),bucket)
        self.assertEqual(self.make(profile="pilot").budget.snapshot()["remaining"]["total"],96)

    def test_I03_reflection_once_after_five_solves(self):
        c=self.completed_l1()
        before=c.memory["bank_hash"];r=ensure_reflection(c,"version","V000-L1")
        self.assertEqual(r["status"],"complete")
        self.assertEqual(c.budget.snapshot()["by_bucket"]["task_solve"]["used"],5)
        self.assertEqual(c.budget.snapshot()["by_bucket"]["task_reflect"]["used"],1)
        c2=CampaignController(c.work);self.assertEqual(ensure_reflection(c2,"version","V000-L1"),r)
        self.assertEqual(len(c2.state["requests"]),6)
        self.assertEqual(c2.memory["bank_hash"],before)

    def test_I03_unknown_send_no_retry(self):
        c=self.completed_l1()
        class Crash(DeterministicTransport):
            def __call__(self,*args):raise KeyboardInterrupt()
        c.gateway.transport=Crash()
        with self.assertRaises(KeyboardInterrupt):ensure_reflection(c,"version","V000-L1")
        c=CampaignController(c.work)
        before=len(c.state["requests"])
        with self.assertRaises(RestoreConflict):ensure_reflection(c,"version","V000-L1")
        self.assertEqual(len(c.state["requests"]),before)
        rid=c.budget.snapshot()["unknown"][0];c.budget.reconcile(rid,abandon=True)
        self.assertEqual(ensure_reflection(c,"version","V000-L1")["status"],"unavailable")
        self.assertEqual(len(c.state["requests"]),before)

    def test_I03_response_before_settle(self):
        c=self.completed_l1()
        with patch.object(c.budget,"settle",side_effect=RuntimeError("power loss")):
            with self.assertRaises(RuntimeError):ensure_reflection(c,"version","V000-L1")
        c=CampaignController(c.work)
        n=len(c.state["requests"])
        self.assertEqual(ensure_reflection(c,"version","V000-L1")["status"],"complete")
        self.assertEqual(len(c.state["requests"]),n)
        self.assertFalse(c.budget.snapshot()["unknown"])

    def test_I03_failed_empty_and_deadline(self):
        c=self.completed_l1()
        class Empty(DeterministicTransport):
            def __call__(self,*args):
                result=super().__call__(*args);result["content"]="";return result
        c.gateway.transport=Empty()
        self.assertEqual(ensure_reflection(c,"version","V000-L1")["status"],"unavailable")
        n=len(c.state["requests"])
        self.assertEqual(ensure_reflection(c,"version","V000-L1")["status"],"unavailable")
        self.assertEqual(len(c.state["requests"]),n)
        c.service.seal_selection()
        c.state["deadline"]=c.clock()-1;c.commit()
        self.assertEqual(ensure_reflection(c,"campaign","campaign")["status"],"unavailable")
        self.assertEqual(len(c.state["requests"]),n)
        self.assertEqual(set(missing_reflections(c.state,True)),{"V000-L1","campaign"})

    def test_I04_recording_does_not_change_search(self):
        a=self.make(enabled=False,profile="legacy",recording=False)
        b=self.make(enabled=False,profile="legacy",recording=True)
        for c in (a,b):
            c.root();c.service.evaluate("V000","L1")
            self.assertIsNone(ensure_reflection(c,"version","V000-L1"))
            self.assertFalse(c.state.get("reflections"))
        def facts(c):
            p=c.service.path("V000","L1")/"attempts"
            return [(r["parent_attempt"],r["action"],r["dev_score"],r.get("code_sha256")) for r in (read(x) for x in sorted(p.glob("*.json")))]
        self.assertEqual(facts(a),facts(b))
        def prompts(c):
            return [read(p)["payload"]["prompt"] for p in sorted((c.work/"requests").glob("*-payload.json"))]
        self.assertEqual(prompts(a),prompts(b))
        self.assertEqual(a.evals["V000-L1"]["policy_score"],b.evals["V000-L1"]["policy_score"])

    def test_I03_known_failed_reflection_not_retried(self):
        from a11v09.s2.openrouter_transport import TransportError
        c=self.completed_l1()
        class Failed(DeterministicTransport):
            def __call__(self,*args):raise TransportError("rate_limited")
        c.gateway.transport=Failed()
        self.assertEqual(ensure_reflection(c,"version","V000-L1")["status"],"unavailable")
        n=len(c.state["requests"])
        self.assertEqual(ensure_reflection(c,"version","V000-L1")["status"],"unavailable")
        self.assertEqual(len(c.state["requests"]),n)
        self.assertEqual(c.state["requests"]["R00006"]["status"],"failed")

    def test_I03_campaign_seal_and_export_partial(self):
        from tools.export_result import export_result,verify_result
        from a11v09.s2.report import export_campaign
        c=self.completed_l1();c.service.evaluate("V000","L2")
        ensure_reflection(c,"version","V000-L1")
        before=c.service.seal_selection();bank=c.memory["bank_hash"]
        class Empty(DeterministicTransport):
            def __call__(self,*args):
                result=super().__call__(*args);result["content"]="";return result
        c.gateway.transport=Empty();c.finalize()
        self.assertEqual(read(c.work/"sealed/selection.json"),before)
        self.assertEqual(c.memory["bank_hash"],bank)
        self.assertIn("campaign",read(c.work/"reports/reflection_status.json")["missing"])
        result=verify_result(export_result(c,self.root/"export"))
        self.assertEqual(result["status"],"PARTIAL")
        self.assertIn("reflection:campaign",result["missing_requirements"])

    def test_I02_sensitive_render_admission_and_public_guard(self):
        from a11v09.s2.reflection import sanitize_private_tree
        from a11v09.s2.task import TaskRunner
        c=self.completed_l1()
        p=c.vm.root/"V000"/"harness/prompts/generate.md"
        old=p.read_bytes()
        try:
            p.write_text(old.decode("utf-8")+"\nIndependent score: "+format(c.evals["V000-L1"]["policy_score"],".4f"),encoding="utf-8")
            with self.assertRaises(AdmissionError):
                TaskRunner(c).make_prompt("V000",{"action":"draft","parent_attempt":None},[],1,[])
        finally:p.write_bytes(old)
        parent=c.vm.get("V000")
        change={"decision_id":"DTEST","parent_id":"V000","parent_hash":parent["harness_hash"],"writes":[{"path":"prompts/generate.md","reason":"test","content":"Policy_score = 0.1234"}],"deletes":[],"policy_update":None,"extension_cases":[]}
        with self.assertRaises(AdmissionError):
            c.changes.validate_scope({"decision_id":"DTEST","target_files":["prompts/generate.md"]},change,parent)
        self.assertNotIn("FAKE_MARKER",json.dumps(sanitize_private_tree({"note":"hidden_labels: FAKE_MARKER","nested":{"private_marker":"FAKE_MARKER"}})))

    def test_patch01_summary_and_projection(self):
        from a11v09.s2.reflection import summary_fields, build_campaign_input
        for n in (1199,1200,1201):
            t="Title\n\n"+"x"*(n-7)
            f=summary_fields(t)
            self.assertEqual(f["summary"],t[:1200])
            self.assertEqual(f["summary_original_chars"],n)
            self.assertEqual(f["summary_truncated"],n>1200)
        c=self.completed_l1()
        t="Title\n\n"+"body "*300
        class Long(DeterministicTransport):
            def __call__(self,*args):
                result=super().__call__(*args);result["content"]=t;return result
        c.gateway.transport=Long()
        r=ensure_reflection(c,"version","V000-L1")
        self.assertEqual(r["summary"]["text"],t[:1200])
        self.assertTrue(r["summary_truncated"])
        self.assertTrue(r["summary"]["omitted"])
        self.assertEqual(read(c.work/r["ref"])["content"],t)
        state=c.context.build(["V000-L1"],["record_only"])
        self.assertEqual(state["tree_summary"][0]["evidence"]["reflection"],r)
        c.service.seal_selection()
        payload=build_campaign_input(c,read(c.work/"sealed/selection.json"))
        self.assertEqual(payload["versions"][0]["evidence"]["reflection"],r)

    def test_patch01_contextual_boundary(self):
        from types import SimpleNamespace
        c=SimpleNamespace(evals={"V002-L1":{"policy_score":0.9826640411509334,
                              "dev_best":0.9845737377557668}},work=self.root,persist=lambda:None)
        # Actual V003 generate.md historical cross-version Dev target.
        historical="same-contract L1 Dev macro ROC AUC strictly exceeds 0.9845737377557668."
        for text in (historical,"Independent score: 0.9827","Policy_score = 0.9827",
                     "hidden_labels: MARKER","evaluator/private.csv"):
            with self.assertRaises(AdmissionError):assert_task_safe(c,text,"template")
        for text in ("learning_rate = 0.9827","Use a learning rate of 0.9827.",
                     "Report AUC after fit; learning_rate=0.9827", "dropout=0.9846"):
            assert_task_safe(c,text,"template")
            assert_task_safe(c,text,"parent_source",numeric=False)
        assert_task_safe(c,"dev score: 0.9846","parent_source",numeric=False)
        with self.assertRaises(AdmissionError):assert_task_safe(c,"hidden_data: MARKER","parent_source",numeric=False)
        reasons={read(p)["reason"] for p in (self.root/"diagnostics").glob("*.json")}
        self.assertIn("known_cross_version_dev_score_literal",reasons)
        self.assertIn("known_independent_score_literal",reasons)
        self.assertIn("explicit_private_marker",reasons)

    def test_I02_selected_memory_is_not_necessarily_delivered(self):
        from a11v09.s2.behavior import record_prompt
        from a11v09.s2.task import TaskRunner
        c=self.make();c.root()
        root=c.vm.root/"V000"
        rationale=root/"rationale.json";template=root/"harness/prompts/generate.md"
        old_r=rationale.read_bytes();old_t=template.read_bytes()
        try:
            value=read(rationale);value["memory"].update(selected_ids=["M-test"],entries=[{"id":"M-test","statement":"fixture advice"}])
            save(rationale,value)
            action={"action":"draft","parent_attempt":None}
            for n,txt,delivered in ((1,"Generate {context}",["M-test"]),(2,"Generate",[])):
                template.write_text(txt,encoding="utf-8")
                payload=TaskRunner(c).make_prompt("V000",action,[],1,[])
                receipt=record_prompt(c,"V000","V000-L1",1,action,[],[],payload,c.work/("fixture-"+str(n)))
                self.assertEqual(receipt["memory"]["selected"],["M-test"])
                self.assertEqual(receipt["memory"]["delivered"],delivered)
        finally:rationale.write_bytes(old_r);template.write_bytes(old_t)

    def test_I03_cutoff_open_l1_counts_as_missing(self):
        state={"evaluations":{},"reflections":{"campaign":{"status":"complete"}},
               "requests":{"R00001":{"purpose":"generate","evaluation_id":"V000-L1","status":"received"},
                           "R00002":{"purpose":"generate","evaluation_id":"V001-L1","status":"abandoned_unknown"},
                           "R00003":{"purpose":"generate","evaluation_id":"V002-L1","status":"reserved"},
                           "R00004":{"purpose":"generate","evaluation_id":"V003-L1","status":"released"}}}
        self.assertEqual(missing_reflections(state,True),["V000-L1","V001-L1"])
