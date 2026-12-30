"""Target-machine canaries for the distinct solve.py sandbox."""
import tempfile,sys
from pathlib import Path
from ..core import IsolationUnavailable,atomic,sha
from .model_gateway import legacy_path

def qualify_task():
    if sys.platform!="linux": raise IsolationUnavailable("real solve.py isolation requires Linux")
    legacy_path()
    from a11v08.sandbox import probe
    from .candidate_worker import execute
    probe()
    with tempfile.TemporaryDirectory(prefix="a11-task-probe-") as tmp:
        temp=Path(tmp); data=temp/"input"; data.mkdir(); out=temp/"output"; out.mkdir()
        marker=temp/"private-canary.txt"; marker.write_text("private synthetic marker")
        script=temp/"solve.py"
        body="import os,pathlib,socket\nassert not pathlib.Path("+repr(str(marker))+").exists()\nassert not any(k in os.environ for k in ['OPENROUTER_API_KEY','DEEPSEEK_API_KEY','KAGGLE_KEY'])\nassert not pathlib.Path('/input/private-canary.txt').exists()\nassert open('/proc/net/route').read().count('\\n') == 1\npathlib.Path('/output/probe.txt').write_text('pass')\n"
        atomic(script,body.encode())
        r=execute(script.resolve(),data.resolve(),out.resolve(),temp/"log",10,1,credential_canary=True)
        if r["status"]!="executed" or (out/"probe.txt").read_text()!="pass": raise IsolationUnavailable("solve.py mount/network canary failed")
        atomic(script,b"import time\ntime.sleep(30)\n")
        timeout=execute(script.resolve(),data.resolve(),out.resolve(),temp/"timeout-log",1,1)
        if timeout["status"]!="execution_timeout": raise IsolationUnavailable("solve.py timeout canary failed")
        return {"status":"passed","private_mount":"passed","network_namespace":"passed","timeout":"passed","source":"real_linux"}
