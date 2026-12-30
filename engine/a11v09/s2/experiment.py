"""L1 candidate evidence. Reporting never controls scoring or selection."""
import math
import stat
from .contracts import parse_strict

CONTRACT = """
REQUIRED in the script: after both CSVs, write experiment_report.json to --output-dir using json.dump, allow_nan=False. Isolate reporting errors from prediction exit status.
Exact example for a single unmeasured run (replace with actual values):
{"hypothesis":"sparse features capture style","method":"word tfidf LR C=1","validation":"none","metric":null,"trials":[{"name":"lr","score":null}],"selected":"lr","reason":"single run","fallback":false,"fallback_reason":null,"reflection":"no clear diagnosis"}
Use only existing train-internal results. Never add fits or validation for reporting. validation=none requires null metric and scores. holdout or cv requires metric and at least one finite measured score. Include attempted alternatives (1-8 unique names including selected), null for unavailable scores. Explain selection. For runtime downgrade set fallback=true, give fallback_reason and actual method. Otherwise use false and null.
Give a short factual diagnosis in reflection, or "no clear diagnosis". No next steps, instructions, paths, samples, secrets or logs. Single-line strings without slashes, max 160 chars (method 256, metric 32, names 64). UTF-8 JSON <=4096 bytes.
"""

def read_report(out):
    from .investigation import safe
    from .behavior import private_marker
    path = out / "experiment_report.json"
    result = {"source":"candidate_self_report","status":"invalid"}
    def label(s, n):
        return (type(s) is str and 0 < len(s) <= n and s.strip() == s
                and s.isprintable() and "/" not in s and "\\" not in s and safe(s) == s and not private_marker(s))
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 4096:
            return result
        obj = parse_strict(path.read_bytes().decode("utf8"))
        if type(obj) is not dict or set(obj) != {
            "hypothesis","method","validation","metric","trials","selected",
            "reason","fallback","fallback_reason","reflection"}:
            return result
        if (not all(label(obj[k],160) for k in ("hypothesis","reason","reflection"))
                or not label(obj["method"],256) or type(obj["fallback"]) is not bool
                or type(obj["trials"]) is not list or not 1 <= len(obj["trials"]) <= 8):
            return result
        if obj["fallback"]:
            if not label(obj["fallback_reason"],160):
                return result
        elif obj["fallback_reason"] is not None:
            return result
        if obj["validation"] == "none":
            if obj["metric"] is not None:
                return result
        elif obj["validation"] not in ("holdout","cv") or not label(obj["metric"],32):
            return result
        names = set()
        for t in obj["trials"]:
            if type(t) is not dict or set(t) != {"name","score"} or not label(t["name"],64) or t["name"] in names:
                return result
            names.add(t["name"])
            s = t["score"]
            if s is not None and (obj["validation"] == "none" or type(s) not in (int,float) or not math.isfinite(s)):
                return result
        measured = sum(t["score"] is not None for t in obj["trials"])
        if obj["validation"] != "none" and not measured:
            return result
        if type(obj["selected"]) is str and obj["selected"] in names:
            result.update(status="available",data=obj,measured_count=measured)
    except FileNotFoundError:
        result["status"]="missing"
    except (OSError,ValueError,RecursionError,OverflowError,TypeError):
        pass
    return result
