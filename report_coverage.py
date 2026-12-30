"""Read-only L1 coverage for one campaign work directory or result ZIP."""
import json
import re
import sys
import zipfile
from collections import Counter
from pathlib import Path

def summarize(rows):
    counts = Counter()
    for row in rows:
        counts["attempts"] += 1
        counts["valid"] += int(bool(row.get("valid")))
        report = row.get("experiment") or {}
        status = report.get("status", "unavailable")
        counts[status] += 1
        if status == "available":
            data = report["data"]
            counts["degraded"] += int(data.get("fallback") is True)
            counts["measured" if any(t["score"] is not None for t in data["trials"]) else "unmeasured"] += 1
    checked = counts["available"] + counts["missing"] + counts["invalid"]
    return {**{k:counts[k] for k in "attempts valid available missing invalid unavailable measured unmeasured degraded".split()},
            "checked":checked, "report_coverage":counts["available"]/checked if checked else None,
            "valid_rate":counts["valid"]/counts["attempts"] if counts["attempts"] else None}

def read_rows(path):
    if path.is_dir():
        for file in path.glob("evaluations/V*/V*-L1/attempts/A*.json"):
            yield json.loads(file.read_bytes())
    else:
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if re.search(r"(?:^|/)evaluations/V[0-9]+/V[0-9]+-L1/attempts/A[0-9]+[.]json$",name):
                    yield json.loads(archive.read(name))

if __name__ == "__main__":
    result = summarize(read_rows(Path(sys.argv[1])))
    if not result["attempts"]:
        raise SystemExit("No L1 attempts found")
    print(json.dumps(result,indent=2))
