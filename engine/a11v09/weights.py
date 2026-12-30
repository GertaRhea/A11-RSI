"""Bounded model artifact metadata and best-candidate history."""


from .core import IntegrityError, read, rel, save, sha


def describe_weight(work, execution, model, data, protocol, variant, export):
    if not export:
        return {"weight_status": "unavailable", "weight_reason": "candidate_did_not_export",
                "weight_ref": None, "weight_sha256": None, "weight_manifest_ref": None,
                "weight_manifest_sha256": None}
    file = execution / "model.json"
    manifest = execution / "model_manifest.json"
    save(file, model)
    checksum = sha(file)
    save(manifest, {"filename": file.name, "size": file.stat().st_size, "sha256": checksum,
                    "format": "trusted_fixture_json_v1", "classes": data["classes"],
                    "seed": data["seed"], "training_ids_hash": protocol["subset_hash"],
                    "preprocessing": variant, "dependencies": ["python_stdlib"]})
    return {"weight_status": "available", "weight_reason": None,
            "weight_ref": file.relative_to(work).as_posix(), "weight_sha256": checksum,
            "weight_manifest_ref": manifest.relative_to(work).as_posix(),
            "weight_manifest_sha256": sha(manifest)}


def checked_artifact(work, evaluation, reference, checksum):
    path = work / rel(reference)
    target = path.resolve(strict=True)
    if (not target.is_relative_to(evaluation.resolve()) or path.is_symlink() or
            not target.is_file() or target.stat().st_nlink != 1 or sha(target) != checksum):
        raise IntegrityError("Evaluation artifact integrity mismatch")
    return target


def verify_weight(work, evaluation, row):
    if row["weight_status"] == "unavailable":
        absent = ("weight_ref", "weight_sha256", "weight_manifest_ref", "weight_manifest_sha256")
        if any(row.get(key) is not None for key in absent) or not row["weight_reason"]:
            raise IntegrityError("Invalid unavailable weight receipt")
        return
    if row["weight_status"] != "available":
        raise IntegrityError("Unknown weight status")
    path = checked_artifact(work, evaluation, row["weight_ref"], row["weight_sha256"])
    receipt = read(checked_artifact(work, evaluation, row["weight_manifest_ref"], row["weight_manifest_sha256"]))
    if (receipt["filename"] != path.name or receipt["size"] != path.stat().st_size or
            receipt["sha256"] != row["weight_sha256"] or receipt["format"] != "trusted_fixture_json_v1"):
        raise IntegrityError("Weight manifest mismatch")


def best_history(attempts):
    selected = []
    for row in attempts:
        if row["status"] == "valid" and (not selected or row["dev_score"] < selected[-1]["dev_score"]):
            selected.append({
                name: row[name] for name in ("attempt_id", "execution_id", "dev_score", "weight_status",
                                             "weight_ref", "weight_sha256", "weight_reason",
                                             "weight_manifest_ref", "weight_manifest_sha256")
            })
    return selected
