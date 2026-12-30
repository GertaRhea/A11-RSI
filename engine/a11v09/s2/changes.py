"""Strict scoped changes with immutable snapshots via RC14 VersionManager."""
import tempfile, shutil, json
from pathlib import Path
from ..core import AdmissionError, IntegrityError, IsolationUnavailable, digest, inventory, read, rel, sha, save, atomic
from ..versions import VersionManager
from ..harness import validate
from ..manual import check_schema, check_value
from .contracts import exact, RepairableChangeError
from ..core import ConfigError, RestoreConflict, BudgetExhausted, checked_shareable
from .config import engine_hash
from .context import freeze_selected_memory

FIXTURE_BAD_TOOL='def run(payload):\n    return {"columns": 0}\n'
FIXTURE_GOOD_TOOL='def run(payload):\n    return {"columns": payload["columns"]}\n'
FIXTURE_HOOK='def handle(view):\n    return {"tool": "summary"}\n'

def simulate_extension(code,payload):
    """Only exact built-in fixture bytes; never interpret unknown Python."""
    if code==FIXTURE_BAD_TOOL: return {"columns":0}
    if code==FIXTURE_GOOD_TOOL: return {"columns":payload["columns"]}
    if code==FIXTURE_HOOK: return {"tool":"summary"}
    if code=='def handle(view):\n    return {"switch_strategy": "tree"}\n':return {"switch_strategy":"tree"}
    if code=='def handle(view):\n    return {"skip_duplicate": True}\n':return {"skip_duplicate":True}
    if code=='def handle(view):\n    return {"diagnostic": "fixture evidence"}\n':return {"diagnostic":"fixture evidence"}
    from .capabilities import COLUMN_HOOK,SWITCH_HOOK
    if code==COLUMN_HOOK:return {"tool":"column_summary"}
    if code==SWITCH_HOOK:return {"switch_strategy":"tree" if payload["attempt_number"]==2 else "","diagnostic":"fixture switch observation"}
    from .search_policy import simulate
    return simulate(code,payload)

class S2VersionManager(VersionManager):
    def __init__(self,c): super().__init__(c.work); self.c=c
    def engine_identity(self): return self.c.state["identity"]["engine_hash"]
    def _record(self,vid):
        v=super()._record(vid)
        rationale=read(self.root/vid/"rationale.json")
        m=rationale["memory"]
        if v["schema_version"]!="9.2" or m["text_hash"]!=digest(m["entries"]) or v["behavior_hash"]!=digest([inventory(self.root/vid/"harness"),m["text_hash"],rationale["inheritance"]]):
            raise IntegrityError("behavior fingerprint mismatch")
        return v
    def admission(self,vid):
        self.get(vid); return read(self.root/vid/"admission.json")
    def _required_receipt(self,version):
        from .config import required_evaluation
        row=self.c.evals.get(version["version_id"]+"-L1")
        return required_evaluation(self.c.spec),row
    def activate(self,vid,reason):
        if not self.c.eligible(vid): raise AdmissionError("not eligible")
        save(self.work/"active.json",{"version_id":vid,"reason":reason}); self.rebuild()

def cases_for(item):
    exact(item,("kind","id","cases"))
    if set(item["cases"])!={"normal","boundary","special"}: raise AdmissionError("exactly three named cases")
    values=[item["cases"][k] for k in ("normal","boundary","special")]
    for x in values: exact(x,("input","expected"))
    if len({digest(x["input"]) for x in values})!=3: raise AdmissionError("cases must use distinct inputs")
    return values

def qualification_runner(c):
    from .extension_worker import SupervisedExtensionRunner
    return SupervisedExtensionRunner(c.paths["qualification"])

class ChangeApplier:
    def __init__(self,c): self.c=c
    def validate_scope(self,plan,change,parent):
        exact(change,("decision_id","parent_id","parent_hash","writes","deletes","policy_update","extension_cases"))
        if (change["decision_id"],change["parent_id"],change["parent_hash"])!=(plan["decision_id"],parent["version_id"],parent["harness_hash"]): raise AdmissionError("change identity mismatch")
        paths=[]
        for op in ("writes","deletes"):
            if not isinstance(change[op],list): raise AdmissionError("change list")
            for item in change[op]:
                exact(item,("path","reason","content") if op=="writes" else ("path","reason"))
                if not isinstance(item["path"],str) or not isinstance(item["reason"],str) or (op=="writes" and not isinstance(item["content"],str)): raise AdmissionError("invalid change field type")
                path=rel(item["path"])
                if op=="writes":
                    checked_shareable(str(path),item["content"].encode())
                    from .config import stage1
                    if stage1(self.c.spec,"recording"):
                        from .behavior import assert_task_safe
                        assert_task_safe(self.c,item["content"],"admission:"+str(path))
                if len(path.parts)!=2 or path.parts[0] not in ("prompts","tools","hooks","policy") or not item["reason"]: raise AdmissionError("scope")
                if path.parts[0]=="prompts" and str(path) not in {"prompts/system.md","prompts/generate.md","prompts/debug.md"}: raise AdmissionError("unknown prompt")
                from .config import stage2
                from .search_policy import PATHS
                if path.parts[0]=="policy" and str(path)!="policy/strategy.json" and (not stage2(self.c.spec,"programmable_policy") or path.as_posix() not in PATHS): raise AdmissionError("unknown policy file")
                if path.parts[0] in ("tools","hooks") and path.suffix not in (".py",".json"): raise AdmissionError("unknown extension file type")
                if str(path) not in plan["target_files"]: raise AdmissionError("undeclared target")
                if op=="deletes" and path.parts[0] not in ("tools","hooks") and not (path.as_posix() in PATHS and stage2(self.c.spec,"programmable_policy")): raise AdmissionError("cannot delete core")
                paths.append(str(path))
        if not isinstance(change["extension_cases"],list): raise AdmissionError("extension_cases must be a list")
        if change["policy_update"] is not None:
            if "policy/strategy.json" not in plan["target_files"]: raise AdmissionError("undeclared policy")
            paths.append("policy/strategy.json")
        if len(paths)!=len(set(paths)): raise AdmissionError("duplicate path")
        return paths

    def check_dependencies(self,root,specs):
        tools={s["id"]:s for s in specs if s["kind"]=="tools"}
        for s in specs:
            if s["kind"]=="hooks" and not set(s.get("dependencies",[]))<=tools.keys(): raise AdmissionError("missing tool dependency")
            if s["kind"]=="hooks":
                for dep in s.get("dependencies",[]):
                    caller=s["contract"]["input"].get("properties",{})
                    callee=tools[dep]["contract"]["input"].get("properties",{})
                    if any(caller.get(k)!=v for k,v in callee.items()):raise AdmissionError("tool input exceeds caller schema")

    def admit_extensions(self,root,vid,cases,changed,parent=None):
        # Read trusted inherited evidence outside generated-content validation.
        inherited_receipts=self.c.vm.admission(parent).get("extensions",[]) if parent else []
        try:
            try: policy,specs=validate(root)
            except IntegrityError as e: raise RepairableChangeError("invalid generated harness") from e
            self.check_dependencies(root,specs)
            from .config import stage2
            if any(s['kind']=='policy' for s in specs) and not stage2(self.c.spec,'programmable_policy'):raise AdmissionError('programmable policy disabled')
            if len(policy.get("actions",[]))>12: raise AdmissionError("action sequence exceeds limit")
            receipts=[]
            case_map={(x["kind"],x["id"]):cases_for(x) for x in cases}
            if len(case_map)!=len(cases): raise AdmissionError("duplicate extension cases")
            changed_specs={(s["kind"].rstrip("s"),s["id"]) for s in specs if any(f'{s["kind"]}/{s["id"]}.{ext}' in changed for ext in ("py","json"))}
            if set(case_map)!=changed_specs: raise AdmissionError("tests must match changed extensions")
            for s in specs:
                kind=s["kind"].rstrip("s"); key=(kind,s["id"])
                contract=s.get("contract")
                if not isinstance(contract,dict) or set(contract)!={"input","output"}: raise AdmissionError("full contract required")
                for schema in contract.values(): check_schema(schema)
                if kind=="hook":
                    from .observations import FIELDS
                    if contract["input"]["type"]!="object" or not set(contract["input"]["properties"])<=set(FIELDS):raise AdmissionError("invalid observation access")
                    if s["event"]!="after_evaluate" and set(contract["input"]["properties"]) & {"valid","dev_score"}:raise AdmissionError("score observation unavailable at event")
                    if "switch_strategy" in contract["output"].get("properties",{}) and (s["event"]!="before_plan" or "action" in contract["input"]["properties"]):raise AdmissionError("switch contract needs pre-plan input without action")
                    if "skip_duplicate" in contract["output"].get("properties",{}) and s["event"]!="before_execute":raise AdmissionError("skip contract event")

                contract=dict(contract,kind=kind,source_sha256=s["sha256"])
                if key not in case_map:
                    if not parent: raise AdmissionError("no inherited test evidence")
                    inherited=next((r for r in inherited_receipts if r["key"]==list(key)),None)
                    if not inherited or inherited.get("contract_hash")!=digest(contract): raise RestoreConflict("inherited receipt mismatch")
                    if stage2(self.c.spec,'programmable_policy') and not self.c.offline:
                        from .requalification import ensure_receipt
                        inherited=dict(ensure_receipt(self.c,parent,s,inherited,qualification_runner(self.c)),key=list(key))
                    receipts.append(inherited); continue
                tests=case_map[key]
                for x in tests:
                    check_value(x["input"],contract["input"]); check_value(x["expected"],contract["output"])
                    if stage2(self.c.spec,'programmable_policy'):
                        from .behavior import assert_task_safe
                        assert_task_safe(self.c,x,'admission_test_material')
                    if kind=='policy':
                        from .search_policy import validate_output
                        validate_output(self.c,s['id'],x['input'],x['expected'])
                if self.c.offline:
                    source=(root/s["kind"]/s["code"]).read_text(encoding="utf-8")
                    for test in tests:
                        actual=simulate_extension(source,test["input"])
                        if actual!=test["expected"]: raise AdmissionError("fixture case mismatch")
                    receipts.append({"key":list(key),"status":"passed","source":"offline_fixture","contract_hash":digest(contract),"tests_hash":digest(tests)})
                    continue
                try:
                    runner=qualification_runner(self.c)
                    directory=self.c.work/"admission"/vid/f'{kind}-{s["id"]}'
                    directory.parent.mkdir(parents=True,exist_ok=True)
                    result=runner.admit(directory,(root/s["kind"]/s["code"]).read_bytes(),contract,tests)
                    receipts.append(dict(result,key=list(key)))
                except (AdmissionError,IsolationUnavailable,RestoreConflict,BudgetExhausted,IntegrityError): raise
                except (ValueError,KeyError,TypeError,OSError) as exc: raise RestoreConflict("extension infrastructure/receipt failure") from exc
            extra=None
            if stage2(self.c.spec,'programmable_policy'):
                from .search_policy import admission_integration
                extra=admission_integration(self.c,root,vid,policy,specs,receipts)
            return {"status":"passed","checks":["harness","dependency","cases"]+(['system_invariants','combined_render'] if extra is not None else []),"extensions":receipts,"source":"offline_fixture" if self.c.offline else "real",**({'system_integration':extra} if extra is not None else {})}
        except IsolationUnavailable as e: return {"status":"blocked","error":str(e),"extensions":[]}
        except (RestoreConflict,BudgetExhausted): raise
        except (AdmissionError,ConfigError,json.JSONDecodeError,SyntaxError,UnicodeError,KeyError,TypeError,ValueError) as e:
            if isinstance(e,IntegrityError): raise
            return {"status":"rejected","error":str(e),"extensions":[]}

    def publish(self,source,plan,memory,change=None,repair_of=None):
        parent=plan.get("parent_id")
        before=inventory(self.c.vm.root/parent/"harness") if parent else {}
        after=inventory(source)
        changed={k for k in set(before)|set(after) if before.get(k)!=after.get(k)}
        from .inheritance import FRESH,code_bytes
        inheritance=dict(FRESH)
        if parent and plan.get("plan_contract_version"):
            from .campaign import read_decision_artifact
            inheritance=read_decision_artifact(self.c.work/"decisions"/plan["decision_id"]/"inheritance.json")
            if inheritance["mode"]!="fresh":code_bytes(self.c,inheritance)
        behavior=digest([after,memory["text_hash"],inheritance])
        if parent and plan.get("plan_contract_version"):
            chosen=next(x for x in plan["options"] if x["id"]==plan["chosen"])["primary_module"]
            prefix={"prompt":"prompts/","hook":"hooks/","tool":"tools/","policy":"policy/"}.get(chosen)
            if prefix and not any(k.startswith(prefix) for k in changed):raise RepairableChangeError("chosen module absent from actual diff")
        if parent and behavior==self.c.vm.get(parent)["behavior_hash"]: raise RepairableChangeError("empty behavior change")
        if change and not changed<=set(plan["target_files"]): raise RepairableChangeError("actual diff outside plan")
        cases=change["extension_cases"] if change else []
        from .config import stage2
        investigation=[]
        if parent and stage2(self.c.spec,"investigation"):
            from .campaign import read_decision_artifact
            ref=self.c.work/"decisions"/plan["decision_id"]/"investigation/completed.json"
            if ref.is_file():
                record=read_decision_artifact(ref)
                investigation=[{"round":x["round"],"reason":x["reason"],"tools":[r["tool"] for r in x["results"]],"refs":[a for r in x["results"] for a in r["refs"]],"findings":[r.get("finding","") for r in x["results"]]} for x in record["rounds"]]
        ext={"behavior_hash":behavior,"goal":plan["goal"],"author_type":"initial" if parent is None else ("fixture" if self.c.offline else "meta"),
             "rationale":{"plan":plan,"memory":memory,"inheritance":inheritance,**({"investigation":investigation} if stage2(self.c.spec,"investigation") else {})},
             "admit":lambda root,vid:self.admit_extensions(root,vid,cases,changed,parent)}
        return self.c.vm.create(source,parent,notes=plan["goal"],repair_of=repair_of,extension=ext)

    def stage(self,plan,change,repair_of=None):
        parent=self.c.vm.get(plan["parent_id"])
        if not self.c.eligible(parent["version_id"]): raise AdmissionError("ineligible parent")
        try: self.validate_scope(plan,change,parent)
        except (AdmissionError,ConfigError,IntegrityError,KeyError,TypeError,UnicodeError) as exc:
            raise RepairableChangeError("invalid generated change: "+str(exc)) from exc
        memory=freeze_selected_memory(self.c.memory,plan["memory"]["selected_ids"],plan["memory"]["reason"])
        with tempfile.TemporaryDirectory(dir=self.c.work) as temp:
            root=Path(temp)/"harness"
            shutil.copytree(self.c.vm.root/parent["version_id"]/"harness",root)
            for item in change["writes"]:
                path=root/item["path"]; atomic(path,item["content"].encode())
            for item in change["deletes"]:
                target=root/item["path"]
                if not target.is_file(): raise RepairableChangeError("cannot delete missing generated target")
                target.unlink()
            if change["policy_update"] is not None: save(root/"policy/strategy.json",change["policy_update"])
            if plan.get("plan_contract_version"):
                from .capabilities import validate_candidate_checks
                try:validate_candidate_checks(plan,root,self.c.offline)
                except (AdmissionError,ConfigError,ValueError,TypeError,KeyError) as exc:raise RepairableChangeError("final behavior contract: "+str(exc)) from exc
            return self.publish(root,plan,memory,change,repair_of)
