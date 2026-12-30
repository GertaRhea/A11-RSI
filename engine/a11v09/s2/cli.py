import argparse,json,sys,unittest
from pathlib import Path
from ..core import redact
from ..archive import verify
from .campaign import CampaignController
from .report import export_campaign,backup,restore

def dispatch(argv):
    p=argparse.ArgumentParser(prog="A11 s2")
    sub=p.add_subparsers(dest="command",required=True)
    for name in ("test","init","check","run","resume","status","render","backup","verify-backup","restore","reconcile","verify-smoke"):
        q=sub.add_parser(name)
        if name not in ("test","verify-backup","restore"): q.add_argument("--work",type=Path,required=True)
        if name in ("test","run","resume"): q.add_argument("--offline",action="store_true")
        if name in ("run","resume"): q.add_argument("--allow-api",action="store_true")
        if name=="check": q.add_argument("--no-network",action="store_true")
        if name=="init": q.add_argument("--config",type=Path,required=True)
        if name in ("init","restore"): q.add_argument("--paths",type=Path)
        if name in ("backup","restore"): q.add_argument("--dest",type=Path,required=True)
        if name=="backup": q.add_argument("--volume-bytes",type=int)
        if name in ("verify-backup","restore"): q.add_argument("--bundle",type=Path,required=True)
        if name=="reconcile":
            q.add_argument("--request-id",required=True)
            group=q.add_mutually_exclusive_group(); group.add_argument("--abandon-unknown",action="store_true"); group.add_argument("--retry",action="store_true")
    a=p.parse_args(argv)
    try:
        if a.command=="test":
            if not a.offline: p.error("test requires --offline")
            return 0 if unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.discover("tests/s2")).wasSuccessful() else 1
        if a.command=="init": result=CampaignController.init(a.work,a.config,a.paths).status()
        elif a.command=="verify-backup": result=verify(a.bundle)
        elif a.command=="restore": result=restore(a.bundle,a.dest,a.paths)
        else:
            c=CampaignController(a.work)
            if a.command in ("run","resume"):
                if c.offline and not a.offline or not c.offline and not a.allow_api or c.offline and a.allow_api or not c.offline and a.offline: p.error("explicit matching --offline or --allow-api required")
                result=c.run()
            elif a.command=="status": result=c.status()
            elif a.command=="check": result=c.preflight()
            elif a.command=="render": result=export_campaign(c)
            elif a.command=="verify-smoke":
                from .smoke_receipts import verify_smoke
                result=verify_smoke(c)
            elif a.command=="backup": result={"bundle":str(backup(c,a.dest,a.volume_bytes))}
            elif a.command=="reconcile":
                from ..core import lock
                with lock(c.work/"campaign-lock"): c.budget.reconcile(a.request_id,a.abandon_unknown,a.retry)
                result=c.status()
        print(json.dumps(redact(result),ensure_ascii=False,indent=2,allow_nan=False))
        return 2 if result.get("status") in ("blocked","paused","incomplete") else 0
    except (ValueError,OSError,KeyError,RuntimeError) as exc:
        print(redact(f"{type(exc).__name__}: {exc}"),file=sys.stderr); return 2

if __name__=="__main__": raise SystemExit(dispatch(sys.argv[1:]))
