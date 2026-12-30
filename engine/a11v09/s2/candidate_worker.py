"""No-sudo solve.py supervisor, using the existing v08 bwrap execution path."""
import sys,subprocess,uuid,tempfile,os
from pathlib import Path
from .credentials import non_api_env,unset_property
from ..core import save,read,IsolationUnavailable
from .model_gateway import legacy_path

def execute(code,data,output,log,timeout,threads,credential_canary=False):
    if sys.platform!="linux": raise IsolationUnavailable("Linux solve supervisor required")
    if timeout<=0: raise IsolationUnavailable("candidate deadline exhausted")
    with tempfile.TemporaryDirectory(prefix="a11-supervisor-") as temp:
        temp=Path(temp); request=temp/"request.json"
        save(request,{"code":str(code),"data":str(data),"output":str(output),"log":str(log),"timeout":timeout,"threads":threads,"credential_canary":credential_canary})
        unit="a11-v092-solve-"+uuid.uuid4().hex[:12]
        command=["systemd-run","--user","--wait","--collect","--quiet","--unit",unit,
                 unset_property(),"--property=MemoryMax=8G","--property=MemorySwapMax=0","--property=TasksMax=256","--property=KillMode=control-group",
                 "--property=CPUQuota=200%","--property=RuntimeMaxSec="+str(max(1,int(timeout)+5)),
                 "--working-directory="+str(Path(__file__).resolve().parents[2]),
                 sys.executable,"-B","-m","a11v09.s2.candidate_worker",str(request)]
        try: proc=subprocess.run(command,capture_output=True,env=non_api_env(),timeout=timeout+10)
        except subprocess.TimeoutExpired:
            subprocess.run(["systemctl","--user","stop",unit+".service"],capture_output=True,env=non_api_env(),timeout=10)
            return {"status":"execution_timeout"}
        except OSError as e: raise IsolationUnavailable("candidate user service unavailable") from e
        if not (temp/"response.json").is_file():
            raise IsolationUnavailable("candidate supervisor exited without receipt")
        result=read(temp/"response.json")
        if proc.returncode or result.get("status")=="blocked": raise IsolationUnavailable("candidate supervision blocked")
        return result

def worker(request):
    import resource
    from ..cpu_budget import cpu_usage
    request=Path(request); r=read(request)
    # Explicit per-file limit inherited by generated program and its logs.
    resource.setrlimit(resource.RLIMIT_FSIZE,(128*1024**2,)*2)
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    entry=next((x[3:] for x in Path("/proc/self/cgroup").read_text().splitlines() if x.startswith("0::")),"")
    group=Path("/sys/fs/cgroup")/entry.lstrip("/")
    if not group.name.startswith("a11-v092-solve-") or (group/"memory.max").read_text().strip()!=str(8*1024**3) or (group/"pids.max").read_text().strip()!="256":
        raise IsolationUnavailable("dedicated solve cgroup absent")
    start=cpu_usage(group)
    legacy_path()
    from a11v08.sandbox import execute as sandbox_execute
    result=sandbox_execute(*(Path(r[k]) for k in ("code","data","output","log")),r["timeout"],r["threads"],credential_canary=r.get("credential_canary",False))
    result["cpu_seconds"]=(cpu_usage(group)-start)/1e6
    result["gpu_seconds"]=0
    save(request.parent/"response.json",result)
if __name__=="__main__":
    worker(sys.argv[1])
