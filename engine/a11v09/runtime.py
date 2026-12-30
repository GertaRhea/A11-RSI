from __future__ import annotations
import time,sys
from pathlib import Path
from .core import *
from .data import *
from .harness import render,dispatch,validate
from .versions import VersionManager
from .fixture_transport import FAILURE_STATES, default_variant, validate_responses
from .weights import best_history, checked_artifact, describe_weight, verify_weight
from .process import record_cancellation, run_worker

DEFAULT={'schema_version':'9.1','campaign_id':'s1_fixture_01','mode':'offline_fixture','arm':'M0',
         'seed':42,'repeat':1,'model':'fixture-v1','strategy':'greedy','decision_provider':'scripted',
         'allow_network':False,'allow_submission':False,'limits':{'L1':{'seconds':1200,'max_calls':3,'max_actions':12},
         'L2':{'seconds':3600,'max_calls':10,'max_actions':30}},'weight_mode':'best_per_version_task_eval',
         'backup_interval_seconds':900,'tolerance':1e-8,'device':'cpu_fixture'}
def check_config(c):
    if not isinstance(c, dict):
        raise ConfigError("Invalid offline protocol")
    core = {key: value for key, value in c.items() if key != "memory_fixture_sha256"}
    if core != DEFAULT:
        raise ConfigError('Only frozen offline fixture protocol supported; no real request authorization')
    if "memory_fixture_sha256" in c and (not isinstance(c["memory_fixture_sha256"], str) or
                                        not re.fullmatch(r"[0-9a-f]{64}", c["memory_fixture_sha256"])):
        raise ConfigError("Invalid frozen synthetic memory fixture identity")
    return c


def route(strategy,history):
    if strategy=='oneshot':
        if history: raise BudgetExhausted('One-shot exhausted')
        return None
    if strategy=='independent': return None
    valid=[a for a in history if a.get('dev_score') is not None]
    if strategy=='greedy':
        if history and history[-1]['status']!='valid': return history[-1]['attempt_id']
        return min(valid,key=lambda a:(a['dev_score'],a['attempt_id']))['attempt_id'] if valid else None
    if strategy=='tree':
        # Stable frontier: alternate root-branch and best existing branch.
        if len(history)%2==0: return None
        return min(valid,key=lambda a:(a['dev_score'],a['attempt_id']))['attempt_id'] if valid else history[-1]['attempt_id']
    raise ConfigError('Unknown strategy')

def comparison(a,b):
    keys=['task','tier','ratio','repeat','mode','common_hash','direction','fixture_response_hash']
    mismatches=[k for k in keys if a.get(k)!=b.get(k)]
    if mismatches or a.get('status') not in ('done','no_valid') or b.get('status') not in ('done','no_valid'):
        return {'comparable':False,'reason':'Different '+','.join(mismatches) if mismatches else 'Incomplete evaluation','winner':None}
    x,y=a.get('policy_score'),b.get('policy_score')
    if x is None or y is None:
        return {'comparable':True,'delta':None,'winner':'left' if x is not None else 'right' if y is not None else None,'reason':'Validity'}
    delta=x-y if a['direction']=='min' else y-x
    if abs(delta)>1e-8: winner='right' if delta>0 else 'left'; reason='Policy score'
    else:
        u,v=a.get('usage',{}),b.get('usage',{})
        if not u.get('complete') or not v.get('complete') or any(
            item.get(field) is None for item in (u, v) for field in ('input_tokens', 'output_tokens')
        ): winner=None; reason='Tie; usage incomplete'
        else:
            t1,t2=u['input_tokens']+u['output_tokens'],v['input_tokens']+v['output_tokens']
            winner='left' if t1<t2 else 'right' if t2<t1 else None; reason='Token tie-break'
            if winner is None and a.get('wall_seconds') is not None and b.get('wall_seconds') is not None:
                winner='left' if a['wall_seconds']<b['wall_seconds'] else 'right' if b['wall_seconds']<a['wall_seconds'] else None
    return dict(comparable=True,delta=delta,winner=winner,reason=reason)

def usage(ledger):
    known=[x for x in ledger if x['status']=='response_saved']
    complete=all(x.get('usage') is not None for x in ledger)
    return dict(calls=len(ledger),real_requests=0,simulated_calls=len(ledger),input_tokens=sum(x['usage']['input'] for x in known) if complete else None,
                output_tokens=sum(x['usage']['output'] for x in known) if complete else None,reasoning_tokens=None,cache_hit=None,cache_miss=None,
                allocated_gpu_seconds=0,actual_cost=0,estimated_cost=0,currency='USD',price_basis='fixture_no_charge',
                complete=complete,missing_reason=None if complete else 'Unconfirmed or unavailable request usage')

def evaluation_protocol(config, task, tier, ratio, mode):
    """Canonical common protocol used by evaluation and receipt verification."""
    data = fixture(task, config['seed'])
    split = manifest(data)
    common = dict(task=task,tier=tier,ratio=ratio,repeat=config['repeat'],mode=mode,
                  seed=data['seed'],split_hash=split['data_hash'],
                  subset_hash=digest(split['subset_ids'][str(ratio)]),
                  model=config['model'],budget=config['limits'][tier],
                  metric='multiclass_logloss_v1',device=config['device'],arm=config['arm'])
    if 'memory_fixture_sha256' in config:
        common['memory_fixture_sha256'] = config['memory_fixture_sha256']
    return common


def verify_evaluation_receipt(work, version, path, common):
    """Verify a committed terminal receipt, its checkpoint and frozen artifacts."""
    try:
        row = read(path / 'evaluation.json')
        vid = version['version_id']
        ch = digest(common)
        identity = row['identity']
        key = [vid, ch, identity['promotion_source']] if common['mode'] == 'refine' else [vid, ch]
        eid = 'E' + digest(key)[:16]
        expected = dict(version=vid, harness_hash=version['harness_hash'],
                        engine_hash=version['engine_hash'], protocol_hash=ch,
                        execution_key=digest([vid,version['harness_hash'],version['engine_hash'],ch]))
        if (path.parent.name != vid or path.name != eid or row['version_id'] != vid or
                row['evaluation_id'] != eid or row['common_hash'] != ch or
                any(row.get(k) != val for k, val in common.items()) or
                any(identity.get(k) != val for k, val in expected.items())):
            raise IntegrityError('Evaluation protocol or version identity mismatch')
        s = CheckpointStore(path / 'checkpoint.json').restore(identity)['state']
        if (row['attempts'] != s['attempts'] or row['frozen'] != s['frozen'] or
                row['deadline'] != s['deadline'] or row['actions'] != s['actions'] or
                row['usage'] != usage(s['ledger']) or read(path/'request_ledger.json') != s['ledger'] or
                read(path/'usage.json') != row['usage']):
            raise IntegrityError('Evaluation receipt does not match committed checkpoint')
        valid = [a for a in s['attempts'] if a['status'] == 'valid']
        if row['status'] == 'no_valid':
            if valid or s['pending'] or s['frozen'] or s['policy'] or row['policy_score'] is not None:
                raise IntegrityError('Invalid no_valid receipt')
        elif row['status'] == 'done':
            f = s['frozen']
            if not valid or f != min(valid, key=lambda a:(a['dev_score'],a['attempt_id'])) or read(path/'frozen.json') != f:
                raise IntegrityError('Invalid committed freeze')
            for name, checksum in [('draft_ref','code_sha256'), ('prediction_ref','prediction_sha256')]:
                checked_artifact(work, path, f[name], f[checksum])
            verify_weight(work, path, f)
            policy = s['policy']
            if (not policy or read(path/'policy'/'receipt.json') != policy or
                    policy['protocol_hash'] != ch or policy['frozen_sha256'] != digest(f) or
                    policy['prediction_sha256'] != sha(path/'policy'/'submission.csv') or
                    row['policy_score'] != policy['score'] or row['dev_best'] != f['dev_score']):
                raise IntegrityError('Policy receipt or frozen prediction mismatch')
        else:
            raise IntegrityError('Evaluation is not a completed terminal receipt')
        return row
    except (OSError, KeyError, TypeError) as error:
        raise IntegrityError('Missing or malformed committed evaluation receipt/artifact') from error


class Controller:
    def __init__(self,work,clock=time.time,fault=None, *, auto_backup=False):
        self.auto_backup = auto_backup
        self.work=Path(work); self.clock=clock; self.fault=fault or (lambda stage:None)
        self.vm=VersionManager(work)
        if not self.work.is_dir() or not (self.work / 'protocol.json').is_file():
            raise RestoreConflict('Work disk or protocol unavailable; reconnect the original work root or restore a verified backup')
        self.config=check_config(read(self.work/'protocol.json'))
    def backup_checkpoint(self, *, finished=False):
        """Only copy at committed boundaries. The cursor survives CLI restarts."""
        if not self.auto_backup:
            return
        from .archive import incremental
        dest = self.work.with_name(self.work.name + '_backups')
        if dest.is_symlink():
            raise ConfigError('Automatic backup directory cannot be a symlink')
        cursor = dest / 'incremental_cursor.json'
        if not finished and cursor.exists():
            elapsed = self.clock() - cursor.stat().st_mtime
            if 0 <= elapsed < self.config['backup_interval_seconds']:
                return
        return incremental(self.work, dest)

    @classmethod
    def init(cls,work,memory_fixture=None):
        work=Path(work)
        if work.exists(): raise ConfigError('Work root already exists')
        config = dict(DEFAULT)
        if memory_fixture is not None:
            if (not isinstance(memory_fixture, dict) or set(memory_fixture) != {'format', 'revision'} or
                    memory_fixture['format'] != 'synthetic_memory_v1' or
                    type(memory_fixture['revision']) is not int or memory_fixture['revision'] < 0):
                raise ConfigError('Only a synthetic memory revision fixture is accepted')
            config['memory_fixture_sha256'] = digest(memory_fixture)
        work.mkdir(parents=True); save(work/'protocol.json',config)
        if memory_fixture is not None:
            save(work/'memory_fixture.json', memory_fixture)
        for task in TASKS:
            save(work/'splits'/f'{task}.json',manifest(fixture(task)))
        for cat in LOGS: atomic(work/'logs'/f'{cat}.jsonl',b'')
        return cls(work)
    def preflight(self):
        memory_path = self.work / 'memory_fixture.json'
        expected = self.config.get('memory_fixture_sha256')
        if expected is not None:
            if (not memory_path.is_file() or memory_path.is_symlink() or digest(read(memory_path)) != expected):
                raise RestoreConflict('Synthetic memory fixture changed')
        elif memory_path.exists() or memory_path.is_symlink():
            raise RestoreConflict('Unregistered synthetic memory fixture')
        for task in TASKS:
            if read(self.work/'splits'/f'{task}.json')!=manifest(fixture(task)): raise RestoreConflict('Data manifest changed')
        return {'mode':'simulation','real_requests':0,'real_submissions':0,'real_dynamic':'blocked','engine_hash':engine_hash()}
    def evaluate_pending(self, version=None):
        self.preflight()
        if version is not None:
            self.vm.get(version)
        with lock(self.work / "pending-lock"):
            results = []
            for node in self.vm.rebuild()["nodes"]:
                item = node.get("pending_evaluation")
                if item and (version is None or node["version_id"] == version):
                    results.append(self.evaluate(node["version_id"], item["task"], item["tier"], item["ratio"]))
            return results

    def evaluate(self,vid,task,tier,ratio,mode='fresh_search',source=None,strategy=None,
                 *, responses=None, acknowledge=None):
        self.preflight(); v=self.vm.get(vid); data=fixture(task)
        ratio=float(ratio)
        if ratio not in data['levels'] or tier not in ('L1','L2') or mode not in ('fresh_search','replay','refine'):
            raise ConfigError('Invalid evaluation unit')
        # A tier has exactly one fresh-search origin. Promotions derive from that
        # origin's committed deadline/ledger instead of minting another budget.
        if mode == 'fresh_search' and tier == 'L1' and ratio != data['levels'][0]:
            raise ConfigError('L1 fresh search requires the task first ratio; use replay or refine with a committed source')
        if (tier=='L2')!=(ratio==1. and task=='spooky-author-identification' and mode=='fresh_search') and tier=='L2' and ratio!=1.: raise ConfigError('L2 requires full ratio')
        if read(self.vm.root/vid/'admission.json')['status']!='passed': raise AdmissionError('L0 not passed')
        harness=self.vm.root/vid/'harness'
        p, _ = validate(harness)
        plan = tuple(p.get("actions", ())) if strategy is None and mode == "fresh_search" else ()
        strategy = strategy or p["strategy"]
        if strategy not in ('oneshot','independent','greedy','tree'): raise ConfigError('Unknown strategy')
        cfg=self.config['limits'][tier]
        if len(plan) > min(cfg['max_calls'], cfg['max_actions']):
            raise BudgetExhausted('Fixed plan exceeds the shared budget')
        maximum = len(plan) if plan else (1 if strategy == 'oneshot' else min(3, cfg['max_calls']))
        if mode != 'fresh_search' and (responses is not None or acknowledge is not None):
            raise ConfigError('Offline response overrides are for fresh search only')
        scripted = validate_responses(responses, maximum)
        if acknowledge is not None:
            safe_id(acknowledge)
        common=evaluation_protocol(self.config,task,tier,ratio,mode)
        parent = None
        previous_calls = 0
        if mode in ("replay", "refine"):
            if (not source or source["version_id"] != vid or source["task"] != task or
                    source["tier"] != tier or source["repeat"] != self.config['repeat'] or
                    source["ratio"] >= ratio or not source.get("frozen")):
                raise ConfigError("Invalid promotion source")
            source_id = safe_id(source["evaluation_id"])
            source_dir = self.work / "evaluations" / vid / source_id
            committed = read(source_dir / "evaluation.json")
            if committed != source or committed["status"] != "done":
                raise IntegrityError("Promotion requires a committed evaluation")
            source_common = evaluation_protocol(self.config,task,tier,source['ratio'],source['mode'])
            if source['mode'] == 'refine':
                source_common['refine_source_ratio'] = source['refine_source_ratio']
            verify_evaluation_receipt(self.work,v,source_dir,source_common)
            parent = committed["frozen"]
            draft = self.work / rel(parent["draft_ref"])
            if sha(draft) != parent["code_sha256"]:
                raise IntegrityError("Promotion source changed")
            if mode == "refine":
                if source["tier"] != tier or source["mode"] != "fresh_search":
                    raise ConfigError("REFINE requires a fresh source from the same tier")
                previous_calls = source["usage"]["calls"]
                if previous_calls >= cfg["max_calls"] or source["actions"] >= cfg["max_actions"]:
                    raise BudgetExhausted("REFINE source budget exhausted")
                common["refine_source_ratio"] = source["ratio"]
        elif source is not None:
            raise ConfigError("Fresh search cannot accept a promotion source")
        ch = digest(common)
        key = [vid, ch, source_id] if mode == "refine" else [vid, ch]
        eid = "E" + digest(key)[:16]
        path=self.work/'evaluations'/vid/eid; path.mkdir(parents=True,exist_ok=True)
        cp=CheckpointStore(path/'checkpoint.json')
        identity={'version':vid,'harness_hash':v['harness_hash'],'engine_hash':v['engine_hash'],'protocol_hash':ch,
                  'execution_key':digest([vid,v['harness_hash'],v['engine_hash'],ch]),'strategy':strategy}
        if scripted is not None:
            identity['fixture_response_hash'] = digest(scripted)
        if plan:
            identity['plan'] = list(plan)
        if parent:
            identity["promotion_source"] = source_id
        if mode == "refine":
            claim = source_dir / "refine_claim.json"
            with lock(source_dir / "refine-lock"):
                if claim.exists() and read(claim)["evaluation_id"] != eid:
                    raise BudgetExhausted("REFINE budget already committed to another target")
                if not claim.exists():
                    save(claim, {"evaluation_id": eid})
        with lock(path/'writer-lock'), record_cancellation(cp, path, cfg, previous_calls):
            if cp.path.exists():
                receipt=cp.restore(identity); s=receipt['state']; seq=receipt['seq']
            else:
                start=self.clock(); seq=0
                s={'identity':identity,'start':start,'deadline':start+cfg['seconds'],'last_clock':start,
                   'ledger':[],'attempts':[],'pending':None,'actions':0,'frozen':None,'policy':None,
                   'pause':None}
                if parent:
                    s["deadline"], s["actions"] = source["deadline"], source["actions"]
                if mode == "replay":
                    s["pending"] = {"attempt_id": parent["attempt_id"], "variant": parent["variant"],
                                    "parent_attempt_id": None, "state": "response_saved",
                                    "source_code": draft.read_text(encoding="utf-8"), "retry": 0,
                                    "replay": True, "strategy": strategy, "branch": parent.get("branch"),
                                    "export_weight": parent.get("weight_status") != "unavailable"}
                seq=cp.commit(seq,s)['seq']
            ledger_path = path / 'request_ledger.json'
            if cp.path.exists() and (not ledger_path.exists() or read(ledger_path) != s['ledger']):
                save(ledger_path, s['ledger'])
            def commit(stage):
                nonlocal seq
                s['last_clock']=self.clock()
                seq=cp.commit(seq,s)['seq']
                save(ledger_path, s['ledger'])
                self.fault(stage)
                self.backup_checkpoint()
            def paused_report():
                pause = s['pause']
                summary = {'status': 'paused', 'evaluation_id': eid, 'deadline': s['deadline'],
                           'pause': pause, 'usage': usage(s['ledger']), 'simulation': True}
                save(path / f"pause-{safe_id(pause['request_id'])}.json", summary)
                return summary
            def check_time():
                if self.clock()<s['last_clock']: raise RestoreConflict('Clock moved backward')
                return self.clock()<s['deadline']
            def log(cat, suffix, **kw):
                event(self.work,cat,eid+'-'+suffix,version=vid,evaluation=eid,level=ratio,**kw)
            if not check_time() and not (path/'evaluation.json').exists() and not s['policy']:
                status='expired'
            else: status='running'
            if (path/'evaluation.json').exists():
                previous=read(path/'evaluation.json')
                if previous['identity']!=identity: raise RestoreConflict('Evaluation identity changed')
                if previous.get('frozen'):
                    for key, hashkey in [('draft_ref', 'code_sha256'), ('prediction_ref', 'prediction_sha256')]:
                        checked_artifact(self.work, path, previous['frozen'][key], previous['frozen'][hashkey])
                history = best_history(s['attempts'])
                if previous.get('best_weight_history') != history or read(path / 'best_weights.json') != history:
                    raise IntegrityError('Best weight history changed')
                for entry in history:
                    verify_weight(self.work, path, entry)
                if s.get('policy') and (s['policy'].get('protocol_hash') != ch or
                                        sha(path/'policy'/'submission.csv') != s['policy']['prediction_sha256']):
                    raise IntegrityError('Policy prediction changed')
                self.backup_checkpoint(finished=True)
                return previous
            acknowledgements = s.setdefault("acknowledgements", [])
            if acknowledge in acknowledgements:
                acknowledge = None
            if s["pause"] and status == "running":
                pause = s["pause"]
                if acknowledge is not None and acknowledge != pause["request_id"]:
                    raise RestoreConflict("Acknowledgement does not match the paused request")
                if acknowledge is None or self.clock() < pause["resume_not_before"]:
                    return paused_report()
                log("decision", pause["request_id"] + "-acknowledged", status="acknowledged",
                    request_id=pause["request_id"], http_status=pause["http_status"])
                s["pause"] = None
                acknowledgements.append(acknowledge)
                commit("pause_acknowledged")
            elif acknowledge is not None and status == "running":
                raise RestoreConflict("No matching paused request to acknowledge")
            dispatch(harness,self.work,vid,eid,'before_plan',eid+'-plan',{})
            count = len(scripted) if scripted is not None else maximum
            if mode in ('replay', 'refine'): count = 1
            while status=='running' and len(s['attempts'])<count and check_time():
                q=s['pending']
                if q is None:
                    if mode=='replay' or previous_calls + len(s['ledger'])>=cfg['max_calls'] or s['actions']>=cfg['max_actions']: break
                    i=len(s['attempts'])+1; aid=f'A{i:03d}'; rid=eid+'-'+aid
                    selected_strategy = plan[i - 1] if plan else strategy
                    parent = route(selected_strategy, s["attempts"])
                    feedback = next((a for a in s["attempts"] if a["attempt_id"] == parent), {})
                    if mode == "refine":
                        feedback = source["frozen"]
                        parent = source_id + "/" + feedback["attempt_id"]
                    branch = feedback.get("branch") or aid
                    effects=dispatch(harness,self.work,vid,eid,'before_generate',rid+'-generate',{'columns':len(data['classes'])})
                    prompt=render(harness,'debug' if feedback and feedback['status']!='valid' else 'generate',
                                  {'task':task,'parent':parent or '', 'dev':feedback.get('dev_score'),'error':feedback.get('status'),'context':effects})
                    save(path/f'{aid}_prompt.json',prompt)
                    log('decision',aid,attempt=aid,status='planned',strategy=selected_strategy,parent_attempt_id=parent,branch=branch)
                    q={'attempt_id':aid,'parent_attempt_id':parent,'state':'reserved','retry':0,'replay':False,'strategy':selected_strategy,'branch':branch}
                    s['pending']=q; s['actions']+=1
                    s['ledger'].append({'request_id':rid,'status':'reserved','usage':None})
                    commit('request_reserved')
                    response = scripted[i - 1] if scripted is not None else {
                        "variant": default_variant(i, selected_strategy, task, mode)
                    }
                    if "http_status" in response:
                        http = response["http_status"]
                        retry_after = response.get("retry_after", 0)
                        failure = f"http_{http}"
                        q.update(state="response_saved", variant=failure,
                                 pause={"request_id": rid, "http_status": http, "retry_after": retry_after,
                                        "resume_not_before": self.clock() + retry_after})
                        s["ledger"][-1].update(status=failure, http_status=http, usage=None)
                    else:
                        variant = response["variant"]
                        code = "# fixture draft, never executed\nVARIANT = " + repr(variant) + "\n"
                        if mode == "refine":
                            code += "# Frozen parent: " + source["frozen"]["code_sha256"] + "\n"
                        export_weight = response.get("export_weight", True)
                        if not export_weight:
                            code += "# Fixture output contract omits model weights\n"
                        q.update(state="response_saved", variant=variant, source_code=code,
                                 export_weight=export_weight)
                        s["ledger"][-1].update(status="response_saved",
                                               usage={"input": len(str(prompt)) // 4, "output": len(code) // 4})
                    commit('response_saved')
                elif q['state']=='reserved':
                    s['ledger'][-1]['status']='unknown'
                    q.update(state='response_saved',variant='unknown_request',source_code='# unknown request\n')
                    commit('unknown_request')
                aid=q['attempt_id']; variant=q['variant']
                if not q['replay']:
                    item = s['ledger'][-1]
                    log('api',aid,attempt=aid,status=item['status'],usage=item['usage'],
                        request_id=item['request_id'],http_status=item.get('http_status'),real=False)
                if variant in FAILURE_STATES:
                    a=dict(attempt_id=aid,parent_attempt_id=q['parent_attempt_id'],status=variant,dev_score=None,strategy=q['strategy'],branch=q['branch'])
                    s['attempts'].append(a); s['pending']=None
                    if 'pause' in q:
                        s['pause'] = q['pause']
                        log('decision', aid+'-paused', status='paused', **s['pause'])
                    commit('attempt_committed')
                    if s['pause']:
                        return paused_report()
                    continue
                draft=path/f'{aid}_solve.py'
                if not draft.exists(): atomic(draft,q['source_code'].encode())
                if sha(draft)!=hashlib.sha256(q['source_code'].encode()).hexdigest(): raise IntegrityError('Draft changed')
                if q['state'] in ('response_saved','executing'):
                    if q['state']=='executing': q['retry']+=1
                    xid=f'{aid}_X{q["retry"]:03d}'; q['execution_id']=xid
                    q['state']='executing'; commit('executing')
                    dispatch(harness,self.work,vid,eid,'before_execute',eid+'-'+xid+'-before',{})
                    out=path/xid; out.mkdir(exist_ok=True)
                    dv=view(data,ratio,'dev')
                    model=train_model(dv['train'],dv['label'],dv['classes'],variant)
                    q['weight'] = describe_weight(self.work, out, model, data, common, variant,
                                                  q.get('export_weight', True))
                    preds=predict(model,dv['test'])
                    write_predictions(out/'dev_predictions.csv',preds,data['classes'])
                    q.update(state='predictions_saved',prediction_hash=sha(out/'dev_predictions.csv'))
                    dispatch(harness,self.work,vid,eid,'after_execute',eid+'-'+xid+'-after',{})
                    commit('predictions_saved')
                out=path/q['execution_id']
                if q['state']=='predictions_saved':
                    if sha(out/'dev_predictions.csv') != q['prediction_hash']:
                        raise IntegrityError('Prediction changed')
                    verify_weight(self.work, path, q['weight'])
                    q['dev_score']=score(read_predictions(out/'dev_predictions.csv',data['classes']),data['dev'],data['label'],data['classes'])
                    q['state']='dev_scored'; commit('dev_scored')
                a={'attempt_id':aid,'parent_attempt_id':q['parent_attempt_id'],'execution_id':q['execution_id'], 'strategy':q['strategy'], 'branch':q['branch'],
                   'retry_of':f'{aid}_X{q["retry"]-1:03d}' if q['retry'] else None,'status':'valid','variant':variant,
                   'dev_score':q['dev_score'],'draft_ref':draft.relative_to(self.work).as_posix(),'code_sha256':sha(draft),
                   'prediction_ref':(out/'dev_predictions.csv').relative_to(self.work).as_posix(),'prediction_sha256':q['prediction_hash'],
                   **q['weight'],
                   'elapsed_seconds':self.clock()-s['start']}
                dispatch(harness,self.work,vid,eid,'after_evaluate',eid+'-'+aid+'-eval',{'dev':a['dev_score']})
                log('experiment',aid,attempt=aid,execution=q['execution_id'],status='valid',artifact_refs=[a['draft_ref'], a['prediction_ref']] +
                    ([a['weight_ref'], a['weight_manifest_ref']] if a['weight_status'] == 'available' else []),
                    weight_status=a['weight_status'])
                s['attempts'].append(a); s['pending']=None; commit('attempt_committed')
            valid=[a for a in s['attempts'] if a['status']=='valid']
            if valid and s['frozen'] is None:
                s['frozen']=min(valid,key=lambda a:(a['dev_score'],a['attempt_id']))
                save(path/'frozen.json',s['frozen']); commit('level_frozen')
            if s['frozen'] and s['policy'] is None and check_time():
                f=s['frozen']; out=path/'policy'; out.mkdir(exist_ok=True)
                receipt=out/'receipt.json'
                if not receipt.exists():
                    req=out/'request.json'
                    # Only trusted worker receives a verified frozen reference. A candidate cannot
                    # invoke this process; no policy scores enter generation feedback.
                    save(req, {'mode': 'offline_fixture', 'target_role': 'policy',
                               'protocol': common, 'frozen_sha256': digest(f)})
                    env={'PYTHONIOENCODING':'utf-8','PYTHONDONTWRITEBYTECODE':'1'}
                    if os.name=='nt': env['SystemRoot']=os.environ.get('SystemRoot','C:\\Windows')
                    run_worker([sys.executable,'-B','-m','a11v09.policy_worker',str(req.absolute()),str(out.absolute())],
                               cwd=Path(__file__).parent.parent, env=env,
                               timeout=max(0.1,min(60,s['deadline']-self.clock())))
                (out / 'request.json').unlink(missing_ok=True)
                s['policy']=read(receipt)
                if (s['policy']['frozen_sha256'] != digest(f) or s['policy'].get('protocol_hash') != ch or
                        sha(out/'submission.csv') != s['policy']['prediction_sha256']):
                    raise IntegrityError('Policy receipt mismatch')
                commit('policy_scored')
            status='done' if s['policy'] else 'incomplete' if valid or not check_time() else 'no_valid'
            weight_history = best_history(s['attempts'])
            for entry in weight_history:
                verify_weight(self.work, path, entry)
            save(path / 'best_weights.json', weight_history)
            summary=dict(schema_version='9.1',version_id=vid,evaluation_id=eid,identity=identity,**common,common_hash=ch,
                         status=status,direction='min',best_weight_history=weight_history,dev_best=s['frozen']['dev_score'] if s['frozen'] else None,
                         policy_score=s['policy']['score'] if s['policy'] else None,frozen=s['frozen'],
                         first_status=s['attempts'][0]['status'] if s['attempts'] else None,
                         first_valid_seconds=valid[0]['elapsed_seconds'] if valid else None,
                         first_valid_attempt_id=valid[0]['attempt_id'] if valid else None,
                         fixture_response_hash=identity.get('fixture_response_hash'),
                         attempts=s['attempts'],valid_rate=len(valid)/len(s['ledger']) if s['ledger'] else None,
                         coverage=1.0 if s['frozen'] else 0.0,
                         failure_counts={k:sum(a['status']==k for a in s['attempts']) for k in FAILURE_STATES},
                         execution_successes=len(valid),usage=usage(s['ledger']),deadline=s['deadline'],actions=s['actions'],
                         wall_seconds=self.clock()-s['start'],simulation=True)
            dispatch(harness,self.work,vid,eid,'on_finish',eid+'-finish',{'frozen':bool(s['frozen'])})
            save(path/'usage.json',summary['usage']); save(path/'evaluation.json',summary)
            log('evaluation','done',status=status,dev_score=summary['dev_best'],policy_score=summary['policy_score'])
            self.vm.rebuild()
            self.backup_checkpoint(finished=True)
            return summary
