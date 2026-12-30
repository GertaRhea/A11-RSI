"""Fail closed on unreviewed files or likely secrets. Never print matched values."""
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
RULES = {
    "known-token": r"(?i)(?:sk-(?:or-v1-)?[a-z0-9_-]{16,}|gh[pousr]_[a-z0-9]{20,}|github_pat_[a-z0-9_]{20,}|AKIA[A-Z0-9]{16}|AIza[a-z0-9_-]{25,}|xox[baprs]-[a-z0-9-]{10,})",
    "private-key": r"-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----",
    "credential-literal": r"""(?i)(?:api[_-]?key|access[_-]?token|secret[_-]?key|password|authorization)["']?\s*[:=]\s*["'][^"'\s]{8,}["']""",
    "local-path": r"(?i)(?:[a-z]:[\\/]+users[\\/]+[^\\/\s]+|/mnt/c/users/|/home/gerta|/home/agent|F:[\\/]+)",
    "private-host": r"(?i)tk\.lanxiongai\.com|(?:https?://[^\s/]+@)|(?:[\w.+-]+@(?:gmail|outlook|qq)\.com)",
}
FORBIDDEN_DIRS = {"data", "runtime", "results", "outputs", "work", "backups", "memory", "requests", "evaluations", "__pycache__", "qualification", "launch_settings", "gate_audit", "cache", "runs", "logs", "analysis_output", "artifacts"}
ALLOWED_EXTENSIONS = {".py", ".json", ".md", ".sh", ".lock", ".txt", ".example", ""}
# Only these exact synthetic values, in their original test files, are exempt.
TEST_EXEMPTIONS = {
    ("engine/tests/test_foundation.py", "credential-literal"): "api_key':'secretvalue'",
    ("engine/tests/s3/test_net01.py", "private-host"): "http://user:secret@",
}


def main():
    manifest = json.loads((ROOT / "RELEASE_MANIFEST.json").read_text(encoding="utf8"))
    listed = set(manifest["files"])
    issues, files, exemptions = [], 0, 0
    for p in ROOT.rglob("*"):
        rel = p.relative_to(ROOT)
        if ".git" in rel.parts:
            continue
        name = rel.as_posix()
        if p.is_symlink():
            issues.append((name, "symlink"))
            continue
        if not p.is_file():
            continue
        files += 1
        if name != "RELEASE_MANIFEST.json" and name not in listed:
            issues.append((name, "unreviewed file"))
        if any(k.lower() in FORBIDDEN_DIRS for k in rel.parts[:-1]) or p.suffix.lower() not in ALLOWED_EXTENSIONS:
            issues.append((name, "private/generated path or binary"))
        if p.name.lower() in {"kaggle.json", ".env"} or p.name.lower().startswith(".env.") and p.name != ".env.example":
            issues.append((name, "credential file"))
        raw = p.read_bytes()
        if name in listed:
            item = manifest["files"][name]
            if len(raw) != item["size"] or hashlib.sha256(raw).hexdigest() != item["sha256"]:
                issues.append((name, "manifest mismatch"))
        try:
            content = raw.decode("utf-8-sig")
        except UnicodeError:
            issues.append((name, "non-text"))
            continue
        for number, line in enumerate(content.splitlines(), 1):
            if name == "scripts/check_public_release.py":
                continue  # patterns and fixture exemptions defined here
            for category, pattern in RULES.items():
                for match in re.finditer(pattern, line):
                    exemption = TEST_EXEMPTIONS.get((name, category))
                    if exemption and exemption == match.group():
                        exemptions += 1
                        continue
                    issues.append((f"{name}:{number}", category))
    for name in listed:
        if not (ROOT / name).is_file():
            issues.append((name, "missing source"))
    for path, category in issues:
        print(f"BLOCKED {category}: {path}")
    print(f"Scanned {files} files; {exemptions} known synthetic matches; {len(issues)} findings.")
    return int(bool(issues))


if __name__ == "__main__":
    sys.exit(main())

