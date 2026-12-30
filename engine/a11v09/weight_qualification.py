"""Verify a real historical-task baseline weight in a fresh Linux sandbox."""
import hashlib
import math
from pathlib import Path

from .core import IntegrityError, digest, engine_hash, read, save, sha
from .cpu_budget import require_supervisor
from .data import read_predictions
from .real_data import SPOOKY, prepare_fixed
from .sandbox import POLICY, SandboxBridge


def verify_real_weight(source, weights, destination):
    require_supervisor()
    destination = Path(destination).absolute()
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    weights = Path(weights)
    report = {"status": "blocked", "engine_hash": engine_hash(), "task": SPOOKY,
              "policy_hash": digest(POLICY), "real_requests": 0, "real_submissions": 0}
    try:
        run = read(weights / "receipt.json")
        if run["mode"] != "real_local_validation_only" or run["task"] != SPOOKY or run["model"] != "text_nb":
            raise IntegrityError("Weight verification requires the trusted historical Spooky baseline")
        card, _, dev, _ = prepare_fixed(source, SPOOKY)
        if card != read(weights / "dataset_card.json"):
            raise IntegrityError("Historical data differs from the baseline receipt")
        ratio = "0.1"
        reference = next(item for item in run["results"] if item["ratio"] == ratio)
        model = weights / ratio / "model.json"
        original = weights / ratio / "dev_predictions.csv"
        if (not 0 < model.stat().st_size <= 4 * 1024**2 or sha(original) != reference["prediction_sha256"]):
            raise IntegrityError("Historical prediction or weight size differs from the baseline reference")
        contents = model.read_bytes()
        if hashlib.sha256(contents).hexdigest() != reference["weight_sha256"]:
            raise IntegrityError("Historical weight hash mismatch")
        test = sorted(dev, key=lambda row: digest(["T22", row["id"]]))[:16]
        predictions = {row["id"]: row for row in read_predictions(original, card["classes"])}
        ids = [row["id"] for row in test]
        artifact_root = SandboxBridge()._run(destination / "reload", {"operation": "reload", "test": test},
                                             ("result.json",), model=contents)
        observed = read(artifact_root / "result.json")
        if [row["id"] for row in observed] != ids:
            raise IntegrityError("Isolated real model output row IDs differ")
        for row in observed:
            expected = predictions[row["id"]]
            if set(row) != set(expected) or any(
                not math.isclose(row[label], expected[label], rel_tol=1e-12, abs_tol=1e-12)
                for label in card["classes"]
            ):
                raise IntegrityError("Isolated real model prediction differs from reference")
        report.update(status="passed", ratio=ratio, rows_checked=len(test), row_id_hash=digest(ids),
                      weight_sha256=reference["weight_sha256"], weight_bytes=len(contents),
                      prediction_sha256=sha(artifact_root / "result.json"), upstream_engine_hash=run["engine_hash"])
        return report
    except (ValueError, OSError, KeyError, StopIteration) as error:
        report["reason"] = str(error)
        raise
    finally:
        save(destination / "receipt.json", report)
