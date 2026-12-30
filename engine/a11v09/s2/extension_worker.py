"""Extension dispatch through a dedicated supervised systemd user service.

No candidate module is loaded by the campaign. The child verifies the same
T26 qualification and calls RC14 ManualRunner in the required cgroup.
"""
import os,sys,time,uuid,subprocess,tempfile
from pathlib import Path
from .credentials import non_api_env,unset_property
from ..core import IntegrityError,IsolationUnavailable,AdmissionError,read,save,sha
from ..sandbox import manual_fingerprint
from ..manual import CHECKS

def verify_qualification(path):
    path=Path(path)
    q=read(path); sup=read(path.parent.parent/"cpu_budget_receipt.json")
    if sup.get("status")!="pass" or sup.get("mode")!="sandbox-t26" or sup.get("qualification_sha256")!=sha(path):
        raise IsolationUnavailable("supervised T26 required")
    identity=manual_fingerprint()
    if q.get("status")!="passed" or q.get("identity")!=identity or set(q.get("checks",{}))!=CHECKS or any(v!="pass" for v in q["checks"].values()):
        raise IsolationUnavailable("T26 identity mismatch")
    return identity

class SupervisedExtensionRunner:
    def __init__(self,qualification):
        self.qualification=Path(qualification).resolve()
        self.identity=verify_qualification(self.qualification)
    def _call(self,directory,code,contract,op,**kwargs):
        directory=Path(directory).resolve()
        directory.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="a11-extension-") as temp:
            temp=Path(temp)
            request=temp/"request.json"
            save(request,{"directory":str(directory),"source":code.decode("utf-8"),"contract":contract,"op":op,
                          "qualification":str(self.qualification),**kwargs})
            unit="a11-v091-v09-"+uuid.uuid4().hex[:12]
            cmd=["systemd-run","--user","--wait","--collect","--quiet","--unit",unit,
                 unset_property(),"--property=MemoryMax=268435456","--property=MemorySwapMax=0","--property=TasksMax=16","--property=KillMode=control-group",
                 "--property=RuntimeMaxSec=40","--working-directory="+str(Path(__file__).resolve().parents[2]),
                 sys.executable,"-B","-m","a11v09.s2.extension_worker","supervise",str(request)]
            try:
                p=subprocess.run(cmd,capture_output=True,env=non_api_env(),timeout=45)
            except (OSError,subprocess.TimeoutExpired) as e:
                raise IsolationUnavailable("extension supervisor unavailable") from e
            response=temp/"response.json"
            if not response.exists(): raise IsolationUnavailable("extension supervisor did not return receipt")
            r=read(response)
            if r.get("status")=="rejected": raise AdmissionError(r["error"])
            if p.returncode or r["status"]!="passed": raise IsolationUnavailable("extension supervision blocked")
            return r["result"]
    def admit(self,directory,code,contract,cases):
        return self._call(directory,code,contract,"admit",cases=cases)
    def invoke(self,directory,code,contract,payload,receipt):
        return self._call(directory,code,contract,"invoke",payload=payload,receipt=receipt)

def worker(path):
    from ..manual import ManualRunner
    from ..sandbox import SandboxBridge,WorkerTimedOut,WorkerFailed
    from ..cpu_budget import require_supervisor
    require_supervisor()
    r=read(path); verify_qualification(r["qualification"])
    runner=ManualRunner(SandboxBridge())
    code=r["source"].encode(); directory=Path(r["directory"])
    try:
        if r["op"]=="admit": result=runner.admit(directory,code,r["contract"],r["cases"])
        elif r["op"]=="invoke": result=runner.invoke(directory,code,r["contract"],r["payload"],r["receipt"])
        else: raise AdmissionError("unknown extension operation")
        response={"status":"passed","result":result}
    except (WorkerTimedOut,WorkerFailed) as e:
        response={"status":"rejected" if r["contract"]["kind"]=="policy" else "blocked","error":"policy candidate timeout or failed execution" if r["contract"]["kind"]=="policy" else (str(e) if isinstance(e,WorkerTimedOut) else type(e).__name__)}
    except IsolationUnavailable as e: response={"status":"blocked","error":str(e)}
    except AdmissionError as e: response={"status":"rejected","error":str(e)}
    except (ValueError,OSError) as e: response={"status":"blocked","error":type(e).__name__}
    save(path.parent/"response.json",response)

def supervise(path):
    from ..cpu_budget import current_group,cpu_usage,BUDGET_USEC,INTERVAL_SECONDS,DEADLINE_SECONDS
    group=current_group(); start=cpu_usage(group); deadline=time.monotonic()+DEADLINE_SECONDS
    child=subprocess.Popen([sys.executable,"-B","-m","a11v09.s2.extension_worker","worker",str(path)],
                            env={"HOME":str(path.parent),"PATH":"/usr/bin:/bin","LC_ALL":"C.UTF-8","A11_V09_SUPERVISOR_PID":str(os.getpid())})
    while child.poll() is None:
        if cpu_usage(group)-start>=BUDGET_USEC or time.monotonic()>=deadline:
            save(path.parent/"response.json",{"status":"blocked","error":"supervisor budget exhausted"})
            return 2 # systemd control group reaps descendants
        time.sleep(INTERVAL_SECONDS)
    return child.returncode

if __name__=="__main__":
    mode,path=sys.argv[1:]; path=Path(path)
    if mode=="supervise": raise SystemExit(supervise(path))
    worker(path)
