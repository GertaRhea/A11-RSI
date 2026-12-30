"""Run a fixed, trusted CPU baseline on historical labeled Train and Dev."""
from pathlib import Path

from .core import ConfigError, engine_hash, save, sha
from .data import predict, score, train_model, write_predictions
from .real_data import SPOOKY, prepare_fixed


def evaluate_local(source, task, dest, seed=42):
    source, dest = Path(source).resolve(), Path(dest).resolve()
    if source == dest or source in dest.parents or dest in source.parents:
        raise ConfigError("Data source and output must be separate")
    card, subsets, dev, truth = prepare_fixed(source, task, seed)
    dest.mkdir(parents=True, exist_ok=False)
    save(dest / "dataset_card.json", card)
    results = []
    method = "text_nb" if task == SPOOKY else "centroid"
    for ratio, train in subsets.items():
        output = dest / ratio
        model = train_model(train, card["label"], card["classes"], method)
        predictions = predict(model, dev)
        weight = output / "model.json"
        prediction_file = output / "dev_predictions.csv"
        save(weight, model)
        write_predictions(prediction_file, predictions, card["classes"])
        results.append({"ratio": ratio, "train_rows": len(train), "dev_rows": len(dev),
                        "dev_log_loss": score(predictions, truth, card["label"], card["classes"]),
                        "weight_sha256": sha(weight), "prediction_sha256": sha(prediction_file)})
    receipt = {"mode": "real_local_validation_only", "task": task, "engine_hash": engine_hash(),
               "metric": "multiclass_logloss", "model": method, "device": "cpu",
               "policy_scored": False, "hidden_scored": False,
               "real_requests": 0, "real_submissions": 0, "cost_usd": 0, "results": results}
    save(dest / "receipt.json", receipt)
    return receipt
