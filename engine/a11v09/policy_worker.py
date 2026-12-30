"""Independent Policy Validation for committed offline fixture candidates."""

import os
import sys
from pathlib import Path
from uuid import uuid4

from .core import CheckpointStore, IntegrityError, digest, engine_hash, read, safe_id, save, sha
from .weights import checked_artifact, verify_weight
from .data import fixture, manifest, predict, score, train_model, view, write_predictions


def authorized_request(request, evaluation):
    r = read(request)
    if set(r) != {"mode", "target_role", "protocol", "frozen_sha256"}:
        raise IntegrityError("Invalid policy request fields")
    if r["mode"] != "offline_fixture" or r["target_role"] != "policy":
        raise IntegrityError("Policy worker role/mode")
    state = CheckpointStore(evaluation / "checkpoint.json").restore()["state"]
    identity = state["identity"]
    if (identity["engine_hash"] != engine_hash() or identity["version"] != evaluation.parent.name or
            identity["protocol_hash"] != digest(r["protocol"])):
        raise IntegrityError("Policy protocol identity mismatch")
    frozen = state.get("frozen")
    valid = [attempt for attempt in state["attempts"] if attempt["status"] == "valid"]
    if not frozen or not valid or frozen != min(valid, key=lambda a: (a["dev_score"], a["attempt_id"])):
        raise IntegrityError("Policy requires a committed Dev freeze")
    if read(evaluation / "frozen.json") != frozen or digest(frozen) != r["frozen_sha256"]:
        raise IntegrityError("Frozen candidate does not match checkpoint")
    work = evaluation.parents[2]
    for key, checksum in (("draft_ref", "code_sha256"), ("prediction_ref", "prediction_sha256")):
        checked_artifact(work, evaluation, frozen[key], frozen[checksum])
    verify_weight(work, evaluation, frozen)
    protocol = r["protocol"]
    data = fixture(protocol["task"], protocol["seed"])
    split = manifest(data)
    if (protocol["split_hash"] != split["data_hash"] or
            protocol["subset_hash"] != digest(split["subset_ids"][str(protocol["ratio"])])):
        raise IntegrityError("Policy data identity mismatch")
    return frozen, data, protocol


def main():
    request = Path(sys.argv[1]).absolute()
    output = Path(sys.argv[2]).absolute()
    if request != output / "request.json" or output.name != "policy":
        raise IntegrityError("Invalid policy request location")
    evaluation = output.parent
    safe_id(evaluation.name)
    safe_id(evaluation.parent.name)
    if (evaluation.parent.parent.name != "evaluations" or output.resolve() != output or
            not output.is_dir() or request.is_symlink()):
        raise IntegrityError("Invalid policy evaluation location")
    try:
        frozen, data, protocol = authorized_request(request, evaluation)
    except (ValueError, OSError, KeyError, TypeError) as error:
        save(output / "rejected" / (uuid4().hex + ".json"),
             {"status": "rejected", "target_role": "policy", "evaluation_id": evaluation.name,
              "reason": str(error) if isinstance(error, IntegrityError) else type(error).__name__})
        print("Policy worker rejected an invalid or unfrozen request", file=sys.stderr)
        return 2
    pv = view(data, protocol["ratio"], "policy")
    model = train_model(pv["train"], pv["label"], pv["classes"], frozen["variant"])
    predictions = predict(model, pv["test"])
    write_predictions(output / "submission.csv", predictions, data["classes"])
    save(output / "receipt.json", {
        "score": score(predictions, data["policy"], data["label"], data["classes"]),
        "target_role": "policy", "prediction_sha256": sha(output / "submission.csv"),
        "frozen_sha256": digest(frozen), "protocol_hash": digest(protocol), "worker_pid": os.getpid(),
    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
