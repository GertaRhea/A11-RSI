from pathlib import Path
from copy import deepcopy
from ..core import ConfigError, RestoreConflict, digest, sha
from .contracts import parse_strict, exact
from .adapters.registry import get_spec

ROOT = Path(__file__).resolve().parents[2]
TASK = "spooky-author-identification"
BASE = {
 "schema_version":"9.3","harness_protocol":"9.4","behavior_protocol":"9.4-rc02","preset":"formal","task_id":TASK,"seed":42,"repeat":1,"parallelism":1,
 "models":{
    "meta":{"profile":"openrouter","model":"openai/gpt-6.2-sol","credential_env":"OPENROUTER_API_KEY","effort":"high","max_output_tokens":32768,"timeout":600,"thinking":False,"max_price":{"prompt":2,"completion":10}},
    "task":{"profile":"deepseek_official","model":"deepseek-flash","credential_env":"DEEPSEEK_API_KEY","effort":None,"max_output_tokens":65536,"timeout":600,"thinking":True,"max_price":None}},

 "initial":{"version":"V000","strategy":"greedy","task_memory_ids":[]},
 "memory":{"mode":"AUTO","bank":"expanded_v08","frozen":True},
 "evolution":{"max_l1_children":5,"max_repairs":2,"max_proposals":3,"min_valid_l2_children":2,"cross_version_early_stop":False},
 "limits":{"campaign_seconds":43200,"calls":{"total":60,"meta":30,"task":30},
           "L1":{"mode":"fresh_search","train_ratio":.3,"max_calls":5,"seconds":2700,"execution_seconds":900,"max_actions":12},
           "L2":{"mode":"replay","train_ratio":1.,"max_calls":0,"seconds":5400,"max_actions":30}},
 "early_stop":{"patience":3,"min_delta":.0001,"failure_patience":3},
 "policy":{"max_scores_per_version_tier":1,"tie_epsilon":1e-8},
 "stage1":{"recording":False,"reflection":False,"budget_profile":"legacy"},
 "stage2":{"investigation":False,"programmable_policy":False},
 "backup_interval_seconds":900,"allow_submission":False
}
def merge(base, patch):
    if not isinstance(patch,dict) or set(patch)-set(base): raise ConfigError("unknown config field")
    out=deepcopy(base)
    for k,v in patch.items():
        out[k]=merge(base[k],v) if isinstance(base[k],dict) else v
    return out

def validate_models(models):
    """Only the explicitly selected RC04 role/model contracts are accepted."""
    exact(models,("meta","task"))
    for role,expected in BASE["models"].items():
        model=models[role];exact(model,tuple(expected))
        for key,value in expected.items():
            if key=="timeout":
                if type(model[key]) is not int or not 1<=model[key]<=value: raise ConfigError("model timeout")
            elif model[key]!=value or type(model[key]) is not type(value):
                raise ConfigError("fixed RC04 model contract: "+role+"."+key)
        if model["max_price"] is not None and any(type(v) not in (int,float) for v in model["max_price"].values()):
            raise ConfigError("model price contract")
    return models

BUCKET_LIMITS={"formal":{"meta_base":30,"meta_explore":50,"task_solve":30,"task_reflect":6},
               "pilot":{"meta_base":30,"meta_explore":50,"task_solve":12,"task_reflect":4}}

def stage1(spec, key):
    return spec.get("stage1",BASE["stage1"])[key]

def stage2(spec,key):
    return spec.get("stage2",BASE["stage2"])[key]

def bucket_limits(spec):
    if is_v095(spec): return spec["request_buckets"]
    return BUCKET_LIMITS.get(stage1(spec,"budget_profile"))

def role_limits(buckets):
    return {"meta":buckets["meta_base"]+buckets["meta_explore"],
            "task":buckets["task_solve"]+buckets["task_reflect"],"total":sum(buckets.values())}

def validate(spec):
    if is_v095(spec): return validate_v095(spec)
    return validate_legacy(spec)

def validate_legacy(spec):
    exact(spec, set(BASE)-{"stage1","stage2"}, ("stage1","stage2"))
    flags2=spec.get("stage2",BASE["stage2"]);exact(flags2,BASE["stage2"])
    if any(type(v) is not bool for v in flags2.values()) or any(flags2.values()) and (not stage1(spec,"recording") or not bucket_limits(spec)):
        raise ConfigError("stage2 requires recording and four buckets")
    flags=spec.get("stage1",BASE["stage1"])
    exact(flags,BASE["stage1"])
    if any(type(flags[k]) is not bool for k in ("recording","reflection")) or flags["budget_profile"] not in ("legacy","formal","pilot"):
        raise ConfigError("stage1 configuration")
    if flags["reflection"] and (not flags["recording"] or not bucket_limits(spec)):
        raise ConfigError("reflection requires recording and four buckets")
    if spec["schema_version"]!="9.3" or spec["preset"] not in ("offline","smoke","formal"): raise ConfigError("explicit 9.3 preset required")
    task=get_spec(spec["task_id"])
    if task.task_id!=spec["task_id"] or spec["preset"]=="smoke" and task.alias!="spooky": raise ConfigError("canonical task ID; Spooky-only smoke")
    for key in ("parallelism","initial","allow_submission","harness_protocol","behavior_protocol"):
        if spec[key]!=BASE[key]: raise ConfigError("unsupported protocol: "+key)
    if type(spec["seed"]) is not int or type(spec["repeat"]) is not int or spec["repeat"]<1: raise ConfigError("seed/repeat")
    if spec["memory"]["mode"] not in ("AUTO","OFF","META_ONLY") or spec["memory"]["bank"]!="expanded_v08" or spec["memory"]["frozen"] is not True: raise ConfigError("memory")
    validate_models(spec["models"])
    for tier in ("L1","L2"):
        for k,v in spec["limits"][tier].items():
            if k in ("mode","train_ratio","max_calls") and v!=BASE["limits"][tier][k]: raise ConfigError("tier contract")
            if isinstance(BASE["limits"][tier][k],int) and (type(v) is not int or v<0 or v>BASE["limits"][tier][k]): raise ConfigError("tier bound")
    if bucket_limits(spec):
        if spec["limits"]["calls"]!=role_limits(bucket_limits(spec)):raise ConfigError("derived bucket totals")
    else:
        for role,n in spec["limits"]["calls"].items():
            if type(n) is not int or not 0<=n<=BASE["limits"]["calls"][role]: raise ConfigError("call limit")
    n=spec["limits"]["campaign_seconds"]
    if type(n) is not int or not 0<n<=43200: raise ConfigError("campaign deadline")
    e=spec["evolution"]
    if e["cross_version_early_stop"] is not False or e["max_repairs"]!=2 or e["max_proposals"]!=3 or e["min_valid_l2_children"]!=2 or type(e["max_l1_children"]) is not int or not 0<=e["max_l1_children"]<=(2 if spec["preset"]=="smoke" else 5): raise ConfigError("evolution limits")
    if spec["policy"]!=BASE["policy"] or spec["early_stop"]!=BASE["early_stop"]: raise ConfigError("fixed policy")
    if type(spec["backup_interval_seconds"]) is not int or spec["backup_interval_seconds"]<=0: raise ConfigError("backup interval")
    return spec

def load_spec(path):
    patch=parse_strict(Path(path).read_text(encoding="utf-8-sig"))
    if patch.get("schema_version")=="9.5" or patch.get("preset")=="pilot":
        return resolve_run_spec(patch.get("task_id",TASK),None,path,{})
    if "preset" not in patch: raise ConfigError("explicit preset required")
    if "task_id" in patch: patch["task_id"]=get_spec(patch["task_id"]).task_id
    spec=merge(BASE,patch)
    if bucket_limits(spec):
        if "calls" in patch.get("limits",{}):raise ConfigError("four-bucket totals are derived")
        spec["limits"]["calls"]=role_limits(bucket_limits(spec))
    return validate(spec)

def engine_hash():
    files={}
    for folder in ("a11v09","legacy_v08","templates/s2","tools"):
        for p in (ROOT/folder).rglob("*"):
            if p.is_file() and "__pycache__" not in p.parts and (p.suffix==".py" or folder=="templates/s2" or p.name=="profile_official.json"):
                files[p.relative_to(ROOT).as_posix()]=sha(p)
    files["analyze.py"]=sha(ROOT/"analyze.py") if (ROOT/"analyze.py").is_file() else None
    return digest(files)

def resolve_assets(path):
    if path is None: return {}
    p=Path(path).resolve(); values=parse_strict(p.read_text(encoding="utf-8-sig"))
    exact(values,(),("week1","public","qualification","backup","backup_enrollment","bank"))
    return {k:str((p.parent/v).resolve()) for k,v in values.items()}

def freeze_spec(spec, assets):
    return {"protocol_hash":digest({"spec":spec,"assets":assets}),"engine_hash":engine_hash()}

def check_resume_identity(old, current):
    if old!=current: raise RestoreConflict("protocol, data, memory, or engine identity changed; use the original release for older checkpoints")

def required_evaluation(spec):
    return {"task":spec["task_id"],"tier":"L1","ratio":.3,"repeat":spec["repeat"]}


def is_v095(spec):
    return spec.get("schema_version")=="9.5"

def is_offline(spec):
    return spec.get("execution")=="offline_fixture" if is_v095(spec) else spec["preset"]=="offline"

def reflection_enabled(spec,scope):
    if is_v095(spec): return spec["features"]["task_reflection" if scope=="version" else "campaign_reflection"]
    return stage1(spec,"reflection")

def derive_requirements(spec):
    enable=spec["features"]["enable_l2"] if is_v095(spec) else True
    return {"mode":spec["preset"],"selection_tier":"L2" if enable else "L1",
            "enable_l2":enable,"allow_postseal_hidden":spec["features"]["allow_postseal_hidden"] if is_v095(spec) else True,
            "max_l1_children":spec["evolution"]["max_l1_children"],
            "min_valid_l2_children":spec["evolution"]["min_valid_l2_children"] if enable else 0}

def mode_defaults(task,mode):
    if mode not in ("pilot","formal"):raise ConfigError("9.5 requires pilot or formal")
    spec=deepcopy(BASE)
    # Inherit the packaged task-specific configuration, without changing its legacy file.
    task=get_spec(task)
    task_config=ROOT/"configs/s2"/(task.alias+".formal.json")
    spec=merge(spec,parse_strict(task_config.read_text(encoding="utf-8-sig")))
    pilot=mode=="pilot"
    spec.update(schema_version="9.5",preset=mode,task_id=task.task_id,execution="real",
        features={"enable_l2":not pilot,"allow_postseal_hidden":not pilot,"task_reflection":True,
                  "campaign_reflection":True,"meta_investigation":True,"programmable_policy":True},
        request_buckets=deepcopy(BUCKET_LIMITS[mode]))
    spec["evolution"].update(max_l1_children=3 if pilot else 5,min_valid_l2_children=0 if pilot else 2)
    spec["limits"]["L1"]["max_calls"]=3 if pilot else 5
    spec["early_stop"]["stagnation_enabled"]=not pilot
    return normalize_v095(spec)

def normalize_v095(spec):
    f=spec["features"]
    spec["stage1"]={"recording":True,"reflection":f["task_reflection"] or f["campaign_reflection"],"budget_profile":spec["preset"]}
    spec["stage2"]={"investigation":f["meta_investigation"],"programmable_policy":f["programmable_policy"]}
    spec["limits"]["calls"]=role_limits(spec["request_buckets"])
    return spec

def validate_v095(spec):
    mode=spec.get("preset")
    default=mode_defaults(spec["task_id"],mode)
    # Recursive exact keys, including nested contracts.
    def check_keys(value,base):
        if isinstance(base,dict):
            exact(value,base)
            for k,v in base.items():check_keys(value[k],v)
    check_keys(spec,default)
    if type(spec["limits"]["L1"]["train_ratio"]) is not float or type(spec["limits"]["L2"]["train_ratio"]) not in (int,float):raise ConfigError("fixed split ratio")
    if spec["execution"] not in ("real","offline_fixture"):raise ConfigError("execution")
    if any(type(v) is not bool for v in spec["features"].values()):raise ConfigError("feature flags")
    if spec["features"]["enable_l2"]!=default["features"]["enable_l2"] or (mode=="pilot" and spec["features"]["allow_postseal_hidden"]):
        raise ConfigError("mode L2/Hidden contract")
    if any(type(n) is not int or not 0<=n<=BUCKET_LIMITS[mode][k] for k,n in spec["request_buckets"].items()):raise ConfigError("bucket bounds")
    if normalize_v095(deepcopy(spec))!=spec:raise ConfigError("derived feature/budget totals")
    if spec["evolution"]["min_valid_l2_children"]!=default["evolution"]["min_valid_l2_children"]:raise ConfigError("mode L2 minimum")
    children=spec["evolution"]["max_l1_children"]
    if type(children) is not int or not default["evolution"]["min_valid_l2_children"]<=children<=default["evolution"]["max_l1_children"]:raise ConfigError("child bounds")
    calls=spec["limits"]["L1"]["max_calls"]
    if type(calls) is not int or not 1<=calls<=default["limits"]["L1"]["max_calls"]:raise ConfigError("candidate bounds")
    early=spec["early_stop"]
    if type(early["stagnation_enabled"]) is not bool or early["stagnation_enabled"]!=default["early_stop"]["stagnation_enabled"]:raise ConfigError("mode stagnation contract")
    # Validate remaining unchanged security and data contracts using legacy validator.
    legacy={k:deepcopy(spec[k]) for k in BASE}
    legacy.update(schema_version="9.3",preset="formal")
    legacy["evolution"]["min_valid_l2_children"]=2
    legacy["limits"]["L1"]["max_calls"]=5
    legacy["limits"]["calls"]=role_limits(BUCKET_LIMITS[mode])
    legacy["early_stop"].pop("stagnation_enabled")
    if spec["initial"]["strategy"] not in ("greedy","independent"):raise ConfigError("initial strategy")
    legacy["initial"]["strategy"]="greedy"
    validate_legacy(legacy)
    return spec

def resolve_run_spec(task,mode=None,config_path=None,overrides=None):
    task=get_spec(task)
    patch=parse_strict(Path(config_path).read_text(encoding="utf-8-sig")) if config_path else {}
    if not isinstance(patch,dict):raise ConfigError("config object required")
    if config_path and mode is None and "preset" not in patch:raise ConfigError("explicit preset required")
    if "task_id" in patch and get_spec(patch["task_id"]).task_id!=task.task_id:raise ConfigError("task conflict")
    if mode and "preset" in patch and patch["preset"]!=mode:raise ConfigError("preset conflict")
    chosen=mode or patch.get("preset")
    if chosen not in ("pilot","formal"):raise ConfigError("explicit pilot/formal required")
    if patch.get("schema_version","9.5")!="9.5":raise ConfigError("explicit 9.5 protocol required; use legacy entrypoint for 9.3")
    if "task_id" in patch:patch["task_id"]=task.task_id
    derived={k:patch.pop(k) for k in ("stage1","stage2") if k in patch}
    totals=patch.get("limits",{}).get("calls")
    spec=merge(mode_defaults(task.task_id,chosen),patch)
    overrides=overrides or {}
    if set(overrides)-{"max_children","max_candidates","initial_strategy"}:raise ConfigError("unsupported CLI override")
    if "initial_strategy" in overrides:spec["initial"]["strategy"]=overrides["initial_strategy"]
    if overrides.get("max_children") is not None:spec["evolution"]["max_l1_children"]=overrides["max_children"]
    if overrides.get("max_candidates") is not None:spec["limits"]["L1"]["max_calls"]=overrides["max_candidates"]
    normalize_v095(spec)
    if any(spec[k]!=v for k,v in derived.items()):raise ConfigError("conflicting derived features; use canonical features")
    if totals is not None and totals!=spec["limits"]["calls"]:raise ConfigError("conflicting derived bucket totals")
    return validate(spec)

def completion_missing(spec,state,seal=None):
    """Shared completion rule for live report and independently verified archive."""
    req=derive_requirements(spec); rows=state["evaluations"]; missing=[]
    if state["status"]!="sealed":missing.append("campaign_not_sealed")
    if len(state["slots"])!=req["max_l1_children"]:missing.append("required_L1_slots")
    if is_v095(spec):
        if rows.get("V000-L1",{}).get("status")!="done":missing.append("valid_baseline_L1")
        for vid in state["slots"]:
            if rows.get(vid+"-L1",{}).get("status") not in ("done","failed","no_valid"):missing.append("terminal_L1:"+vid)
        if not seal or not seal.get("winner_id"):missing.append("valid_selection")
        if not req["enable_l2"] and (any(r["tier"]=="L2" for r in rows.values()) or (seal or {}).get("submissions")):raise ConfigError("Pilot L2/Hidden forbidden")
    if req["enable_l2"]:
        if sum(r["tier"]=="L2" and r["version_id"]!="V000" and r["status"]=="done" for r in rows.values())<req["min_valid_l2_children"]:missing.append("required_valid_L2_children")
        if rows.get("V000-L2",{}).get("status")!="done":missing.append("valid_baseline_L2")
    from .reflection import missing_reflections
    missing.extend("reflection:"+subject for subject in missing_reflections(state,reflection_enabled(spec,"version"),reflection_enabled(spec,"campaign")))
    return missing
