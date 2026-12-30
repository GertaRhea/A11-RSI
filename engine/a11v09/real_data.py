"""Read-only migration of historical fixed train/Dev splits."""
import csv
import math
from collections import Counter
from pathlib import Path

from .core import ConfigError, IntegrityError, digest, sha

SPOOKY = "spooky-author-identification"
LEAF = "leaf-classification"
LEAF_FEATURES = tuple(f"{group}{i}" for group in ("margin", "shape", "texture")
                      for i in range(1, 65))


def read_table(path, expected):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames or len(reader.fieldnames) != len(expected) or set(reader.fieldnames) != set(expected):
            raise IntegrityError(f"Unexpected columns: {path.name}")
        rows = list(reader)
    ids = [row["id"] for row in rows]
    if not rows or any(not value or value.strip() != value for value in ids) or len(set(ids)) != len(ids):
        raise IntegrityError(f"Missing or duplicate IDs: {path.name}")
    if any(None in row or any(value is None for value in row.values()) for row in rows):
        raise IntegrityError(f"Invalid row length: {path.name}")
    return rows


def prepare_fixed(root, task, seed=42):
    """Return trusted in-memory rows and an exportable card without labels by row."""
    root = Path(root)
    if task == SPOOKY:
        label, features, ratios, minimum = "author", ("text",), (.1, .3, 1.), 1
    elif task == LEAF:
        label, features, ratios, minimum = "species", LEAF_FEATURES, (.5, 1.), 2
    else:
        raise ConfigError("Unknown historical task")
    inputs = {name: root / relative for name, relative in {
        "train": "agent_task/train.csv", "dev": "agent_task/dev.csv",
        "dev_labels": "evaluator/dev_labels.csv", "sample": "agent_task/sample_submission.csv",
    }.items()}
    before = {name: sha(path) for name, path in inputs.items()}
    with inputs["sample"].open(encoding="utf-8-sig", newline="") as stream:
        header = next(csv.reader(stream), [])
    classes = header[1:]
    if header[:1] != ["id"] or len(classes) != len(set(classes)) or any(not c.strip() for c in classes):
        raise IntegrityError("Invalid sample submission header")
    if (task == SPOOKY and set(classes) != {"EAP", "HPL", "MWS"}) or (task == LEAF and len(classes) != 99):
        raise IntegrityError("Unexpected official class mapping")

    train = read_table(inputs["train"], ("id", label, *features))
    dev = read_table(inputs["dev"], ("id", *features))
    truth = read_table(inputs["dev_labels"], ("id", label))
    truth_by_id = {row["id"]: row[label] for row in truth}
    dev_ids = {row["id"] for row in dev}
    if dev_ids != set(truth_by_id) or dev_ids.intersection(row["id"] for row in train):
        raise IntegrityError("Historical train/Dev overlap or Dev label mismatch")
    if set(truth_by_id.values()) != set(classes) or {row[label] for row in train} != set(classes):
        raise IntegrityError("Historical split classes do not match official classes")

    def convert(row):
        if task == SPOOKY:
            return dict(row)
        try:
            vector = [float(row[feature]) for feature in features]
        except ValueError as error:
            raise IntegrityError("Invalid Leaf feature") from error
        if not all(math.isfinite(value) for value in vector):
            raise IntegrityError("Non-finite Leaf feature")
        return {"id": row["id"], "features": vector,
                **({label: row[label]} if label in row else {})}

    groups = {category: [] for category in classes}
    for row in train:
        groups[row[label]].append(convert(row))
    pool, policy = [], []
    subsets = {str(ratio): [] for ratio in ratios}
    for category, rows in groups.items():
        rows.sort(key=lambda row: (digest([seed, task, row["id"]]), row["id"]))
        holdout = math.ceil(.15 * len(rows)) if task == SPOOKY else 1
        policy.extend(rows[:holdout])
        remaining = rows[holdout:]
        if len(remaining) < minimum:
            raise IntegrityError(f"Insufficient training coverage after holdout: {category}")
        pool.extend(remaining)
        for ratio in ratios:
            subsets[str(ratio)].extend(remaining[:max(minimum, math.ceil(len(remaining) * ratio))])
    levels = {}
    for ratio, rows in subsets.items():
        ids = sorted(row["id"] for row in rows)
        if not any(level["ids"] == ids for level in levels.values()):
            levels[ratio] = {"ids": ids, "id_hash": digest(ids),
                             "class_counts": dict(Counter(row[label] for row in rows))}
    if before != {name: sha(path) for name, path in inputs.items()}:
        raise IntegrityError("Historical input changed during preparation")

    parts = {"train": pool, "dev": truth, "policy": policy}
    card = {"task": task, "seed": seed, "algorithm": "historical-stratified-prefix-v1",
            "features": list(features), "label": label, "classes": classes, "input_sha256": before,
            "levels": levels, "partitions": {}}
    for role, rows in parts.items():
        ids = sorted(row["id"] for row in rows)
        card["partitions"][role] = {"ids": ids, "id_hash": digest(ids),
                                    "class_counts": dict(Counter(row[label] for row in rows))}
    return card, {ratio: subsets[ratio] for ratio in levels}, [convert(row) for row in dev], truth
