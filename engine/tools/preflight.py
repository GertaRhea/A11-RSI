"""Trusted target-machine qualification; no API calls."""
import sys,subprocess,uuid,os,shutil,tempfile
from pathlib import Path
from a11v09.core import IsolationUnavailable,save,read,atomic
from a11v09.s2.task_qualification import qualify_task
from a11v09.s2.credentials import non_api_env,unset_property
from a11v09.s2.extension_worker import verify_qualification
from a11v09.s2.adapters.registry import build_adapter,get_spec
from a11v09.s2.config import load_spec,ROOT

def check_host(qualification):
    if sys.platform!='linux' or sys.version_info[:2]!=(3,10):raise IsolationUnavailable('Ubuntu Linux CPython 3.10 required')
    if any(not shutil.which(n) for n in ('bwrap','systemd-run','systemctl')):raise IsolationUnavailable('missing systemd user or bubblewrap')
    import numpy,pandas,sklearn,scipy
    qualification=Path(qualification)
    if not qualification.exists():
        dest=qualification.parent.parent;dest.parent.mkdir(parents=True,exist_ok=True)
        cmd=['systemd-run','--user','--wait','--collect','--quiet','--unit','a11-v091-v09-'+uuid.uuid4().hex[:12], unset_property(),'--property=MemoryMax=268435456','--property=MemorySwapMax=0','--property=TasksMax=16','--property=KillMode=control-group','--working-directory='+str(ROOT),sys.executable,'-B','-m','a11v09.cpu_budget','--mode','sandbox-t26','--dest',str(dest)]
        subprocess.run(cmd,check=True,env=non_api_env(),timeout=900)
    verify_qualification(qualification);return qualify_task()

def check_task(task,paths):
    spec=load_spec(ROOT/'configs/s2'/f'{get_spec(task).alias}.formal.json');a=build_adapter(spec,paths)
    return {'status':'ready','task_id':spec['task_id'],'split_hash':a.verify(),'rows':{'L1':len(a.train['.3']),'L2':len(a.train['1.0']),'dev':len(a.dev),'policy':len(a.policy),'test':len(a.test)}}

def check_reference(task,paths):
    from a11v09.s2.candidate_worker import execute
    from a11v09.s2.spooky import write_rows
    spec=load_spec(ROOT/'configs/s2'/f'{get_spec(task).alias}.formal.json');a=build_adapter(spec,paths)
    with tempfile.TemporaryDirectory(prefix='a11-reference-') as tmp:
        root=Path(tmp);inputs=root/'input';outputs=root/'output';outputs.mkdir()
        # Use only a small training view. Whole Dev input is unlabeled and official test is not included.
        a.train['.3']=a.train['.3'][:min(1000,len(a.train['.3']))];a.materialize(inputs,'L1','search')
        r=execute(ROOT/'tools/reference_candidate.py',inputs,outputs,root/'log',180,2)
        if r['status']!='executed':raise IsolationUnavailable('trusted task reference script failed')
        value=a.score_dev(outputs/'dev_predictions.csv');a.validate_submission(outputs/'submission.csv','search')
        return {'status':'passed','validation_only':True,'requests':0,'metric':get_spec(task).metric,'dev_score':value}
