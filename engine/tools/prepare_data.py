"""Prepare a new local split from authorized competition CSVs; never downloads or uploads."""
import argparse
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil

from a11v09.core import digest, save, sha
from a11v09.s2.adapters.registry import get_spec, build_adapter
from a11v09.s2.adapters.table import read_csv, stable
from a11v09.s2.config import ROOT, load_spec
from a11v09.s2.model_gateway import legacy_path
from a11v09.s2.spooky import write_rows


def prepare(alias, raw, dest, fraction=0.2):
    task = get_spec(alias)
    if task.alias not in ("spooky", "leaf", "jigsaw", "may"):
        raise ValueError("Only the four qualified table tasks are supported")
    raw, dest = Path(raw).resolve(), Path(dest).resolve()
    if not 0 < fraction < 0.5:
        raise ValueError("Dev fraction must be between 0 and 0.5")
    if dest.exists() or raw == dest or raw.is_relative_to(dest) or dest.is_relative_to(raw):
        raise ValueError("Use a fresh destination separate from the raw data")
    fields, rows = read_csv(raw / "train.csv")
    test_fields, test = read_csv(raw / "test.csv")
    read_csv(raw / "sample_submission.csv")
    labels = [task.label] if task.label else list(task.targets)
    features = [f for f in fields if f not in labels]
    if "id" not in features or set(features) != set(test_fields):
        raise ValueError("Unexpected feature columns")
    if task.label:
        groups = defaultdict(list)
        for row in rows:
            groups[row[task.label]].append(row)
        train, dev = [], []
        for key in sorted(groups):
            group = stable(groups[key], 42, task.task_id)
            n = max(1, round(len(group) * fraction))
            if len(group) - n < 3:
                raise ValueError("Not enough examples per class for train/policy/Dev")
            dev.extend(group[:n])
            train.extend(group[n:])
    else:
        legacy_path()
        from a11v08.lite import split
        from a11v08.tasks import TASKS
        train, dev, _ = split(TASKS[task.task_id], rows, fraction)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".a11-prepare-", dir=dest.parent) as tmp:
        stage = Path(tmp) / "prepared"
        public, evaluator = stage / "agent_task", stage / "evaluator"
        public.mkdir(parents=True)
        evaluator.mkdir()
        write_rows(public / "train.csv", train, fields)
        write_rows(public / "dev.csv", dev, features)
        write_rows(evaluator / "dev_labels.csv", dev, ["id", *labels])
        shutil.copyfile(raw / "test.csv", public / "test.csv")
        shutil.copyfile(raw / "sample_submission.csv", public / "sample_submission.csv")
        hashes = {p.relative_to(stage).as_posix(): sha(p) for p in stage.rglob("*.csv")}
        save(stage / "inputs.manifest.json", {"hashes": hashes, "source": "new_local_split", "dev_fraction": fraction})
        spec = load_spec(ROOT / "configs/s2" / f"{task.alias}.formal.json")
        adapter = build_adapter(spec, {"week1": str(stage), "public": str(public)})
        save(stage / "split_card.json", adapter.card)
        build_adapter(spec, {"week1": str(stage), "public": str(public)})
        stage.rename(dest)
    return {"task": task.task_id, "train": len(train), "dev": len(dev), "test": len(test), "split_hash": adapter.verify()}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--task", required=True, choices=["spooky", "leaf", "jigsaw", "may"])
    p.add_argument("--raw", required=True, type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--dev-fraction", type=float, default=0.2)
    a = p.parse_args()
    print(prepare(a.task, a.raw, a.out or ROOT.parent / "data" / a.task, a.dev_fraction))
